"""Listens to Discord messages and hands them to the brain."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from collections.abc import AsyncIterator

import discord
from discord.ext import commands

from ..brain import MISCHIEF, MISCHIEF_AROUND, Incoming, ReplyJob, chattiness_for, is_allowed, rule_for
from ..db import GuildSettings
from ..llm import LLMError
from ..resilience import DISCORD_REST_ERRORS, dependency_of, tracker, transient_cause
from ..text import person_name, readable, split_message

if TYPE_CHECKING:
    from ..bot import WhiskersBot

log = logging.getLogger("whiskers.chat")

CHAT_MESSAGE_TYPES = (discord.MessageType.default, discord.MessageType.reply)
MISCHIEF_CHECK = 60  # seconds between looking for a quiet home channel to start some trouble in


def channel_chain(channel: discord.abc.Messageable) -> list[int]:
    """The channel, its parent channel (for threads) and its category: where rules are looked up."""
    chain = [channel.id]
    base = channel
    if isinstance(channel, discord.Thread):
        chain.append(channel.parent_id)
        base = channel.parent
    category_id = getattr(base, "category_id", None)
    if category_id:
        chain.append(category_id)
    return chain


@asynccontextmanager
async def typing_indicator(channel: discord.abc.Messageable) -> AsyncIterator[None]:
    """Show "Whiskers is typing..." without failing the reply if Discord refuses or can't be reached."""
    typing = channel.typing()
    try:
        await typing.__aenter__()
    except DISCORD_REST_ERRORS:
        typing = None
    try:
        yield
    finally:
        if typing is not None:
            await typing.__aexit__(None, None, None)


class Chat(commands.Cog):
    def __init__(self, bot: WhiskersBot) -> None:
        self.bot = bot
        self._tasks: set[asyncio.Task] = set()
        self._cant_react: set[int] = set()  # channels where Discord refused an emoji reaction
        self._mischief: asyncio.Task | None = None

    async def cog_load(self) -> None:
        self._mischief = asyncio.create_task(self._mischief_loop())

    async def cog_unload(self) -> None:
        if self._mischief:
            self._mischief.cancel()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        self.bot.brain.user_id = self.bot.user.id
        for guild in self.bot.guilds:
            settings = await self.bot.db.guild_settings(guild.id)
            self.bot.brain.set_owner(guild.id, settings.owner_id or guild.owner_id or 0)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.webhook_id or message.type not in CHAT_MESSAGE_TYPES:
            return
        bot = self.bot
        home = False
        if message.guild is None:
            if not bot.cfg.allow_dms:
                return
            settings, chattiness = GuildSettings(), 0
        else:
            settings = await bot.db.guild_settings(message.guild.id)
            rules = await bot.db.channel_rules(message.guild.id)
            chain = channel_chain(message.channel)
            if not is_allowed(settings, rules, chain):
                return  # Whiskers doesn't live here, so it doesn't read or remember this channel
            chattiness = chattiness_for(settings, rules, chain)
            home = rule_for(rules, chain) == "allow"  # its home channels: it answers every message

        incoming = self._incoming(message)
        if incoming is None:
            return
        if message.guild is not None:
            incoming.owner_id = settings.owner_id or message.guild.owner_id or 0
        decision = await bot.brain.observe(incoming, settings, chattiness, home=home)
        if decision.reaction:
            await self._react(message, decision.reaction)
        if not decision.reply or not self._can_send(message.channel):
            return
        if not bot.engine.ready or bot.brain.too_busy(decision.reply, incoming):
            if decision.to_me:
                await self._react(message, "💤")  # asleep (still loading) or too many people waiting
            return
        job = bot.brain.submit(decision.reply, incoming)
        if job:
            task = asyncio.create_task(self._answer(job, message.channel))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _mischief_loop(self) -> None:
        """Every minute, see whether Whiskers feels like starting some trouble in a quiet home channel."""
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            await asyncio.sleep(MISCHIEF_CHECK)
            try:
                await self.start_mischief()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                cause = transient_cause(error)
                if cause is None:
                    log.exception("Couldn't start any mischief")
                else:
                    tracker(dependency_of(cause)).record_failure(cause, "starting mischief")

    async def start_mischief(self) -> None:
        bot = self.bot
        # While the gateway is down the host has most likely lost the internet, so the model isn't asked for a reply that couldn't be posted.
        if not bot.engine.ready or bot.scheduler.busy or not bot.gateway_up:
            return
        for guild in bot.guilds:
            settings = await bot.db.guild_settings(guild.id)
            if MISCHIEF.get(settings.mischief) is None:
                continue
            rules = await bot.db.channel_rules(guild.id)
            for channel_id in await bot.db.active_channels(guild.id, time.time() - MISCHIEF_AROUND):
                channel = guild.get_channel_or_thread(channel_id)
                if channel is None or rule_for(rules, channel_chain(channel)) != "allow" or not self._can_send(channel):
                    continue  # only in its home channels
                job = await bot.brain.start_mischief(
                    guild.id, channel_id, settings.mischief, settings.owner_id or guild.owner_id or 0
                )
                if job:
                    task = asyncio.create_task(self._answer(job, channel))
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
                    return  # one thing at a time

    def _incoming(self, message: discord.Message) -> Incoming | None:
        content = readable(message.clean_content)
        extras = []
        for attachment in message.attachments:
            content_type = attachment.content_type or ""
            if content_type == "image/gif" or attachment.filename.lower().endswith(".gif"):
                extras.append("[sends a gif]")
                continue
            extras.append(
                {"image": "[sends a picture]", "video": "[sends a video]", "audio": "[sends a voice clip]"}.get(
                    content_type.split("/")[0], "[sends a file]"
                )
            )
        extras += [f"[sends a sticker: {sticker.name}]" for sticker in message.stickers]
        if not content and message.embeds:
            extras.append("[shares a link]")
        text = " ".join([content, *extras]).strip()
        if not text:
            return None
        me = self.bot.user
        mentions_me = me in message.mentions or any(
            role.tags is not None and role.tags.bot_id == me.id for role in message.role_mentions
        )
        replied = message.reference.resolved if message.reference else None
        replies_to_me = isinstance(replied, discord.Message) and replied.author.id == me.id
        replies_to_other = isinstance(replied, discord.Message) and replied.author.id not in (me.id, message.author.id)
        mentions_other = any(user.id not in (me.id, message.author.id) for user in message.mentions)
        return Incoming(
            message_id=message.id,
            guild_id=message.guild.id if message.guild else 0,
            channel_id=message.channel.id,
            author_id=message.author.id,
            author_name=person_name(message.author.display_name, message.author.name),
            content=text[:1000],
            created_at=message.created_at.timestamp(),
            mentions_me=mentions_me,
            replies_to_me=replies_to_me,
            replies_to_other=replies_to_other,
            mentions_other=mentions_other,
            is_dm=message.guild is None,
        )

    def _can_send(self, channel: discord.abc.Messageable) -> bool:
        if isinstance(channel, (discord.DMChannel, discord.GroupChannel)):
            return True
        permissions = channel.permissions_for(channel.guild.me)
        if isinstance(channel, discord.Thread):
            return permissions.send_messages_in_threads
        return permissions.send_messages

    async def _react(self, message: discord.Message | discord.PartialMessage, emoji: str) -> None:
        try:
            await message.add_reaction(emoji)
        except discord.Forbidden as error:
            channel = message.channel.id
            if channel not in self._cant_react:  # say so once, or a missing permission looks like a quiet cat
                self._cant_react.add(channel)
                log.warning(
                    "Can't add emoji reactions in %s (it needs the Add Reactions and Read Message History "
                    "permissions): %s",
                    channel,
                    error,
                )
        except DISCORD_REST_ERRORS:
            pass

    async def _answer(self, job: ReplyJob, channel: discord.abc.Messageable) -> None:
        msg = job.message
        settings = await self.bot.db.guild_settings(msg.guild_id) if msg.guild_id else GuildSettings()

        async def deliver(text: str) -> int | None:
            msg = job.message  # the newest message it answers: more may have come in while the reply waited
            reference = None
            answering = job.kind != "mischief"  # mischief Whiskers started himself isn't an answer to anyone
            if answering and (job.kind == "direct" or self.bot.brain.last_message_id(msg.channel_id) != msg.message_id):
                reference = discord.MessageReference(
                    message_id=msg.message_id,
                    channel_id=msg.channel_id,
                    guild_id=msg.guild_id or None,
                    fail_if_not_exists=False,
                )
            allowed = discord.AllowedMentions(
                everyone=False, roles=False, users=False, replied_user=settings.ping_on_reply
            )
            first: int | None = None
            for chunk in split_message(text):
                try:
                    sent = await channel.send(
                        chunk, reference=reference if first is None else None, allowed_mentions=allowed
                    )
                except DISCORD_REST_ERRORS as error:
                    log.warning("Couldn't send a reply in %s: %s", msg.channel_id, error or type(error).__name__)
                    break
                first = first or sent.id
            return first

        async def react(message_id: int, emoji: str) -> None:
            partial = getattr(channel, "get_partial_message", None)
            if partial:
                await self._react(partial(message_id), emoji)

        try:
            await self.bot.brain.respond(
                job,
                typing=lambda: typing_indicator(channel),
                deliver=deliver,
                react=react if settings.reactions and msg.guild_id else None,
            )
        except LLMError as error:
            log.warning("Couldn't think of a reply: %s", error)
        except Exception:
            log.exception("Replying failed")

    # Keep the stored chat in line with Discord when people edit or delete messages.

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await self.bot.db.delete_messages([payload.message_id])

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        await self.bot.db.delete_messages(list(payload.message_ids))

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        message = getattr(payload, "message", None)
        content = message.clean_content if isinstance(message, discord.Message) else payload.data.get("content")
        if content:
            await self.bot.db.update_message(payload.message_id, readable(content))


async def setup(bot: WhiskersBot) -> None:
    await bot.add_cog(Chat(bot))
