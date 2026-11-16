"""A readable record of what is said in the chat and how Whiskers answers it, in data/chat-log.txt.

It exists so someone debugging him can see the exact chat, what he was told before each reply (his mood, fixation, memories, scene, the game he's in), what the model wrote (its private scene note, feeling and where he is) and what was posted, without having to be in the channel. It is separate from data/whiskers.log, which only says how long each reply took, and it keeps itself small: the file rolls over at 300 KB, which the host's file page opens easily, and only five older files are kept. Turn it off with CHAT_LOG=false.
"""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

chat_log = logging.getLogger("whiskers.chat")
chat_log.propagate = False  # the console and whiskers.log stay about timing and errors, not people's messages

LOG_BYTES = 300_000
LOG_FILES = 5  # older files kept next to the current one: chat-log.txt.1 (the newest of them) to chat-log.txt.5


def start(data_dir: Path) -> None:
    """Begin writing the chat log. Without it the logger has no handler and every call is dropped."""
    handler = RotatingFileHandler(data_dir / "chat-log.txt", maxBytes=LOG_BYTES, backupCount=LOG_FILES,
                                  encoding="utf-8")
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
    chat_log.handlers.clear()
    chat_log.addHandler(handler)
    chat_log.setLevel(logging.INFO)


def one_line(text: str, limit: int = 600) -> str:
    """A message on one line, so each message in the log is one line however it was written."""
    text = " ⏎ ".join(part.strip() for part in text.splitlines() if part.strip())
    return text if len(text) <= limit else text[:limit] + "…"
