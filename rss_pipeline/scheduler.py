"""One monotonic hashed timing wheel for all workflow schedules."""

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

logger = logging.getLogger(__name__)
Callback = Callable[[float], Awaitable[None]]


@dataclass(eq=False)
class Timer:
    key: str
    interval: float
    deadline: float
    wall_offset: float
    callback: Callback
    slot: int = 0
    rounds: int = 0
    task: asyncio.Task | None = None
    _cancelled: bool = False

    def cancelled(self) -> bool:
        return self._cancelled

    def done(self) -> bool:
        return self._cancelled


class TimingWheel:
    """Dictionary buckets provide O(1) insertion and cancellation.

    Deadlines always advance from the previous *planned* deadline. Busy beats
    and beats missed by an entire interval are skipped, never queued for replay.
    Only the driver sleeps; callbacks are short-lived tasks, one per active run.
    """

    def __init__(self, tick=1.0, size=512, *, clock=time.monotonic, wall_clock=time.time):
        if tick <= 0 or size < 1:
            raise ValueError("positive tick and wheel size required")
        self.tick = tick
        self.size = size
        self.clock = clock
        self.wall_clock = wall_clock
        self.origin = clock()
        self.current_tick = 0
        self.slots: list[dict[Timer, None]] = [{} for _ in range(size)]
        self.entries: dict[str, Timer] = {}
        self.driver: asyncio.Task | None = None

    def add(self, key: str, interval: float, callback: Callback, *, phase: float = 0) -> Timer:
        if interval < self.tick or key in self.entries:
            raise ValueError("unique key and interval >= tick required")
        now = self.clock()
        if not 0 <= phase < interval:
            raise ValueError("phase must be within one interval")
        timer = Timer(key, interval, now + interval + phase, self.wall_clock() - now, callback)
        self.entries[key] = timer
        self._enqueue(timer)
        self._dispatch(timer, now)  # Startup/new or replaced workflow: immediate first round.
        return timer

    def cancel(self, timer: Timer) -> None:
        self.slots[timer.slot].pop(timer, None)
        if self.entries.get(timer.key) is timer:
            del self.entries[timer.key]
        timer._cancelled = True
        # An active cycle must finish its threaded writes before replacement.

    def _enqueue(self, timer: Timer) -> None:
        target = max(self.current_tick + 1, math.ceil((timer.deadline - self.origin) / self.tick))
        timer.slot = target % self.size
        timer.rounds = (target - self.current_tick - 1) // self.size
        self.slots[timer.slot][timer] = None

    def _dispatch(self, timer: Timer, planned: float) -> None:
        if timer.task is None or timer.task.done():
            timer.task = asyncio.create_task(
                self._invoke(timer, planned + timer.wall_offset), name=f"run:{timer.key}"
            )

    async def _invoke(self, timer: Timer, scheduled_at: float) -> None:
        try:
            if not timer.cancelled():
                await timer.callback(scheduled_at)
        except Exception as exc:
            logger.error("workflow=%s cycle failed (%s)", timer.key, type(exc).__name__)

    def advance(self) -> None:
        now = self.clock()
        target = math.floor((now - self.origin) / self.tick)
        while self.current_tick < target:
            self.current_tick += 1
            bucket = self.slots[self.current_tick % self.size]
            for timer in tuple(bucket):
                if timer.rounds:
                    timer.rounds -= 1
                    continue
                bucket.pop(timer)
                missed = max(0, math.floor((now - timer.deadline) / timer.interval))
                planned = timer.deadline + missed * timer.interval
                # After an event-loop stall, only the beat belonging to the current
                # tick can fire. Earlier beats are skipped, never replayed.
                if math.ceil((planned - self.origin) / self.tick) == target:
                    self._dispatch(timer, planned)
                timer.deadline = planned + timer.interval
                self._enqueue(timer)

    def start(self) -> None:
        if self.driver is not None:
            raise RuntimeError("wheel already started")
        self.driver = asyncio.create_task(self._drive(), name="workflow-timing-wheel")

    async def _drive(self) -> None:
        while True:
            deadline = self.origin + (self.current_tick + 1) * self.tick
            await asyncio.sleep(max(0, deadline - self.clock()))
            self.advance()

    async def drain(self, timers: list[Timer]) -> None:
        tasks = [timer.task for timer in timers if timer.task is not None]
        await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self) -> None:
        if self.driver is not None:
            self.driver.cancel()
            await asyncio.gather(self.driver, return_exceptions=True)
        timers = list(self.entries.values())
        for timer in timers:
            self.cancel(timer)
        await self.drain(timers)
