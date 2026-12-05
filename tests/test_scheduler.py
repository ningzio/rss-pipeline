import asyncio

import pytest

from rss_pipeline.scheduler import TimingWheel


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def test_due_cancel_and_entries_across_multiple_wheel_revolutions():
    async def scenario():
        clock = Clock()
        wheel = TimingWheel(tick=1, size=4, clock=clock, wall_clock=lambda: 1000)
        calls = []

        async def callback(planned):
            calls.append(planned)

        timer = wheel.add("long", 9, callback)
        await asyncio.sleep(0)
        assert calls == [1000]  # Immediate initial round.
        for current in range(1, 9):
            clock.now = current
            wheel.advance()
            await asyncio.sleep(0)
        assert calls == [1000]
        clock.now = 9
        wheel.advance()
        await asyncio.sleep(0)
        assert calls == [1000, 1009]
        wheel.cancel(timer)
        assert timer.cancelled()
        assert all(timer not in slot for slot in wheel.slots)
        for current in range(10, 31):
            clock.now = current
            wheel.advance()
            await asyncio.sleep(0)
        assert calls == [1000, 1009]
        await wheel.close()

    asyncio.run(scenario())


def test_fixed_beat_does_not_drift_with_callback_duration_and_skips_busy_beats():
    async def scenario():
        clock = Clock()
        wheel = TimingWheel(size=4, clock=clock, wall_clock=lambda: 1000)
        calls = []
        release = asyncio.Event()
        active = 0

        async def callback(planned):
            nonlocal active
            active += 1
            assert active == 1
            calls.append(planned)
            await release.wait()
            active -= 1

        timer = wheel.add("workflow", 3, callback)
        await asyncio.sleep(0)
        # The startup round overruns the beats at 3 and 6 seconds.
        for current in range(1, 8):
            clock.now = current
            wheel.advance()
            await asyncio.sleep(0)
        assert calls == [1000]
        release.set()
        await timer.task
        clock.now = 8
        wheel.advance()
        await asyncio.sleep(0)
        assert calls == [1000]
        clock.now = 9
        wheel.advance()
        await timer.task
        assert calls == [1000, 1009]  # Not completion(7) + interval(3).
        assert timer.deadline == 12
        # Event-loop stall misses multiple beats; don't replay any of them.
        clock.now = 20
        wheel.advance()
        await asyncio.sleep(0)
        assert calls == [1000, 1009]
        assert timer.deadline == 21
        clock.now = 21
        wheel.advance()
        await timer.task
        assert calls == [1000, 1009, 1021]
        await wheel.close()

    asyncio.run(scenario())


def test_tick_rounding_never_triggers_early_or_accumulates_drift():
    async def scenario():
        clock = Clock()
        wheel = TimingWheel(size=2, clock=clock, wall_clock=lambda: 1000)
        calls = []

        async def callback(planned):
            calls.append(planned)

        clock.now = 0.25
        timer = wheel.add("offset", 2, callback)
        await timer.task
        for current in range(1, 8):
            clock.now = current
            wheel.advance()
            await asyncio.sleep(0)
        assert calls == [1000, 1002, 1004, 1006]
        assert timer.deadline == 8.25
        await wheel.close()

    asyncio.run(scenario())


def test_cancel_waits_for_inflight_round_and_other_workflows_continue():
    async def scenario():
        clock = Clock()
        wheel = TimingWheel(clock=clock, wall_clock=clock)
        release = asyncio.Event()
        entered = asyncio.Event()
        calls = []

        async def blocked(planned):
            entered.set()
            await release.wait()

        async def stable(planned):
            calls.append(planned)

        timer = wheel.add("blocked", 1, blocked)
        wheel.add("stable", 1, stable)
        await entered.wait()
        wheel.cancel(timer)
        drained = asyncio.create_task(wheel.drain([timer]))
        clock.now = 2
        wheel.advance()
        await asyncio.sleep(0)
        assert not drained.done()
        assert calls == [0, 2]
        release.set()
        await drained
        await wheel.close()

    asyncio.run(scenario())


def test_bad_registrations_are_rejected():
    with pytest.raises(ValueError):
        TimingWheel(tick=0)
    with pytest.raises(ValueError):
        TimingWheel(size=0)


def test_cancel_before_first_callback_prevents_initial_execution():
    async def scenario():
        wheel = TimingWheel()
        calls = []

        async def callback(planned):
            calls.append(planned)

        timer = wheel.add("cancelled", 1, callback)
        wheel.cancel(timer)
        await wheel.drain([timer])
        assert not calls
        await wheel.close()

    asyncio.run(scenario())


def test_real_driver_runs_due_callbacks_and_stops_cleanly():
    async def scenario():
        wheel = TimingWheel(tick=0.01, size=4)
        calls = []
        fired = asyncio.Event()

        async def callback(planned):
            calls.append(planned)
            if len(calls) == 3:
                fired.set()

        wheel.add("short", 0.02, callback)
        wheel.start()
        await asyncio.wait_for(fired.wait(), timeout=2)
        await wheel.close()
        assert len(calls) >= 3
        # A loaded CI runner may miss beats; each observed beat still lies on
        # the original cadence rather than completion-time scheduling.
        for previous, current in zip(calls, calls[1:]):
            beats = (current - previous) / 0.02
            assert beats >= 0.99
            assert beats == pytest.approx(round(beats), abs=0.001)
        assert wheel.driver.done()
        assert not wheel.entries

    asyncio.run(scenario())
