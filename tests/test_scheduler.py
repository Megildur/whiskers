import asyncio

from whiskers.bot import chore_rules
from whiskers.scheduler import Scheduler


def test_chores_stay_out_of_a_busy_chat():
    assert chore_rules(30, 0, False) == (False, False, False)  # half a minute's pause: wait
    assert chore_rules(60, 0, False) == (False, False, True)  # a quiet minute: memories, not the journal
    assert chore_rules(25, 20 * 60, False) == (False, False, True)  # put off 15 minutes: a 20-second lull will do
    assert chore_rules(600, 0, False) == (False, True, True)  # ten quiet minutes: the journal too
    # Put off 20 minutes (the 15 that used to force one): still never taken from someone waiting for a reply.
    assert chore_rules(0, 20 * 60, True)[0] is False
    assert chore_rules(0, 61 * 60, True)[0] is False  # an hour, but someone is waiting
    assert chore_rules(0, 61 * 60, False)[0] is True  # an hour, and nobody is waiting: memories take a turn


def test_the_chore_loop_leaves_the_journal_for_a_long_quiet_and_forces_only_memories(monkeypatch):
    import time
    from types import SimpleNamespace

    import whiskers.bot as bot

    real_sleep = asyncio.sleep
    clock = {"offset": 0.0}  # the loop's own clock, moved forward to pretend time has passed

    async def quick(_seconds):
        await real_sleep(0.001)

    monkeypatch.setattr(bot, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + clock["offset"]))
    monkeypatch.setattr(bot, "asyncio", SimpleNamespace(sleep=quick, CancelledError=asyncio.CancelledError))

    async def go():
        scheduler = Scheduler()
        asked, ran = [], []

        async def memories():
            ran.append(asked[-1])

        async def next_chore(journal=True, warm_up=True):
            asked.append((journal, warm_up))
            return memories

        me = SimpleNamespace(
            db=SimpleNamespace(prune=lambda: real_sleep(0)),
            engine=SimpleNamespace(ready=True),
            scheduler=scheduler,
            brain=SimpleNamespace(next_chore=next_chore),
        )
        loop = asyncio.ensure_future(bot.WhiskersBot._chores(me))
        scheduler.last_reply_at = time.monotonic()  # a chat is going on
        await real_sleep(0.05)
        assert ran == [] and set(asked) == {(False, True)}  # nothing starts, and the journal isn't even asked for
        scheduler.last_reply_at = time.monotonic() - 700  # ten quiet minutes
        await real_sleep(0.05)
        assert (True, True) in ran
        scheduler.last_reply_at = time.monotonic()  # chatting again, for an hour
        await real_sleep(0.05)
        asked.clear()
        clock["offset"] = 61 * 60
        await real_sleep(0.05)
        loop.cancel()
        assert ran[-1] == (False, False)  # the forced turn: memories only, never the journal or a warm-up

    asyncio.run(go())


def test_a_forced_chore_steps_aside_for_someone_who_started_waiting_while_it_queued():
    async def go():
        scheduler = Scheduler()
        order = []

        async def reply(name, release=None):
            async with scheduler.reply_turn():
                order.append(name)
                if release:
                    await release.wait()

        async def chore():
            order.append("chore")

        first_done = asyncio.Event()
        first = asyncio.create_task(reply("reply1", first_done))
        await asyncio.sleep(0)  # reply1 holds the turn
        forced = asyncio.create_task(scheduler.run_chore(chore, take_turn=True))
        await asyncio.sleep(0)  # the chore queues behind it
        second = asyncio.create_task(reply("reply2"))
        await asyncio.sleep(0)  # someone else starts waiting, behind the chore
        first_done.set()
        assert await forced is False
        await asyncio.gather(first, second)
        assert order == ["reply1", "reply2"]
        assert await scheduler.run_chore(chore, take_turn=True) is True  # nobody waiting: it runs
        assert order[-1] == "chore"

    asyncio.run(go())


def test_reply_interrupts_a_background_chore():
    async def go():
        scheduler = Scheduler()
        chore_started = asyncio.Event()

        async def slow_chore():
            chore_started.set()
            await asyncio.sleep(10)

        chore = asyncio.create_task(scheduler.run_chore(slow_chore))
        await chore_started.wait()
        async with scheduler.reply_turn():
            assert scheduler.pending_replies == 1
        assert await chore is False  # interrupted, to be retried later

    asyncio.run(go())


def test_chores_wait_while_replies_are_pending():
    async def go():
        scheduler = Scheduler()
        ran = []

        async def chore():
            ran.append(True)

        async with scheduler.reply_turn():
            assert await scheduler.run_chore(chore) is False
        assert await scheduler.run_chore(chore) is True
        assert ran == [True]

    asyncio.run(go())


def test_replies_take_turns():
    async def go():
        scheduler = Scheduler()
        active = 0
        peak = 0

        async def reply():
            nonlocal active, peak
            async with scheduler.reply_turn():
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.01)
                active -= 1

        await asyncio.gather(*(reply() for _ in range(5)))
        assert peak == 1

    asyncio.run(go())


def test_real_replies_go_ahead_of_a_running_simulation():
    async def go():
        scheduler = Scheduler()
        order = []

        async def simulation():
            for i in range(3):
                async with scheduler.background_turn():
                    order.append(f"sim {i}")
                    await asyncio.sleep(0.05)

        async def person():
            await asyncio.sleep(0.02)  # arrives while the first simulation reply is being written
            async with scheduler.reply_turn():
                order.append("real")

        await asyncio.gather(simulation(), person())
        assert order == ["sim 0", "real", "sim 1", "sim 2"]  # waits for one simulation reply at most

    asyncio.run(go())


def test_a_put_off_chore_can_take_its_turn_and_finish():
    async def go():
        scheduler = Scheduler()
        order = []
        started = asyncio.Event()

        async def journal():
            started.set()
            order.append("journal starts")
            await asyncio.sleep(0.05)
            order.append("journal done")

        async def reply():
            await started.wait()
            async with scheduler.reply_turn():
                order.append("reply")

        chore = asyncio.create_task(scheduler.run_chore(journal, take_turn=True))
        await asyncio.gather(reply(), chore)
        assert chore.result() is True
        assert order == ["journal starts", "journal done", "reply"]  # not interrupted: the reply waited

    asyncio.run(go())
