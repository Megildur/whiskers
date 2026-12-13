"""His things: gifts people give Whiskers to keep, so a cat tree isn't forgotten once nobody says "tree"."""

import asyncio
import json

import pytest
from test_brain import FakeLLM, brain_with, incoming
from whiskers.llm import LLMError
from whiskers.db import BELONGINGS_KEPT, Database, GuildSettings, same_item
from whiskers.prompts import old_gifts_messages, summary_messages


def test_the_same_thing_written_twice_is_one_thing():
    assert same_item("a big fluffy bed", "fluffy bed")
    assert same_item("cat tree", "a large cat tree house") or same_item("a large cat tree", "cat tree")
    assert same_item("feather wand", "a feather wand toy")
    assert not same_item("feather wand", "fish toy")
    assert not same_item("big fluffy bed", "fluffy mouse")
    # Whole words, and a word that tells two things apart keeps them apart (found in review).
    for a, b in (
        ("a bow", "a bowl"),
        ("a cap", "a cape"),
        ("a fan", "a fancy collar"),
        ("a mat", "a heated mattress"),
        ("a box", "a toybox"),
        ("a red ball", "a blue ball"),
        ("a feather toy", "a squeaky toy"),
        ("a collar with a bell", "a ball with a bell"),
        ("toy mouse", "robotic mouse"),
        ("the", "a"),
    ):
        assert not same_item(a, b), (a, b)


def test_his_things_are_kept_once_newest_first_and_capped(tmp_path):
    async def go():
        db = Database(tmp_path / "t.db")
        await db.connect()
        assert await db.add_belonging(1, "a big cat tree with little houses", 7, "Brandon", 100.0)
        assert not await db.add_belonging(1, "big cat tree with little houses", 7, "Brandon", 200.0)
        assert await db.add_belonging(1, "a fluffy bed", 8, "Angel", 300.0)
        assert not await db.add_belonging(1, "x", 8, "Angel", 300.0)
        things = await db.belongings(1)
        assert [b.item for b in things] == ["a fluffy bed", "a big cat tree with little houses"]
        assert things[1].giver_name == "Brandon"
        assert not await db.belongings(2)  # another server's cat has his own things
        for i in range(BELONGINGS_KEPT + 3):
            await db.add_belonging(1, f"toy {chr(97 + i) * 3}", 0, "Nobody", 400.0 + i)
        things = await db.belongings(1, 100)
        assert len(things) == BELONGINGS_KEPT and things[0].item == f"toy {chr(97 + BELONGINGS_KEPT + 2) * 3}"
        assert things[0].giver_name == ""  # a name is only kept with the person it belongs to
        await db.close()

    asyncio.run(go())


def test_forgetting_someone_takes_their_gifts_and_a_wipe_takes_all(tmp_path):
    async def go():
        db = Database(tmp_path / "t.db")
        await db.connect()
        await db.add_belonging(1, "cat tree", 7, "Brandon", 100.0)
        await db.add_belonging(1, "feather wand", 8, "Angel", 200.0)
        await db.forget_user(1, 8)
        assert [b.item for b in await db.belongings(1)] == ["cat tree"]
        assert (await db.counts(1))["belongings"] == 1
        await db.wipe_memories(1)
        assert not await db.belongings(1)
        await db.close()

    asyncio.run(go())


def test_the_memory_writer_lists_gifts_and_is_told_what_he_has():
    prompt = summary_messages("Whiskers", "Brandon: *gives you a cat tree*", None, None, ["a fluffy bed"])[1]["content"]
    assert '"gifts"' in prompt and "already has: a fluffy bed" in prompt and "Not food" in prompt
    assert "already has" not in summary_messages("Whiskers", "Brandon: hi")[1]["content"]
    assert "Diary entries" in old_gifts_messages("Whiskers", ["Brandon gave Whiskers a bed."])[1]["content"]


def test_a_gift_in_the_chat_becomes_one_of_his_things_and_is_in_every_reply(cfg, tmp_path):
    async def go():
        memory = {
            "summary": "user7 gave Whiskers a big cat tree, and Whiskers claimed the top house.",
            "facts": [],
            "gifts": [
                {"person": "user7", "item": "a big cat tree with little houses"},
                {"person": "Someone Else", "item": "a red collar"},
                {"person": "user7", "item": ""},
            ],
        }
        brain = brain_with(cfg, tmp_path, json.dumps(memory))
        await brain.db.connect()
        for i in range(3):
            await brain.observe(
                incoming(f"*sets up the cat tree {i}*", author=7, message_id=600 + i), GuildSettings(), 0
            )
        await brain.summarize(await brain.db.recent_messages(10, 10))
        things = await brain.db.belongings(1)
        assert [(b.item, b.giver_name) for b in things] == [
            ("a red collar", ""),
            ("a big cat tree with little houses", "user7"),
        ]
        assert brain.llm.calls[-1][1]["json_schema"]["required"] == ["summary", "facts", "gifts"]

        # A reply about something else entirely still knows the tree is his.
        brain.llm.reply = "*stretches* mrrp"
        msg = incoming("*waves*", author=8, message_id=700, mentions_me=True)
        await brain.observe(msg, GuildSettings(), 0)
        await brain.compose(msg, "direct")
        prompt = brain.llm.calls[-1][0][-1]["content"]
        assert "Your own things, gifts you keep: a red collar; a big cat tree with little houses (from user7)" in prompt
        await brain.db.close()

    asyncio.run(go())


def test_old_memories_are_read_for_gifts_once(cfg, tmp_path):
    async def go():
        brain = brain_with(cfg, tmp_path, json.dumps({"gifts": [{"person": "Angel", "item": "feather wand"}]}))
        await brain.db.connect()
        await brain.db.touch_profile(1, 8, "Angel", chatted=True)
        await brain.db.add_memory(1, 10, "Whiskers napped in the sun.", [], 100.0)
        await brain.db.add_memory(1, 10, "Angel gave Whiskers a feather wand and he chased it.", [8], 200.0)
        await brain.db.add_memory(2, 20, "Whiskers sat on a keyboard.", [], 100.0)
        assert sorted(await brain.db.gifts_unchecked()) == [1, 2]
        chore = await brain.next_chore(warm_up=False)
        assert chore is not None
        assert await chore() == ["feather wand (from Angel)"]
        shown = brain.llm.calls[-1][0][-1]["content"]
        assert "feather wand and he chased it" in shown and "napped" not in shown  # only memories about giving
        calls = len(brain.llm.calls)
        assert await brain.find_old_gifts(2) == [] and len(brain.llm.calls) == calls  # nothing to read: no model call
        assert await brain.db.gifts_unchecked() == [] and await brain.next_chore(warm_up=False) is None
        assert (await brain.db.belongings(1))[0].giver_id == 8
        await brain.db.close()

    asyncio.run(go())


def test_a_long_description_is_cut_at_a_word(tmp_path):
    async def go():
        db = Database(tmp_path / "t.db")
        await db.connect()
        await db.add_belonging(
            1,
            "a large tree cat house with multiple little houses on various branches, the whole "
            "thing a giant scratching post",
            7,
            "Brandon",
            100.0,
        )
        item = (await db.belongings(1))[0].item
        assert len(item) <= 60 and item == "a large tree cat house with multiple little houses on"
        await db.close()

    asyncio.run(go())


def test_a_gift_older_than_all_he_keeps_is_not_reported_as_kept(tmp_path):
    async def go():
        db = Database(tmp_path / "t.db")
        await db.connect()
        for i in range(BELONGINGS_KEPT):
            assert await db.add_belonging(1, f"toy {chr(97 + i) * 3}", 0, "", 100.0 + i)
        assert await db.add_belonging(1, "an old blanket", 7, "Brandon", 5.0) is None  # dropped at once: not "kept"
        assert len(await db.belongings(1, 100)) == BELONGINGS_KEPT
        await db.close()

    asyncio.run(go())


def test_only_your_own_gifts_are_shown_to_you(tmp_path):
    async def go():
        db = Database(tmp_path / "t.db")
        await db.connect()
        await db.add_belonging(1, "cat tree", 7, "Brandon", 100.0)
        await db.add_belonging(1, "feather wand", 8, "Angel", 200.0)
        await db.add_belonging(1, "red collar", 0, "", 300.0)
        assert await db.gifts_from(1, 8) == ["feather wand"]
        assert await db.gifts_from(1, 9) == []
        await db.close()

    asyncio.run(go())


def test_what_the_model_says_was_given_is_checked_before_it_is_kept(cfg, tmp_path):
    async def go():
        brain = brain_with(cfg, tmp_path, "{}")
        await brain.db.connect()
        await brain.db.touch_profile(1, 7, "Brandon", chatted=True)
        people = {"brandon": 7, "general kenobi": 8}
        assert brain._who("", people) is None and brain._who(None, people) is None  # nobody, not the first person
        assert brain._who("Kenobi", people) is None and brain._who("General", people) == 8
        gifts = [
            None,
            5,
            {"item": ["yarn"]},
            {"item": "   "},
            {"person": "", "item": "a ribbon"},
            {"person": "Brandon", "item": "a large tree cat house with multiple little houses on various branches"},
            {"person": "Brandon", "item": "a bell"},
            {"person": "Brandon", "item": "a cardboard box"},
            {"person": "Brandon", "item": "a sock"},
            {"person": "Brandon", "item": "a cork"},
            {"person": "Brandon", "item": "a straw"},
        ]
        kept = await brain._keep_gifts(1, gifts, people, 100.0)
        # Bad entries don't use up the five; the giverless ribbon keeps no name; the long one is shown as kept (cut).
        assert kept == [
            "a ribbon",
            "a large tree cat house with multiple little houses on (from Brandon)",
            "a bell (from Brandon)",
            "a cardboard box (from Brandon)",
            "a sock (from Brandon)",
        ]
        assert await brain._keep_gifts(1, "a bow", people, 100.0) == []
        await brain.db.close()

    asyncio.run(go())


def test_the_memory_writer_is_told_what_he_already_has(cfg, tmp_path):
    async def go():
        brain = brain_with(cfg, tmp_path, json.dumps({"summary": "", "facts": [], "gifts": []}))
        await brain.db.connect()
        await brain.db.add_belonging(1, "a big cat tree", 7, "Brandon", 100.0)
        for i in range(3):
            await brain.observe(incoming(f"*waves {i}*", author=7, message_id=600 + i), GuildSettings(), 0)
        await brain.summarize(await brain.db.recent_messages(10, 10))
        assert "already has: a big cat tree" in brain.llm.calls[-1][0][-1]["content"]
        await brain.db.close()

    asyncio.run(go())


def test_only_the_newest_five_things_go_in_the_notes(cfg, tmp_path):
    async def go():
        brain = brain_with(cfg, tmp_path, "*stretches* mrrp")
        await brain.db.connect()
        for i in range(8):
            await brain.db.add_belonging(1, f"toy {chr(97 + i) * 3}", 0, "", 100.0 + i)
        msg = incoming("*waves*", author=8, message_id=700, mentions_me=True)
        await brain.observe(msg, GuildSettings(), 0)
        await brain.compose(msg, "direct")
        prompt = brain.llm.calls[-1][0][-1]["content"]
        assert "toy hhh; toy ggg; toy fff; toy eee; toy ddd." in prompt and "toy ccc" not in prompt
        await brain.db.close()

    asyncio.run(go())


class FailingLLM(FakeLLM):
    """Fails with a lasting error (not a lost connection) until `fails` runs out, then answers."""

    def __init__(self, reply, fails):
        super().__init__(reply)
        self.fails = fails

    async def answer(self, messages, kwargs):
        self.calls.append((messages, kwargs))
        if self.fails:
            self.fails -= 1
            raise LLMError("HTTP 500: grammar")
        return self.reply


def test_the_old_gift_pass_gives_up_after_three_failures_and_moves_on(cfg, tmp_path):
    async def go():
        brain = brain_with(cfg, tmp_path, "")
        brain.llm = FailingLLM(json.dumps({"gifts": [{"person": "Angel", "item": "feather wand"}]}), fails=5)
        await brain.db.connect()
        await brain.db.add_memory(1, 10, "Angel gave Whiskers a feather wand.", [], 200.0)
        await brain.db.add_memory(2, 20, "Bob bought Whiskers a ball.", [], 200.0)
        for _ in range(2):
            with pytest.raises(LLMError):
                await brain.find_old_gifts(1)
            assert 1 in await brain.db.gifts_unchecked()  # tried again later
        assert await brain.find_old_gifts(1) == [] and await brain.db.gifts_unchecked() == [2]  # given up: next server
        await brain.db.close()

    asyncio.run(go())


def test_an_old_gift_answer_that_cant_be_read_is_tried_again(cfg, tmp_path):
    async def go():
        brain = brain_with(cfg, tmp_path, '{"gifts": [{"person": "Angel", "item": "feather')  # cut off mid-way
        await brain.db.connect()
        await brain.db.add_memory(1, 10, "Angel gave Whiskers a feather wand.", [], 200.0)
        with pytest.raises(LLMError):
            await brain.find_old_gifts(1)
        assert await brain.db.gifts_unchecked() == [1]
        brain.llm.reply = json.dumps({"gifts": [{"person": "Angel", "item": "feather wand"}]})
        await brain.db.add_memory(1, 10, "Whiskers napped.", [], 300.0)
        await brain.db.add_memory(1, 10, "Brandon got Whiskers a new bed.", [], 250.0)
        assert await brain.find_old_gifts(1) == ["feather wand"]
        # Dated by the oldest memory shown, so gifts written since come first in his notes.
        assert (await brain.db.belongings(1))[0].given_at == 200.0
        await brain.db.close()

    asyncio.run(go())


def test_the_old_gift_search_finds_common_ways_of_saying_it():
    from whiskers.brain import GIFT_WORDS

    for text in (
        "Alice got Whiskers a new bed.",
        "Bob handed Whiskers a feather wand.",
        "Carol made Whiskers a castle.",
        "Bob set up a scratching post for Whiskers.",
        "Whiskers got a new collar from Dan.",
        "Angel gave him a fish toy.",
        "Brandon bought a cat tree.",
        "Whiskers received a ribbon.",
    ):
        assert GIFT_WORDS.search(text), text
    for text in (
        "Whiskers was present when Bob left.",
        "Whiskers wouldn't give up the sunny spot.",
        "Whiskers napped.",
    ):
        assert not GIFT_WORDS.search(text), text


def test_a_simulation_scene_starts_without_earlier_scenes_gifts(tmp_path):
    from whiskers.simulate import _seed_people

    async def go():
        db = Database(tmp_path / "t.db")
        await db.connect()
        await db.add_belonging(1, "catnip mouse", 7, "Brandon", 100.0)
        people = {who: (10 + i, who.title()) for i, who in enumerate(("owner", "friend", "regular", "mod", "shy"))}
        await _seed_people(db, 1, people, {})
        assert await db.belongings(1) == []
        await db.close()

    asyncio.run(go())
