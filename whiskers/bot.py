"""The Discord client that ties everything together."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time

import discord
from discord import app_commands
from discord.ext import commands

from . import resilience
from .brain import Brain
from .config import Config, code_version
from .db import Database
from .engine import create_engine
from .llm import LLMClient
from .resilience import DISCORD_REST_ERRORS, Backoff, describe, is_transient_error, transient_cause
from .scheduler import Scheduler

log = logging.getLogger("whiskers")

EXTENSIONS = ("whiskers.cogs.chat", "whiskers.cogs.admin", "whiskers.cogs.public")
# Chores (writing memories, updating the journal) wait for a quiet moment, and anyone talking to Whiskers interrupts them. One that has been put off for a while starts in a shorter lull, still interruptible. Only writing memories ever takes a turn in the reply queue, after an hour of being put off and only while nobody is waiting: one that did so after 15 minutes left someone waiting four minutes in the middle of a chat.
CHORE_AFTER_QUIET = 60  # seconds without a reply before a chore starts: sooner, and the next message often stops it
CHORE_OVERDUE = 15 * 60  # put off this long, a chore starts after CHORE_SHORT_QUIET instead
CHORE_SHORT_QUIET = 20
# The journal changes Whiskers' whole prompt, so the next reply reads all of it again (two minutes or more on a CPU) unless the slots are warmed up first: it waits for a long quiet, which leaves time for that.
JOURNAL_AFTER_QUIET = 10 * 60
CHORE_FORCE_AFTER = 60 * 60
CHORE_CHECK_EVERY = 20  # seconds between looks at whether a chore is due
# While the AI server can't be reached, the chore loop waits longer after each failed try (a random point in the top half of 1, 2, 4, 8 and then 10 minutes), and the outage is logged as one warning, a summary every 5 minutes and one line when it's back.
CHORE_BACKOFF = (60.0, 2.0, 600.0)
PRESENCE_EVERY = 30  # seconds between checks of the status Discord shows


def chore_rules(idle: float, put_off: float, busy: bool) -> tuple[bool, bool, bool]:
    """What the chore loop may do, given how long since the last reply, how long the chores due have been put off and whether anyone is waiting: (a memory chore, writing memories or the one-time look for old gifts, takes its turn now, the journal may be updated, a chore may start)."""
    force = put_off > CHORE_FORCE_AFTER and not busy
    start = idle >= (CHORE_SHORT_QUIET if put_off > CHORE_OVERDUE else CHORE_AFTER_QUIET)
    return force, idle >= JOURNAL_AFTER_QUIET, start


CAT_ACTIVITIES = [
    "chasing a laser dot",
    "napping in a sunbeam",
    "knocking things off the table",
    "staring at the wall",
    "guarding the treat drawer",
    "batting at a string",
    "sitting in a box",
    "judging everyone",
]


class WhiskersBot(commands.Bot):
    def __init__(self, cfg: Config) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.message_content = True
        intents.dm_messages = cfg.allow_dms
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.cfg = cfg
        self.db = Database(cfg.data_dir / "whiskers.db", cfg.bot_name)
        self.engine = create_engine(cfg)
        self.llm = LLMClient(cfg, self.engine)
        self.scheduler = Scheduler()
        self.brain = Brain(cfg, self.db, self.llm, self.scheduler)
        self._background: list[asyncio.Task] = []
        self._setup_done = False
        self._sync_pending = False  # the slash commands couldn't be published at start-up, so on_ready tries again

    @property
    def gateway_up(self) -> bool:
        """Whether the gateway connection is open now. discord.py's `is_ready()` stays true while it reconnects after the internet drops, so it can't tell."""
        ws = getattr(self, "ws", None)
        return ws is not None and ws.open

    async def on_message(self, message: discord.Message) -> None:
        """Chat is handled by cogs/chat.py; there are no prefix commands."""

    async def setup_hook(self) -> None:
        # discord.py runs this inside login(), and resilience.start_with_retry runs login() again after one that failed for a network reason, so it does its work once.
        if self._setup_done:
            return
        self.version = code_version()
        log.info("Whiskers code version: %s", self.version)
        await self.db.connect()
        await self.engine.start()  # downloads and loads in the background; the bot comes online meanwhile
        for extension in EXTENSIONS:
            if extension not in self.extensions:
                await self.load_extension(extension)
        self.tree.on_error = self._on_command_error
        try:
            await self._sync_commands()
        except Exception as error:
            if not is_transient_error(error):
                raise
            self._sync_pending = True
            log.warning(
                "Couldn't publish the slash commands (%s); trying again once connected to Discord.", describe(error)
            )
        self._background = [asyncio.create_task(self._chores()), asyncio.create_task(self._presence())]
        self._setup_done = True

    async def on_ready(self) -> None:
        resilience.tracker("discord").record_recovery()
        resilience.tracker("network").record_recovery()
        if self._sync_pending:
            try:
                await self._sync_commands()
                self._sync_pending = False
            except DISCORD_REST_ERRORS as error:
                log.warning(
                    "Still couldn't publish the slash commands (%s); trying again at the next new session.",
                    describe(error),
                )

    async def on_resumed(self) -> None:
        resilience.tracker("discord").record_recovery()
        resilience.tracker("network").record_recovery()

    async def close(self) -> None:
        for task in self._background:
            task.cancel()
        if not self.is_closed():
            try:  # so after the restart each channel picks up where it left off instead of reading it all again
                await asyncio.wait_for(self.llm.save_open_conversations(), timeout=20)
            except Exception as error:
                log.warning("Couldn't save the open conversations before shutting down: %s", error or "too slow")
        await self.engine.stop()
        await self.llm.close()
        await super().close()
        await self.db.close()

    async def _sync_commands(self) -> None:
        """Publish slash commands, but only when they've changed since the last start."""
        payload = json.dumps([c.to_dict(self.tree) for c in self.tree.get_commands()], sort_keys=True)
        digest = hashlib.sha256(f"{self.application_id}:{payload}".encode()).hexdigest()
        marker = self.cfg.data_dir / "commands.sha256"
        if marker.exists() and marker.read_text().strip() == digest:
            return
        await self.tree.sync()
        marker.write_text(digest)
        log.info("Slash commands published. They can take a minute to show up in Discord.")

    async def _on_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        if isinstance(error, app_commands.CheckFailure) and interaction.response.is_done():
            return
        log.error(
            "Command /%s failed", interaction.command.qualified_name if interaction.command else "?", exc_info=error
        )
        text = "Something went wrong running that command."
        if isinstance(error, app_commands.CheckFailure):
            text = "You can't use this command here."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        except DISCORD_REST_ERRORS:
            pass

    async def _chores(self) -> None:
        """While nobody's talking to Whiskers, turn chat into memories and let it grow."""
        last_prune = 0.0
        waiting_since: float | None = None  # when the chores due now first had to wait
        backoff = Backoff(*CHORE_BACKOFF)
        outage = resilience.tracker("llm")
        while True:
            await asyncio.sleep(CHORE_CHECK_EVERY)
            try:
                if time.monotonic() - last_prune > 6 * 3600:
                    await self.db.prune()
                    last_prune = time.monotonic()
                if not self.engine.ready:
                    continue
                put_off = time.monotonic() - waiting_since if waiting_since else 0.0
                force, journal, start = chore_rules(self.scheduler.idle_for(), put_off, self.scheduler.busy)
                if force:
                    chore = await self.brain.next_chore(journal=False, warm_up=False)
                    if chore is not None:
                        log.info(
                            "Whiskers has been too busy for its memory chores (memories, old gifts) for %.0f "
                            "minutes, so it takes its turn now.",
                            put_off / 60,
                        )
                        if await self.scheduler.run_chore(chore, take_turn=True):
                            waiting_since = None
                            outage.record_recovery()
                            backoff.reset()
                        continue
                chore = await self.brain.next_chore(journal=journal)
                if chore is None:
                    waiting_since = None
                    continue
                waiting_since = waiting_since or time.monotonic()
                if not start:
                    continue
                done = await self.scheduler.run_chore(chore)
                if done:
                    waiting_since = None
                    outage.record_recovery()
                    backoff.reset()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                cause = transient_cause(error)
                if cause is None:
                    log.exception("A background chore failed; it will be retried")
                    await asyncio.sleep(60)
                    continue
                # The AI server (an external one, or llama-server while it restarts) can't be reached: count it and wait longer each time, without a traceback.
                outage.record_failure(cause, "a background chore")
                await asyncio.sleep(backoff.next_delay())

    async def _presence(self) -> None:
        await self.wait_until_ready()
        shown: tuple[str, discord.Status] | None = None
        activity, rotate_at = random.choice(CAT_ACTIVITIES), 0.0
        while not self.is_closed():
            if self.engine.ready:
                if time.monotonic() > rotate_at:
                    activity, rotate_at = random.choice(CAT_ACTIVITIES), time.monotonic() + 1800
                wanted = (activity, discord.Status.online)
            else:
                wanted = (f"💤 waking up: {self.engine.status}"[:128], discord.Status.idle)
            if wanted != shown and self.gateway_up:
                try:
                    await self.change_presence(status=wanted[1], activity=discord.CustomActivity(name=wanted[0]))
                    shown = wanted
                except (*DISCORD_REST_ERRORS, discord.ConnectionClosed):
                    pass  # the connection dropped under it: tried again at the next check
                except Exception:
                    log.exception("Couldn't update the status Discord shows; trying again at the next check")
            elif not self.gateway_up:
                shown = None  # a new gateway session starts without a status, so it's sent again once connected
            await asyncio.sleep(PRESENCE_EVERY)
