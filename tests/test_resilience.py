"""What Whiskers does when the host loses its internet: which errors count as an outage, the waits between tries, the few log lines an outage makes instead of a traceback per try, a start that waits for Discord, a stop in the middle of a wait, the engine's downloads, the chores, the status, mischief and the reply paths. Nothing here touches the network."""

import asyncio
import dataclasses
import errno
import gzip
import logging
import socket
import ssl
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import discord
import pytest

import whiskers.bot as bot_module
import whiskers.engine as engine_module
import whiskers.resilience as R
from whiskers.engine import EngineError, ManagedEngine
from whiskers.llm import LLMError

ROOT = Path(__file__).resolve().parent.parent


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Every test starts with no outage and a clock it can move."""
    R._trackers.clear()
    clock = Clock()
    monkeypatch.setattr(R, "clock", clock)
    yield clock
    R._trackers.clear()


def http_error(status):
    return discord.HTTPException(SimpleNamespace(status=status, reason="x"), "x")


def closed(code):
    return discord.ConnectionClosed(SimpleNamespace(close_code=code), shard_id=None)


def lost():
    """What a dropped connection to the AI server looks like by the time the chores see it."""
    try:
        try:
            raise aiohttp.ClientConnectionError("Cannot connect to host 127.0.0.1:8080")
        except aiohttp.ClientConnectionError as error:
            raise LLMError(f"couldn't reach the AI engine: {error}") from error
    except LLMError as wrapped:
        return wrapped


def outage_lines(caplog, text):
    return [r for r in caplog.records if r.name == "whiskers.resilience" and text in r.getMessage()]


# ---- the module ----


def test_errors_waiting_can_fix_are_told_apart_from_bugs_and_settings():
    transient = [
        aiohttp.ClientConnectionError("x"),
        aiohttp.ServerDisconnectedError(),
        aiohttp.ClientPayloadError("cut"),
        ConnectionResetError(),
        ConnectionRefusedError(),
        TimeoutError(),
        asyncio.TimeoutError(),
        socket.gaierror(-3, "Temporary failure in name resolution"),
        OSError(errno.ENETUNREACH, "Network is unreachable"),
        OSError("x"),
        discord.GatewayNotFound(),
        http_error(500),
        http_error(503),
        http_error(429),
        closed(1006),
        closed(1001),
        aiohttp.ClientResponseError(None, (), status=502),
        EOFError(),
    ]
    not_transient = [
        discord.LoginFailure("bad token"),
        discord.PrivilegedIntentsRequired(None),
        http_error(400),
        http_error(403),
        http_error(404),
        closed(4004),
        closed(4014),
        aiohttp.ClientResponseError(None, (), status=404),
        aiohttp.InvalidURL("x"),
        aiohttp.ClientConnectorCertificateError(
            aiohttp.client_reqrep.ConnectionKey("discord.com", 443, True, True, None, None, None),
            ssl.SSLCertVerificationError(1, "certificate verify failed"),
        ),
        aiohttp.ServerFingerprintMismatch(b"a", b"b", "discord.com", 443),
        FileNotFoundError(2, "no such file"),
        PermissionError(13, "denied"),
        ValueError("bug"),
        KeyError("bug"),
        asyncio.CancelledError(),
        KeyboardInterrupt(),
        SystemExit(1),
        EngineError("MODEL_PATH missing"),
        LLMError("HTTP 400: bad request"),
    ]
    assert [e for e in transient if not R.is_transient_error(e)] == []
    assert [e for e in not_transient if R.is_transient_error(e)] == []


def test_a_wrapped_lost_connection_is_found_behind_the_bots_own_errors():
    assert isinstance(R.transient_cause(lost()), aiohttp.ClientConnectionError)
    try:
        try:
            raise socket.gaierror(-3, "Temporary failure in name resolution")
        except OSError as error:
            raise EngineError("downloading the model failed") from error
    except EngineError as wrapped:
        assert isinstance(R.transient_cause(wrapped), socket.gaierror)
    assert R.transient_cause(LLMError("HTTP 400")) is None
    assert R.transient_cause(None) is None


def test_no_new_dependency_and_no_mysql_branch_without_asyncmy():
    requirements = (ROOT / "requirements.txt").read_text().lower()
    assert "asyncmy" not in requirements and "aiodns" not in requirements
    assert R.mysql_errors is None  # not installed here: the classifier works without it
    assert R.dependency_of(TimeoutError()) == "network"


def test_the_waits_double_up_to_their_cap_with_jitter():
    top = R.Backoff(2.0, 2.0, 60.0, rand=lambda: 1.0)
    assert [top.next_delay() for _ in range(7)] == [2, 4, 8, 16, 32, 60, 60]
    low = R.Backoff(2.0, 2.0, 60.0, rand=lambda: 0.0)
    assert [low.next_delay() for _ in range(3)] == [1, 2, 4]
    top.reset()
    assert top.next_delay() == 2


def test_a_wait_ends_at_once_when_the_bot_stops():
    async def go():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(0.05, stop.set)
        began = time.monotonic()
        assert await R.sleep_or_stop(60, stop) is True
        assert time.monotonic() - began < 0.2
        assert await R.sleep_or_stop(0.01, asyncio.Event()) is False

    asyncio.run(go())


def test_an_outage_is_one_warning_a_summary_every_five_minutes_and_one_line_when_its_over(fresh, caplog):
    caplog.set_level(logging.INFO, logger="whiskers.resilience")
    outage = R.tracker("llm")
    assert outage.record_failure(TimeoutError(), "a chore") is True
    for _ in range(9):
        outage.record_failure(TimeoutError())
    assert len(caplog.records) == 1 and caplog.records[0].levelno == logging.WARNING
    fresh.now += 300
    outage.record_failure(TimeoutError())
    assert len(caplog.records) == 2 and "still can't be reached after 5 min" in caplog.records[1].getMessage()
    assert outage.record_recovery() is True and outage.record_recovery() is False
    assert len(caplog.records) == 3 and caplog.records[2].levelno == logging.INFO
    assert "is back" in caplog.records[2].getMessage() and "11 failures" in caplog.records[2].getMessage()
    outage.record_failure(TimeoutError())
    fresh.now += R.QUIET_SECONDS
    assert outage.offline is False  # nothing reported its end: it ends by itself after a quiet spell
    assert R.tracker("llm") is outage and R.offline() == []


def make_record(name, msg, error):
    return logging.LogRecord(
        name, logging.ERROR, __file__, 1, msg, (2.5,) if "%" in msg else (), (type(error), error, None)
    )


def test_discord_pys_reconnect_traceback_storm_becomes_one_warning(caplog):
    caplog.set_level(logging.INFO, logger="whiskers.resilience")
    keep = R.OutageLogFilter()
    records = [
        make_record(
            "discord.client", "Attempting a reconnect in %.2fs", OSError(errno.ENETUNREACH, "Network is unreachable")
        )
        for _ in range(10)
    ]
    assert [keep.filter(r) for r in records] == [False] * 10
    assert R.tracker("discord").failures == 10 and len(outage_lines(caplog, "Outage: Discord")) == 1
    assert keep.filter(make_record("discord.client", "Ignoring exception in on_message", ValueError("bug"))) is True
    assert keep.filter(make_record("whiskers.chat", "Replying failed", ValueError("bug"))) is True
    # While Discord is known to be down, a network error from Whiskers' own code is counted too.
    assert keep.filter(make_record("whiskers.chat", "Replying failed", TimeoutError())) is False
    R.tracker("discord").record_recovery()
    assert keep.filter(make_record("whiskers.chat", "Replying failed", TimeoutError())) is True


def test_the_filter_goes_on_the_root_handlers_once():
    handler = logging.NullHandler()
    R.install_outage_log_filter([handler])
    R.install_outage_log_filter([handler])
    assert sum(isinstance(f, R.OutageLogFilter) for f in handler.filters) == 1


def test_one_suppressed_record_across_multiple_handlers_is_counted_once():
    # main.setup_logging attaches both a file handler and a console handler to root; one error must count once, not twice.
    class Sink(logging.Handler):
        def emit(self, record):
            pass

    first, second = Sink(), Sink()
    R.install_outage_log_filter([first, second])
    logger = logging.getLogger("discord.client.test_two_handlers")
    logger.propagate = False
    logger.handlers[:] = [first, second]
    try:
        try:
            raise aiohttp.ClientConnectionError("down")
        except aiohttp.ClientError:
            logger.exception("Attempting a reconnect in %.2fs", 1.0)
        assert R.tracker("network").failures == 1
    finally:
        logger.handlers.clear()


# ---- starting and stopping ----


class FakeBot:
    """Just what start_with_retry and run_bot use: a login that fails `failures` times (running setup_hook only when it works, like discord.py), then a connect that returns."""

    def __init__(self, failures=0, error=None):
        self.failures = failures
        self.error = error or socket.gaierror(-3, "Temporary failure in name resolution")
        self.logins = self.setups = self.connects = self.http_closes = 0
        self.closed = False
        self.http = SimpleNamespace(close=self._close_http)
        self.on_login = None

    async def _close_http(self):
        self.http_closes += 1

    def is_closed(self):
        return self.closed

    async def login(self, token):
        self.logins += 1
        if self.on_login:
            self.on_login(self)
        if self.logins <= self.failures:
            raise self.error
        self.setups += 1

    async def connect(self, *, reconnect):
        assert reconnect is True
        self.connects += 1

    async def close(self):
        self.closed = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()


def test_a_start_during_an_outage_waits_and_logs_in_once_it_is_back(caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="whiskers.resilience")
    waits = []

    async def no_wait(delay, stop=None):
        waits.append(delay)
        return False

    monkeypatch.setattr(R, "sleep_or_stop", no_wait)
    bot = FakeBot(failures=3)
    asyncio.run(R.start_with_retry(bot, "token"))
    assert (bot.logins, bot.setups, bot.connects, bot.http_closes, len(waits)) == (4, 1, 1, 3, 3)
    assert len(outage_lines(caplog, "Outage: Discord can't be reached")) == 1
    assert len(outage_lines(caplog, "Outage over: Discord")) == 1
    assert not [r for r in caplog.records if r.exc_info]


def test_real_discord_client_retries_login_without_reusing_closed_connector(monkeypatch):
    async def no_wait(delay, stop=None):
        return False

    monkeypatch.setattr(R, "sleep_or_stop", no_wait)

    async def go():
        client = discord.Client(intents=discord.Intents.none())
        try:
            orig_request = client.http.request
            calls = 0

            async def flaky_request(route, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise OSError(errno.ENETUNREACH, "Network is unreachable")
                if client.http._HTTPClient__session.closed:
                    raise RuntimeError("Session is closed")
                if route.path == "/users/@me":
                    return {"id": "1", "username": "bot", "discriminator": "0", "avatar": None, "bot": True}
                if route.path == "/oauth2/applications/@me":
                    return {
                        "id": "1",
                        "name": "bot",
                        "icon": None,
                        "description": "",
                        "bot_public": True,
                        "bot_require_code_grant": False,
                        "verify_key": "0",
                        "owner": {"id": "2", "username": "owner", "discriminator": "0", "avatar": None},
                        "flags": 0,
                    }
                return await orig_request(route, **kwargs)

            client.http.request = flaky_request
            connected = []

            async def fake_connect(*, reconnect=True):
                connected.append(reconnect)

            client.connect = fake_connect
            await R.start_with_retry(client, "fake-token", asyncio.Event(), backoff=R.Backoff(rand=lambda: 1.0))
            assert connected == [True] and calls >= 2
        finally:
            await client.close()

    asyncio.run(go())


@pytest.mark.parametrize(
    "error", [discord.LoginFailure("bad token"), discord.PrivilegedIntentsRequired(None), ValueError("bug")]
)
def test_a_wrong_token_missing_intents_or_a_bug_end_the_start_at_once(error, monkeypatch):
    waits = []

    async def no_wait(delay, stop=None):
        waits.append(delay)
        return False

    monkeypatch.setattr(R, "sleep_or_stop", no_wait)
    bot = FakeBot(failures=99, error=error)
    with pytest.raises(type(error)):
        asyncio.run(R.start_with_retry(bot, "token"))
    assert bot.logins == 1 and waits == [] and bot.connects == 0


def test_a_stop_during_a_wait_between_logins_ends_the_start_at_once():
    async def go():
        stop = asyncio.Event()
        bot = FakeBot(failures=99)
        asyncio.get_running_loop().call_later(0.05, stop.set)
        began = time.monotonic()
        await R.start_with_retry(bot, "token", stop, backoff=R.Backoff(30, 2, 60))
        return time.monotonic() - began, bot

    took, bot = asyncio.run(go())
    assert took < 0.2 and bot.connects == 0 and bot.logins == 1


@pytest.mark.parametrize("which", ["SIGTERM", "SIGINT"])
def test_a_signal_in_the_middle_of_an_outage_stops_the_bot_cleanly(which, monkeypatch):
    loop_class = type(asyncio.new_event_loop())
    handlers = {}
    monkeypatch.setattr(
        loop_class, "add_signal_handler", lambda self, sig, callback: handlers.__setitem__(sig, callback), raising=False
    )
    monkeypatch.setattr(R.sys, "platform", "linux")  # the signal hooks are set off Windows
    bot = FakeBot(failures=10**6)

    def signal_on_second_login(b):
        if b.logins == 2:
            asyncio.get_running_loop().call_later(0.05, handlers[getattr(R.signal, which)])

    bot.on_login = signal_on_second_login
    real = R.Backoff
    monkeypatch.setattr(
        R, "Backoff", lambda: real(0.01, 1000.0, 600.0)
    )  # a quick first wait, then a long one the signal has to cut short
    began = time.monotonic()
    R.run_bot(bot, "token")
    assert time.monotonic() - began < 1.5
    assert bot.closed and bot.stopping.is_set() and bot.connects == 0
    assert set(handlers) == {R.signal.SIGTERM, R.signal.SIGINT}


def test_main_starts_the_bot_through_run_bot_with_the_filter_installed(cfg, monkeypatch):
    import main

    started = {}
    monkeypatch.setattr(main, "sync_with_git", lambda: None)
    monkeypatch.setattr(main, "setup_logging", lambda c: None)
    monkeypatch.setattr("whiskers.config.load_config", lambda: dataclasses.replace(cfg, discord_token="token"))
    monkeypatch.setattr("whiskers.resilience.run_bot", lambda bot, token: started.update(bot=bot, token=token))
    monkeypatch.setattr("whiskers.resilience.install_outage_log_filter", lambda: started.update(filtered=True))
    main.main()
    assert started["token"] == "token" and started["filtered"] and isinstance(started["bot"], bot_module.WhiskersBot)


def test_setup_hook_defers_publishing_commands_while_discord_cant_be_reached_and_runs_once(cfg, monkeypatch, caplog):
    async def go():
        bot = bot_module.WhiskersBot(cfg)

        async def no_engine():
            return None

        bot.engine.start = no_engine
        syncs = []

        async def sync_down():
            syncs.append("down")
            raise aiohttp.ClientConnectionError("Cannot connect to host discord.com:443")

        bot._sync_commands = sync_down
        async with bot:
            await bot.setup_hook()
            assert bot._sync_pending and len(bot._background) == 2 and syncs == ["down"]
            first = list(bot._background)
            await bot.setup_hook()  # login() run again by start_with_retry: nothing is done twice
            assert bot._background == first and syncs == ["down"]

            async def sync_up():
                syncs.append("up")

            bot._sync_commands = sync_up
            await bot.on_ready()
            assert not bot._sync_pending and syncs == ["down", "up"]
            await bot.on_ready()
            assert syncs == ["down", "up"]

    caplog.set_level(logging.WARNING)
    asyncio.run(go())
    assert any("Couldn't publish the slash commands" in r.getMessage() for r in caplog.records)


def test_setup_hook_still_fails_on_a_command_that_discord_refuses(cfg):
    async def go():
        bot = bot_module.WhiskersBot(cfg)

        async def no_engine():
            return None

        async def refused():
            raise http_error(400)

        bot.engine.start, bot._sync_commands = no_engine, refused
        async with bot:
            with pytest.raises(discord.HTTPException):
                await bot.setup_hook()

    asyncio.run(go())


def test_the_gateway_counts_as_up_only_while_its_socket_is_open(cfg):
    bot = bot_module.WhiskersBot(cfg)
    assert bot.gateway_up is False
    bot.ws = SimpleNamespace(open=False)
    assert bot.gateway_up is False
    bot.ws = SimpleNamespace(open=True)
    assert bot.gateway_up is True


# ---- background work ----


def test_the_status_loop_survives_a_dropped_connection_and_waits_while_the_gateway_is_down(monkeypatch, caplog):
    monkeypatch.setattr(bot_module, "PRESENCE_EVERY", 0)
    sent, turns = [], {"n": 0}
    errors = [
        aiohttp.ClientConnectionError("Cannot write to closing transport"),
        closed(1006),
        OSError(errno.ECONNRESET, "reset"),
    ]

    async def change_presence(status, activity):
        sent.append(activity.name)
        if errors:
            raise errors.pop(0)

    async def ready():
        return None

    def is_closed():
        turns["n"] += 1
        return turns["n"] > 12

    me = SimpleNamespace(
        wait_until_ready=ready,
        is_closed=is_closed,
        engine=SimpleNamespace(ready=True, status="ready"),
        change_presence=change_presence,
        gateway_up=False,
    )

    async def go():
        task = asyncio.ensure_future(bot_module.WhiskersBot._presence(me))
        for _ in range(3):
            await asyncio.sleep(0)
        assert sent == []  # nothing is sent while the gateway is down
        me.gateway_up = True
        await asyncio.wait_for(task, 2)

    asyncio.run(go())
    assert len(sent) == 4  # three failures, each tried again at the next check, then it shows
    assert not [r for r in caplog.records if r.exc_info]  # a dropped connection is expected, not a bug: no traceback


def test_the_chores_count_an_unreachable_ai_server_quietly_and_wait_longer_each_time(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    real_sleep = asyncio.sleep
    waits = []

    async def quick(seconds):
        waits.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(bot_module, "asyncio", SimpleNamespace(sleep=quick, CancelledError=asyncio.CancelledError))
    monkeypatch.setattr(bot_module, "CHORE_BACKOFF", (60.0, 2.0, 600.0))
    outcomes = [lost() for _ in range(6)] + [True, ValueError("a real bug"), True]
    ran = []

    async def run_chore(chore, take_turn=False):
        ran.append(chore)
        result = outcomes.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def next_chore(journal=True, warm_up=True):
        return "memories"

    async def prune():
        return None

    scheduler = SimpleNamespace(idle_for=lambda: 10_000, busy=False, run_chore=run_chore)
    me = SimpleNamespace(
        db=SimpleNamespace(prune=prune),
        engine=SimpleNamespace(ready=True),
        scheduler=scheduler,
        brain=SimpleNamespace(next_chore=next_chore),
    )

    async def go():
        task = asyncio.ensure_future(bot_module.WhiskersBot._chores(me))
        while outcomes:
            await real_sleep(0)
        task.cancel()

    asyncio.run(go())
    backoff_waits = [w for w in waits if w not in (bot_module.CHORE_CHECK_EVERY, 60)]
    tops = [
        min(600.0, 60.0 * 2**i) for i in range(6)
    ]  # 60, 120, 240, 480, 600, 600: each wait in the top half of its step
    assert len(backoff_waits) == 6 and all(top / 2 <= w <= top for w, top in zip(backoff_waits, tops)), backoff_waits
    assert len(outage_lines(caplog, "Outage: the AI server")) == 1
    assert len(outage_lines(caplog, "Outage over: the AI server")) == 1
    tracebacks = [r for r in caplog.records if r.exc_info]
    assert len(tracebacks) == 1 and "ValueError" in str(tracebacks[0].exc_info[1].__class__)  # a real bug still shows


def test_a_memory_chunk_is_never_skipped_because_the_ai_server_was_down(cfg, tmp_path):
    from test_brain import brain_with, incoming
    from whiskers.db import GuildSettings

    async def go():
        brain = brain_with(cfg, tmp_path, "{}")
        await brain.db.connect()
        for i in range(3):
            await brain.observe(incoming(f"*plays {i}*", author=2, message_id=700 + i), GuildSettings(), 0)
        rows = await brain.db.recent_messages(10, 10)

        async def down(messages, kwargs):
            raise lost()

        brain.llm.answer = down
        for _ in range(5):
            with pytest.raises(LLMError):
                await brain.summarize(rows)
        assert brain._chore_failures.get(rows[0].id) is None  # an outage doesn't count towards skipping the chunk

        async def broken(messages, kwargs):
            raise LLMError("HTTP 400: the prompt is too long")

        brain.llm.answer = broken
        for _ in range(2):
            with pytest.raises(LLMError):
                await brain.summarize(rows)
        assert await brain.summarize(rows) is None  # a chunk that really can't be summarised is still skipped after 3
        await brain.db.close()

    asyncio.run(go())


def test_mischief_waits_while_the_gateway_is_down():
    from whiskers.cogs.chat import Chat

    async def must_not_be_read(*args):
        raise AssertionError("mischief looked for a channel while the gateway was down")

    bot = SimpleNamespace(
        engine=SimpleNamespace(ready=True),
        scheduler=SimpleNamespace(busy=False),
        gateway_up=False,
        guilds=[SimpleNamespace(id=1)],
        db=SimpleNamespace(guild_settings=must_not_be_read),
    )
    asyncio.run(Chat(bot).start_mischief())


def test_a_dropped_connection_never_escapes_the_reply_paths():
    from whiskers.cogs.chat import Chat, typing_indicator

    class Typing:
        async def __aenter__(self):
            raise aiohttp.ClientConnectionError("Cannot connect to host discord.com:443")

    async def add_reaction(emoji):
        raise OSError(errno.ENETUNREACH, "Network is unreachable")

    async def go():
        async with typing_indicator(SimpleNamespace(typing=Typing)):
            pass
        await Chat(SimpleNamespace())._react(
            SimpleNamespace(add_reaction=add_reaction, channel=SimpleNamespace(id=5)), "💤"
        )

    asyncio.run(go())


# ---- the engine's downloads ----


def managed(cfg, tmp_path):
    cfg = dataclasses.replace(
        cfg, data_dir=tmp_path, engine_dir=tmp_path / "engine", models_dir=tmp_path / "models", llm_backend="managed"
    )
    return ManagedEngine(cfg)


def unreachable_download():
    try:
        try:
            raise aiohttp.ClientConnectionError("Cannot connect to host huggingface.co:443")
        except aiohttp.ClientError as error:
            raise EngineError(f"downloading the model failed: {error}") from error
    except EngineError as wrapped:
        return wrapped


def test_a_first_start_during_an_outage_downloads_and_starts_once_the_internet_is_back(
    cfg, tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(engine_module, "DOWNLOAD_BACKOFF", (0.001, 2.0, 0.002))
    engine = managed(cfg, tmp_path)
    tries, statuses, launched = {"n": 0}, [], []

    async def ensure_binary():
        tries["n"] += 1
        statuses.append(engine.status)
        if tries["n"] <= 4:
            raise unreachable_download()
        return Path("llama-server")

    async def ensure_model():
        return Path("model.gguf")

    async def launch(binary, model):
        launched.append((binary, model))
        engine._stopping = True
        engine._proc = SimpleNamespace(wait=lambda: asyncio.sleep(0), returncode=0)

    engine._ensure_binary, engine._ensure_model, engine._launch = ensure_binary, ensure_model, launch
    engine._check_memory = lambda model: None
    asyncio.run(asyncio.wait_for(engine._run(), 2))
    assert launched == [(Path("llama-server"), Path("model.gguf"))] and tries["n"] == 5
    assert any(s.startswith("waiting for the internet") for s in statuses)
    assert len(outage_lines(caplog, "Outage: the download servers")) == 1
    assert len(outage_lines(caplog, "Outage over: the download servers")) == 1
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_setting_that_is_wrong_still_stops_the_engine_at_once(cfg, tmp_path):
    engine = managed(cfg, tmp_path)
    tries = {"n": 0}

    async def ensure_binary():
        tries["n"] += 1
        raise EngineError("LLAMA_SERVER_PATH=/nope doesn't run")

    engine._ensure_binary = ensure_binary
    asyncio.run(asyncio.wait_for(engine._run(), 2))
    assert tries["n"] == 1 and engine.status.startswith("error: LLAMA_SERVER_PATH")


def test_stopping_the_engine_in_the_middle_of_a_wait_is_immediate(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(engine_module, "DOWNLOAD_BACKOFF", (600.0, 2.0, 600.0))
    engine = managed(cfg, tmp_path)

    async def ensure_binary():
        raise unreachable_download()

    engine._ensure_binary = ensure_binary

    async def go():
        await engine.start()
        await asyncio.sleep(0.05)
        assert engine.status.startswith("waiting for the internet")
        began = time.monotonic()
        await engine.stop()
        await asyncio.gather(engine._task, return_exceptions=True)
        return time.monotonic() - began

    assert asyncio.run(go()) < 0.2


def test_github_unreachable_waits_for_the_internet_instead_of_building_from_source(cfg, tmp_path, monkeypatch):
    engine = managed(cfg, tmp_path)
    monkeypatch.setattr(engine_module.system, "release_arch", lambda: "x64")
    monkeypatch.setattr(engine_module.system, "is_musl", lambda: False)
    built = []

    async def download_prebuilt(tag, arch, dest):
        raise unreachable_download()

    async def build(tag, output):
        built.append(tag)

    engine._download_prebuilt, engine._build_from_source = download_prebuilt, build
    with pytest.raises(EngineError):
        asyncio.run(engine._ensure_binary())
    assert built == []


class FakeResponse:
    def __init__(self, status, body, length=None):
        self.status, self._body = status, body
        self.content_length = len(body) if length is None else length
        self.request_info, self.history = None, ()
        self.content = SimpleNamespace(iter_chunked=self._chunks)

    async def _chunks(self, size):
        for start in range(0, len(self._body), 4):
            yield self._body[start : start + 4]


class FakeSession:
    def __init__(self, responses):
        self.responses = responses

    def get(self, url, headers=None, timeout=None):
        response = self.responses.pop(0)

        class Context:
            async def __aenter__(self):
                return response

            async def __aexit__(self, *exc):
                return False

        return Context()


def fast_engine_sleep(monkeypatch):
    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(engine_module, "asyncio", SimpleNamespace(sleep=no_sleep, TimeoutError=asyncio.TimeoutError))


def test_a_download_that_isnt_a_model_is_deleted_instead_of_kept(cfg, tmp_path, monkeypatch):
    engine = managed(cfg, tmp_path)
    dest = tmp_path / "models" / "whiskers.gguf"
    session = FakeSession([FakeResponse(200, b"<html>Sign in to the network</html>")])
    with pytest.raises(EngineError, match="isn't the right kind of file"):
        asyncio.run(
            engine._download(session, "https://example.invalid/m.gguf", dest, "model", magic=engine_module.GGUF_MAGIC)
        )
    assert not dest.exists() and not dest.with_name(dest.name + ".part").exists()
    good = FakeSession([FakeResponse(200, b"GGUF" + b"\0" * 20)])
    asyncio.run(engine._download(good, "https://example.invalid/m.gguf", dest, "model", magic=engine_module.GGUF_MAGIC))
    assert dest.read_bytes().startswith(b"GGUF")


def test_a_download_cut_off_by_the_outage_never_sits_where_a_finished_one_is_looked_for(cfg, tmp_path, monkeypatch):
    fast_engine_sleep(monkeypatch)
    engine = managed(cfg, tmp_path)
    dest = tmp_path / "models" / "whiskers.gguf"
    cut = [FakeResponse(200, b"GGUF" + b"\0" * 8, length=1000) for _ in range(5)]
    with pytest.raises(EngineError) as raised:
        asyncio.run(
            engine._download(
                FakeSession(cut), "https://example.invalid/m.gguf", dest, "model", magic=engine_module.GGUF_MAGIC
            )
        )
    assert R.transient_cause(raised.value) is not None  # so _prepare waits for the internet and tries again
    assert not dest.exists() and dest.with_name(dest.name + ".part").exists()  # kept only as the part to resume from


def test_an_engine_archive_that_wont_unpack_is_removed(cfg, tmp_path):
    engine = managed(cfg, tmp_path)

    async def download(session, url, dest, label, **kwargs):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(gzip.compress(b"not a tar archive at all"))

    engine._download = download
    dest = tmp_path / "engine" / "b1" / "prebuilt"
    with pytest.raises(tarfile.TarError):
        asyncio.run(engine._download_prebuilt("b1", "x64", dest))
    assert list((tmp_path / "engine").glob("*.tar.gz")) == [] and not (dest.parent / "unpack").exists()
