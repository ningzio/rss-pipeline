"""One producer per article/kind/language in the single uvicorn process."""

import asyncio
import logging
from dataclasses import dataclass, field
from uuid import uuid4

from anyio import CancelScope

from .streaming import sse

HEARTBEAT_SECONDS = 15
logger = logging.getLogger(__name__)


@dataclass(eq=False)
class Flight:
    request_id: str = field(default_factory=lambda: uuid4().hex)
    history: list[str] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    subscribers: int = 0
    finished: bool = False
    cancelling: bool = False
    task: asyncio.Task | None = None

    def emit(self, event: str, data: dict) -> None:
        self.history.append(sse(event, data))
        self.wake()

    def wake(self) -> None:
        self.changed.set()
        self.changed = asyncio.Event()

    async def delta(self, text: str) -> None:
        self.emit("delta", {"text": text})


class FlightRegistry:
    def __init__(self):
        self.flights: dict[tuple[str, str, str, str], Flight] = {}
        self.closed = False

    async def _run(self, key, flight, produce):
        try:
            await produce(flight)
        except asyncio.CancelledError:
            pass  # No error event is sent to a disconnected client.
        except Exception as exc:
            # A producer/storage failure must not leak provider bodies or leave
            # subscribers waiting indefinitely. Only stable protocol data escapes.
            flight.emit("error", {"code": "ai_provider_unavailable", "retryable": True})
            logger.error("Reader AI producer finalization failed (%s)", type(exc).__name__)
        finally:
            self._finish(key, flight)

    def _finish(self, key, flight):
        flight.finished = True
        flight.wake()
        if self.flights.get(key) is flight:
            del self.flights[key]

    async def _join(self, key, produce):
        while not self.closed:
            flight = self.flights.get(key)
            if flight is not None and flight.cancelling:
                # A rapid retry waits for cancellation/accounting to finish;
                # never overlap a replacement call with the old producer.
                await asyncio.shield(asyncio.gather(flight.task, return_exceptions=True))
                continue
            if flight is None:
                flight = Flight()
                self.flights[key] = flight
                flight.task = asyncio.create_task(self._run(key, flight, produce))
                # cancel() can arrive before _run executes its first statement.
                flight.task.add_done_callback(lambda task: self._finish(key, flight))
            flight.subscribers += 1
            return flight
        raise RuntimeError("reader AI registry is closed")

    async def stream(self, key, produce):
        flight = await self._join(key, produce)
        cursor = 0
        try:
            while True:
                if cursor < len(flight.history):
                    event = flight.history[cursor]
                    cursor += 1
                    yield event
                elif flight.finished:
                    return
                else:
                    changed = flight.changed
                    try:
                        await asyncio.wait_for(changed.wait(), HEARTBEAT_SECONDS)
                    except TimeoutError:
                        yield ": heartbeat\n\n"
        finally:
            flight.subscribers -= 1
            if flight.subscribers == 0 and not flight.finished:
                if not flight.cancelling:
                    flight.cancelling = True
                    flight.task.cancel()
                # Wait for the only finalizer before completing response cleanup.
                with CancelScope(shield=True):
                    await asyncio.shield(asyncio.gather(flight.task, return_exceptions=True))

    async def close(self):
        self.closed = True
        tasks = [flight.task for flight in self.flights.values()]
        for flight in self.flights.values():
            if not flight.cancelling:
                flight.cancelling = True
                flight.task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
