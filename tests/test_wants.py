"""Whiskers' own wants and games."""

import asyncio
import json
import time
from contextlib import asynccontextmanager

from test_brain import EagerRandom, SilentRandom, brain_with, incoming
from whiskers.brain import ARC_BEATS, FIXATION_CHANCE, MISCHIEF_QUIET
from whiskers.db import GuildSettings
from whiskers.moods import ARCS, FIXATIONS, MOODS, fixation_note, rhythm, wants_note


def test_his_mood_holds_for_a_part_of_the_day_and_moves_with_it():
    assert wants_note(1, 100, "evening") == wants_note(1, 100, "evening")  # identical, so llama.cpp keeps it cached
    moods = {wants_note(1, 100, part) for part in MOODS}
    assert len(moods) == len(MOODS)
    assert "mind of your own" in wants_note(1, 100, "night")
    assert len({wants_note(1, day, "evening") for day in range(40)}) > 1  # not the same every day


def test_the_fixation_is_its_own_note_that_gives_way_to_what_people_are_doing():
    fixation = rhythm(1, 100, "evening")[1]
    assert fixation in FIXATIONS and fixation in fixation_note(1, 100, "evening")
    assert fixation not in wants_note(1, 100, "evening")  # the mood note is in every reply, the fixation only in some
    assert fixation_note(1, 100, "evening") == fixation_note(1, 100, "evening")
    assert "petting, feeding, playing with or calling you" in fixation_note(1, 100, "evening")
    assert "react to what they just did first" in wants_note(1, 100, "evening")


def test_only_some_replies_bring_up_the_fixation_and_it_comes_last(cfg, tmp_path):
    async def go():
        brain = brain_with(cfg, tmp_path, "")
        await brain.db.connect()
        fixation = fixation_note(1, *_day_and_part(brain))
        assert 0 < FIXATION_CHANCE < 0.5  # SilentRandom's 0.5 never fires it, EagerRandom's 0 always does
        brain.rng = SilentRandom()
        notes, _, _ = await brain._context(1, 10, [], 1, 0, [])
        assert any("Your own mood" in n for n in notes) and fixation not in notes
        brain.rng = EagerRandom()
        notes, _, _ = await brain._context(1, 10, [], 1, 0, [])
        assert notes[-1] == fixation  # last, so leaving it out only changes the end of what the model reads
        await brain.db.update_guild_settings(1, mischief="off")
        notes, _, _ = await brain._context(1, 10, [], 1, 0, [])
        assert fixation not in notes
        await brain.db.close()

    asyncio.run(go())


def _day_and_part(brain):
    from whiskers.moods import rhythm_day

    part, local = brain._part_of_day(time.time())
    return rhythm_day(local), part


def test_a_game_he_starts_carries_on_for_a_few_messages_then_fades(cfg, tmp_path):
    async def go():
        brain = brain_with(cfg, tmp_path, json.dumps({"scene": "bored", "reply": "*steals a sock*"}))
        brain.rng = EagerRandom()
        await brain.db.connect()
        said = time.time() - MISCHIEF_QUIET - 120  # the game's clock is the real one
        msg = incoming("brb food", author=8, message_id=700, owner_id=8)
        msg.created_at = said
        await brain.observe(msg, GuildSettings(), 0, home=True)
        job = await brain.start_mischief(1, 10, "sometimes", 8, now=said + MISCHIEF_QUIET + 60)
        arc, left = brain.active_arc(10)
        assert left == ARC_BEATS + 1 and arc in ARCS

        posted = []

        async def deliver(text):
            posted.append(text)
            return 701 + len(posted)

        @asynccontextmanager
        async def typing():
            yield

        await brain.respond(job, typing, deliver)
        opener = next(call[0][-1]["content"] for call in brain.llm.calls if call[1].get("json_schema"))
        assert arc.opener in opener and "A game you started" not in opener  # the first message is the start itself
        assert brain.active_arc(10)[1] == ARC_BEATS

        notes, _, _ = await brain._context(1, 10, await brain.db.recent_messages(10, 5), 8, 8, [])
        assert any("A game you started" in n and arc.ongoing in n for n in notes)
        assert any("Your own mood" in n for n in notes)

        for i in range(ARC_BEATS):
            reply = incoming("lol", author=8, message_id=800 + i, owner_id=8)
            await brain.record_own_message(reply, 900 + i, "*plays on*", said + 600 + i)
        assert brain.active_arc(10) is None
        notes, _, _ = await brain._context(1, 10, await brain.db.recent_messages(10, 5), 8, 8, [])
        assert not any("A game you started" in n for n in notes)
        await brain.db.close()

    asyncio.run(go())


def test_a_game_for_a_message_that_never_posts_is_forgotten(cfg, tmp_path):
    async def go():
        brain = brain_with(cfg, tmp_path, "")
        brain.rng = EagerRandom()
        await brain.db.connect()
        msg = incoming("brb", author=8, message_id=700, owner_id=8)
        said = msg.created_at = time.time() - MISCHIEF_QUIET - 120
        await brain.observe(msg, GuildSettings(), 0, home=True)
        assert await brain.start_mischief(1, 10, "sometimes", 8, now=said + MISCHIEF_QUIET + 60)
        assert brain.active_arc(10) is not None
        brain.submit("home", incoming("back", author=8, message_id=701))  # someone spoke first: the idea is cancelled
        assert brain.active_arc(10) is None
        await brain.db.close()

    asyncio.run(go())


def test_with_mischief_off_he_has_no_mood_or_game(cfg, tmp_path):
    async def go():
        brain = brain_with(cfg, tmp_path, "")
        brain.rng = SilentRandom()
        await brain.db.connect()
        await brain.db.update_guild_settings(1, mischief="off")
        notes, _, _ = await brain._context(1, 10, [], 1, 0, [])
        assert not any("Your own mood" in n for n in notes)
        await brain.db.update_guild_settings(1, mischief="sometimes")
        notes, _, _ = await brain._context(1, 10, [], 1, 0, [])
        assert any("Your own mood" in n for n in notes)
        await brain.db.close()

    asyncio.run(go())


def test_the_night_keeps_one_mood_across_midnight():
    from datetime import datetime

    from whiskers.moods import rhythm_day

    before, after = datetime(2026, 11, 15, 23, 30), datetime(2026, 11, 16, 0, 30)
    assert rhythm_day(before) == rhythm_day(after) == rhythm_day(datetime(2026, 11, 16, 4, 59))
    assert rhythm_day(datetime(2026, 11, 16, 5, 0)) != rhythm_day(before)  # the morning is a new day's


def test_prepared_notes_with_a_game_that_has_since_ended_are_not_reused(cfg, tmp_path):
    from whiskers.brain import Prepared

    async def go():
        brain = brain_with(cfg, tmp_path, "")
        await brain.db.connect()
        msg = incoming("hi", author=8, message_id=700, owner_id=8)
        await brain.observe(msg, GuildSettings(), 0, home=True)
        rows = await brain.db.recent_messages(10, 5)
        prepared = Prepared(
            ["A game you started and are still caught up in: x."],
            set(),
            set(),
            [],
            "s",
            brain._part_of_day(time.time())[0],
        )
        prepared.system = ""
        assert not brain._still_fits(prepared, rows, "", time.time())  # no game is active any more
        await brain.db.close()

    asyncio.run(go())
