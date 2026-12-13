"""The chat log: what was said, what he was told, what the model wrote and what was posted."""

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager

from test_brain import brain_with, incoming
from whiskers.chatlog import LOG_BYTES, chat_log, one_line, start
from whiskers.db import GuildSettings


class Collector(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.entries: list[str] = []

    def emit(self, record):
        self.entries.append(record.getMessage())


def collecting():
    chat_log.setLevel(logging.INFO)
    handler = Collector()
    chat_log.addHandler(handler)
    return handler


def play(cfg, tmp_path, reply, logs_chat=True, content="Hello whiskers", reported=(0, 0)):
    async def go():
        brain = brain_with(cfg, tmp_path, json.dumps(reply))
        brain.llm.reported = reported
        brain.logs_chat = logs_chat
        await brain.db.connect()
        msg = incoming(content, author=8, message_id=700, owner_id=8)
        decision = await brain.observe(msg, GuildSettings(), 0, home=True)
        job = brain.submit(decision.reply, msg)
        posted = []

        async def deliver(text):
            posted.append(text)
            return 701

        @asynccontextmanager
        async def typing():
            yield

        await brain.respond(job, typing, deliver)
        await brain.db.close()
        return posted

    return asyncio.run(go())


def test_the_log_shows_the_message_what_he_was_told_what_the_model_wrote_and_what_went_out(cfg, tmp_path):
    handler = collecting()
    try:
        reply = {
            "scene": "Brandon said hello; Whiskers greets him",
            "reply": "*darts over to rub against his legs* MRRP!",
            "feeling": "liked",
            "about": "greeting",
            "now": "on the floor by Brandon",
        }
        posted = play(cfg, tmp_path, reply, reported=(120, 2900))
    finally:
        chat_log.removeHandler(handler)
    text = "\n".join(handler.entries)
    assert "user8: Hello whiskers" in text and "will answer (home)" in text  # the chat as it was said
    assert "told before answering:" in text and "Your own mood" in text  # his mood is part of what he was told
    assert "Hello whiskers" in handler.entries[-1] and "the model wrote:" in handler.entries[-1]
    assert '"scene": "Brandon said hello; Whiskers greets him"' in text  # his private note, as the model wrote it
    assert f"posted: {posted[0]}" in text
    assert "feeling: liked about greeting" in text and "timing: posted after" in text
    assert re.search(
        r"timing: posted after [\d.]+s, done after [\d.]+s; read 120 new prompt tokens \(2900 cached\), "
        r"wrote 10$",
        text,
        re.M,
    )


def test_a_message_is_one_line_in_the_log_and_a_percent_sign_is_not_a_format_code(cfg, tmp_path):
    handler = collecting()
    try:
        play(
            cfg,
            tmp_path,
            {"scene": "s", "reply": "*purrs*", "feeling": "neutral", "about": "", "now": "on the floor"},
            content="100% sure\nthis is two lines",
        )
    finally:
        chat_log.removeHandler(handler)
    said = next(entry for entry in handler.entries if "100% sure" in entry and entry.startswith("#"))
    assert "100% sure ⏎ this is two lines" in said and "\n" not in said
    assert one_line("a\n\nb ") == "a ⏎ b" and len(one_line("x" * 5000)) < 700
    assert "prompt tokens" not in "\n".join(handler.entries)  # this engine reported none, so none are made up


def test_the_chat_log_has_its_own_logger_so_the_chat_cogs_errors_still_reach_whiskers_log():
    from whiskers.cogs import chat

    assert (
        chat.log is not chat_log and chat.log.propagate
    )  # sharing a name once hid every send failure from whiskers.log


def test_a_failing_log_entry_never_costs_a_posted_reply_its_place_in_the_chat(cfg, tmp_path, monkeypatch):
    from whiskers.brain import Brain

    def broken(self, *args, **kwargs):
        raise RuntimeError("log trouble")

    monkeypatch.setattr(Brain, "_log_reply", broken)
    posted = play(
        cfg, tmp_path, {"scene": "s", "reply": "*purrs*", "feeling": "neutral", "about": "", "now": "on the floor"}
    )
    assert posted == ["*purrs*"]


def test_a_simulations_made_up_chat_stays_out_of_the_log(cfg, tmp_path):
    handler = collecting()
    try:
        play(
            cfg,
            tmp_path,
            {"scene": "s", "reply": "*purrs*", "feeling": "neutral", "about": "", "now": "on the floor"},
            logs_chat=False,
        )
    finally:
        chat_log.removeHandler(handler)
    assert handler.entries == []


def test_the_log_is_a_file_that_rolls_over_instead_of_growing(tmp_path):
    start(tmp_path)
    try:
        chat_log.info("hello")
        for handler in chat_log.handlers:
            handler.flush()
        assert "hello" in (tmp_path / "chat-log.txt").read_text(encoding="utf-8")
        assert chat_log.propagate is False and LOG_BYTES < 1_000_000  # small enough to open on the host's file page
    finally:
        for handler in list(chat_log.handlers):
            handler.close()
            chat_log.removeHandler(handler)
