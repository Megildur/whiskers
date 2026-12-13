"""What Whiskers writes down and which memories reach a reply."""

import asyncio
import json

from test_brain import brain_with, incoming
from whiskers.db import GuildSettings, retold
from whiskers.prompts import summary_messages


def test_a_memory_that_retells_one_he_has_is_recognised():
    old = "Whiskers played with a ribbon while General Kenobi interacted with him."
    assert retold("Whiskers played with the ribbon while General Kenobi interacted with him a lot.", old)
    assert not retold("Brandon fed Whiskers tuna in the kitchen.", old)
    assert not retold("Milo gave Whiskers a toy mouse.", "Milo and Whiskers played.")  # too short to judge


def test_the_memory_writer_is_shown_what_he_already_remembers():
    prompt = summary_messages("Whiskers", "Brandon: hi", None, ["Brandon fed Whiskers tuna."])[1]["content"]
    assert "Already remembered" in prompt and "Brandon fed Whiskers tuna." in prompt
    assert "Already remembered" not in summary_messages("Whiskers", "Brandon: hi")[1]["content"]


def test_a_summary_that_retells_a_known_memory_is_not_stored(cfg, tmp_path):
    async def go():
        summary = "Whiskers played with the ribbon while General Kenobi interacted with him a lot."
        brain = brain_with(cfg, tmp_path, json.dumps({"summary": summary, "facts": []}))
        await brain.db.connect()
        await brain.db.add_memory(1, 10, "Whiskers played with a ribbon while General Kenobi interacted with him.", [])
        for i in range(3):
            await brain.observe(incoming(f"*waves the ribbon {i}*", author=2, message_id=600 + i), GuildSettings(), 0)
        rows = await brain.db.recent_messages(10, 10)
        assert await brain.summarize(rows) is None
        assert len(await brain.db.recent_memories(1, 10)) == 1
        await brain.db.close()

    asyncio.run(go())


def test_a_longer_new_memory_that_shares_only_names_is_not_retold():
    assert not retold(
        "Brandon played with Whiskers using a new feather wand, Whiskers caught it for the first time, "
        "and Brandon promised to buy him a cat tree.",
        "Brandon played with Whiskers today.",
    )
    assert not retold("Brandon gave Whiskers some catnip and Whiskers went wild.", "Brandon gave Whiskers some treats.")
    assert not retold(
        "Kenobi said he is moving away next week and Whiskers stayed with him.",
        "Kenobi played with Whiskers and Whiskers stayed with him.",
    )
