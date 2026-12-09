"""His things: gifts people give Whiskers to keep, so a cat tree isn't forgotten once nobody says "tree"."""
import asyncio
import json

from test_brain import brain_with, incoming
from whiskers.db import BELONGINGS_KEPT, Database, GuildSettings, same_item
from whiskers.prompts import old_gifts_messages, summary_messages


def test_the_same_thing_written_twice_is_one_thing():
    assert same_item("a big fluffy bed", "fluffy bed")
    assert same_item("cat tree", "a large cat tree house") or same_item("a large cat tree", "cat tree")
    assert same_item("toy mouse", "the robotic mouse")
    assert not same_item("feather wand", "fish toy")
    assert not same_item("big fluffy bed", "fluffy mouse")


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
        memory = {"summary": "user7 gave Whiskers a big cat tree, and Whiskers claimed the top house.", "facts": [],
                  "gifts": [{"person": "user7", "item": "a big cat tree with little houses"},
                            {"person": "Someone Else", "item": "a red collar"}, {"person": "user7", "item": ""}]}
        brain = brain_with(cfg, tmp_path, json.dumps(memory))
        await brain.db.connect()
        for i in range(3):
            await brain.observe(incoming(f"*sets up the cat tree {i}*", author=7, message_id=600 + i), GuildSettings(), 0)
        await brain.summarize(await brain.db.recent_messages(10, 10))
        things = await brain.db.belongings(1)
        assert [(b.item, b.giver_name) for b in things] == [("a red collar", ""), ("a big cat tree with little houses", "user7")]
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
        await db.add_belonging(1, "a large tree cat house with multiple little houses on various branches, the whole "
                                  "thing a giant scratching post", 7, "Brandon", 100.0)
        item = (await db.belongings(1))[0].item
        assert len(item) <= 60 and item == "a large tree cat house with multiple little houses on"
        await db.close()

    asyncio.run(go())
