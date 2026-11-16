"""Replies waiting for their turn."""
import asyncio
import json
from contextlib import asynccontextmanager

from test_brain import brain_with, incoming
from whiskers.db import GuildSettings


def test_typing_shows_while_a_reply_waits_for_its_turn(cfg, tmp_path):
    async def go():
        brain = brain_with(cfg, tmp_path, json.dumps({"scene": "x", "reply": "*purrs*", "feeling": "neutral",
                                                       "about": "", "now": "on the floor"}))
        await brain.db.connect()
        msg = incoming("whiskers", mentions_me=True, owner_id=8)
        await brain.observe(msg, GuildSettings(), 0)
        job = brain.submit("direct", msg)
        events = []

        @asynccontextmanager
        async def typing():
            events.append("typing")
            yield

        async def deliver(text):
            events.append("posted")
            return 701

        released = asyncio.Event()

        async def hold_the_turn():
            async with brain.scheduler.reply_turn():
                await released.wait()

        holder = asyncio.create_task(hold_the_turn())
        await asyncio.sleep(0)
        answer = asyncio.create_task(brain.respond(job, typing, deliver))
        await asyncio.sleep(0.05)
        assert events == ["typing"]  # someone else has the turn, and it already shows
        released.set()
        await answer
        await holder
        assert events == ["typing", "posted"]
        await brain.db.close()

    asyncio.run(go())
