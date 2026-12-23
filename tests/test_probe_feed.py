"""The plugin serves the feed (1.1.3): a port and a key set, the server starts with the loop.

``feed: {port, theme, key_env}`` in the plugin's config entry and the key in the variable
``key_env`` names (``HERMES_DASHBOARD_FEED_KEY`` unless set) turn the feed on. The server starts
where a registration starts its tick loop (the first wire, a takeover after a reload), never in
``register()``, which every Hermes process that loads plugins runs while only the gateway runs
the loop; a reconnect keeps it, ``retire()`` closes it. Every tick publishes the screen's
document, or ``unavailable`` with the notice's own reason; a failure in the feed's code publishes
``unavailable`` with its class and never touches the screen. On fakes and loopback sockets; the
README's ``feed`` block against the engine's own scrub of ``key_env`` variables where the engine
is importable.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import importlib
import json
import logging
import os
import socket
import sys
import textwrap
import threading
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextvars import ContextVar
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from probe_fakes import CHAT, PLUGIN_DIR, FakeAdapter, FakeContext, load_plugin, until

from telegram_dashboard import feed, feed_server
from telegram_dashboard.states import all_states

KEY = "k" * 64
LOGGER = "hermes.plugins.telegram_dashboard_probe"
LIVE_MODULE = "_telegram_dashboard_probe_live"
KEY_MISSING = "feed: set HERMES_DASHBOARD_FEED_KEY (32+ characters) to serve the feed"
# A variable of the owner's choosing, named by the setting's ``key_env`` (ruling R12).
OWN_KEY_ENV = "PHONE_FEED_KEY"
KEY_ENV_NOT_A_NAME = "probe: feed key_env is not a variable name; the feed is off"
SHORT_KEY = "short-feed-key-xyz"
# The key in the gateway process's environment, the launch profile's: no other profile's feed opens
# with it (1.1.4).
PROCESS_KEY = "p" * 64
SECRET_SCOPE = "agent.secret_scope"
BindScope = Callable[[Mapping[str, str], Path], contextlib.AbstractContextManager[None]]
# A warning: neither the default nor the unknown of a document with no screen behind it.
STATE = all_states()[2]


@pytest.fixture(autouse=True)
def fresh_holders() -> Iterator[None]:
    """The feed's bodies and the registry of loops are process-wide: none leaks between tests."""
    for name in (feed_server.HOLDER_MODULE, LIVE_MODULE):
        sys.modules.pop(name, None)
    yield
    for name in (feed_server.HOLDER_MODULE, LIVE_MODULE):
        sys.modules.pop(name, None)


@pytest.fixture
def runtimes() -> Iterator[list[Any]]:
    """Every runtime a test registers, retired after it: the engine's unload, which closes the
    server the runtime started."""
    made: list[Any] = []
    yield made
    for runtime in made:
        runtime.retire()


def _stand_in_scopes() -> ModuleType:
    """What ``agent.secret_scope`` does on a gateway that multiplexes profiles, for the runs with
    no engine: a scope's own value, never the process environment's, and an error outside any."""
    bound: ContextVar[Mapping[str, str] | None] = ContextVar("bound", default=None)

    class UnscopedSecretError(RuntimeError):
        pass

    def get_secret(name: str, default: str | None = None) -> str | None:
        secrets = bound.get()
        if secrets is None:
            raise UnscopedSecretError(name)
        return secrets.get(name, default)

    module = ModuleType(SECRET_SCOPE)
    vars(module).update(
        UnscopedSecretError=UnscopedSecretError,
        get_secret=get_secret,
        set_secret_scope=lambda secrets, profile_home: bound.set(secrets),
        reset_secret_scope=bound.reset,
        set_multiplex_active=lambda active: None,
    )
    return module


@pytest.fixture
def profile_scope(monkeypatch: pytest.MonkeyPatch) -> Iterator[BindScope]:
    """A gateway that multiplexes profiles, by the engine's own ``agent.secret_scope`` where it is
    importable: ``with profile_scope(secrets, home)`` is the scope the engine connects a served
    profile's adapter in, no ``with`` is the launch profile's connect, outside any."""
    try:
        scope = importlib.import_module(SECRET_SCOPE)
    except ModuleNotFoundError:
        scope = _stand_in_scopes()
        monkeypatch.setitem(sys.modules, SECRET_SCOPE, scope)

    @contextlib.contextmanager
    def bind(secrets: Mapping[str, str], home: Path) -> Iterator[None]:
        token = scope.set_secret_scope(secrets, profile_home=str(home))
        try:
            yield
        finally:
            scope.reset_secret_scope(token)

    scope.set_multiplex_active(True)
    try:
        yield bind
    finally:
        scope.set_multiplex_active(False)


def _settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, key: str | None = KEY, **overrides: Any
) -> dict[str, Any]:
    """A temp home, no limits, the key in the environment unless ``key`` is ``None``."""
    for name in [name for name in os.environ if name.startswith("HERMES_DASHBOARD_")]:
        monkeypatch.delenv(name)
    monkeypatch.delenv(OWN_KEY_ENV, raising=False)
    if key is not None:
        monkeypatch.setenv(feed_server.KEY_ENV, key)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return {
        "chat_id": CHAT,
        "period_seconds": 0.01,
        "hermes_home": str(tmp_path),
        "limits_enabled": False,
        **overrides,
    }


async def _snapshot(now: Any) -> Any:
    return STATE.snapshot


def _register(plugin: Any, ctx: FakeContext, runtimes: list[Any]) -> Any:
    """A registration whose ticks collect ``STATE``'s snapshot."""
    runtime = plugin.register(ctx)
    assert runtime is not None
    runtimes.append(runtime)
    runtime.collector = _snapshot
    return runtime


def _wired(runtime: Any, adapter: FakeAdapter, scenario: Callable[[], Awaitable[None]]) -> None:
    async def body() -> None:
        runtime.wire(object(), adapter)
        try:
            await scenario()
        finally:
            runtime.task.cancel()

    asyncio.run(body())


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


def _get(port: int, key: str = KEY) -> tuple[int, bytes]:
    """The feed asked with ``key``: the status and the body."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", feed_server.FEED_PATH, headers={"Authorization": f"Bearer {key}"})
        with connection.getresponse() as response:
            return response.status, response.read()
    finally:
        connection.close()


def _feed_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == feed_server.THREAD_NAME]


def _feed_lines(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.getMessage().startswith("feed:")]


def _waiting(theme: str = "telegram") -> bytes:
    return feed.encode(feed.waiting(period_seconds=1, theme=theme))


def test_no_feed_setting_starts_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
) -> None:
    """No ``feed``: silent, no server, no thread, and no feed work at all (nothing published),
    the key in the environment notwithstanding."""
    with caplog.at_level("DEBUG", logger=LOGGER):
        runtime = _register(load_plugin(), FakeContext(_settings(monkeypatch, tmp_path)), runtimes)
        adapter = FakeAdapter()

        async def scenario() -> None:
            await until(lambda: len(adapter.html_edits) >= 2)
            assert runtime.feed is None and not _feed_threads()

        _wired(runtime, adapter, scenario)

    assert runtime.settings.feed_port is None and runtime.settings.feed_theme == "telegram"
    assert feed_server.HOLDER_MODULE not in sys.modules
    assert not [record for record in caplog.records if "feed" in record.getMessage()]


@pytest.mark.parametrize(
    ("key", "said"),
    [
        (None, [KEY_MISSING]),
        ("   ", [KEY_MISSING]),
        (
            SHORT_KEY,
            [
                "feed: HERMES_DASHBOARD_FEED_KEY must be 32 characters or more; the feed is off",
                KEY_MISSING,
            ],
        ),
    ],
    ids=["absent", "blank", "short"],
)
def test_feed_without_a_key_warns_and_starts_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
    key: str | None,
    said: list[str],
) -> None:
    """A port and no usable key: the WARNING comes when the loop starts, once, never naming the
    key's value; no server, and the screen goes on."""
    port = free_port()
    settings = _settings(monkeypatch, tmp_path, key=key, feed={"port": port})
    with caplog.at_level("DEBUG", logger=LOGGER):
        runtime = _register(load_plugin(), FakeContext(settings), runtimes)
        assert not _feed_lines(caplog)  # nothing at register()
        adapter = FakeAdapter()

        async def scenario() -> None:
            await until(lambda: len(adapter.html_edits) >= 2)

        _wired(runtime, adapter, scenario)

    assert [record.getMessage() for record in _feed_lines(caplog)] == said
    assert all(record.levelno == logging.WARNING for record in _feed_lines(caplog))
    assert runtime.feed is None and not _feed_threads()
    assert feed_server.HOLDER_MODULE not in sys.modules
    assert SHORT_KEY not in caplog.text


def test_the_key_comes_from_the_variable_key_env_names(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
) -> None:
    """Ruling R12: ``key_env`` names the variable the key is read from when the loop starts; the
    default variable, holding another key here, is not read then."""
    port = free_port()
    other = "d" * 64
    settings = _settings(
        monkeypatch, tmp_path, key=other, feed={"port": port, "key_env": OWN_KEY_ENV}
    )
    monkeypatch.setenv(OWN_KEY_ENV, KEY)
    with caplog.at_level("DEBUG", logger=LOGGER):
        runtime = _register(load_plugin(), FakeContext(settings), runtimes)
        adapter = FakeAdapter()

        async def scenario() -> None:
            await until(lambda: adapter.html_edits)
            assert (await asyncio.to_thread(_get, port))[0] == 200
            assert (await asyncio.to_thread(_get, port, other))[0] == 404

        _wired(runtime, adapter, scenario)

    assert runtime.settings.feed_key_env == OWN_KEY_ENV
    assert KEY not in caplog.text and other not in caplog.text


def test_a_missing_key_names_the_variable_key_env_names(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
) -> None:
    """``key_env`` set and its variable empty: the WARNING names that variable, the key in the
    default variable notwithstanding, and no server starts."""
    port = free_port()
    settings = _settings(monkeypatch, tmp_path, feed={"port": port, "key_env": OWN_KEY_ENV})
    with caplog.at_level("DEBUG", logger=LOGGER):
        runtime = _register(load_plugin(), FakeContext(settings), runtimes)
        adapter = FakeAdapter()

        async def scenario() -> None:
            await until(lambda: len(adapter.html_edits) >= 2)

        _wired(runtime, adapter, scenario)

    said = [record.getMessage() for record in _feed_lines(caplog)]
    assert said == [f"feed: set {OWN_KEY_ENV} (32+ characters) to serve the feed"]
    assert runtime.feed is None and not _feed_threads()


def _opened_by(port: int, keys: Mapping[str, str]) -> list[str]:
    """Whose keys open the feed on ``port``."""
    return [owner for owner, key in keys.items() if _get(port, key)[0] == 200]


def test_a_profile_s_feed_opens_with_that_profile_s_key_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
    profile_scope: BindScope,
) -> None:
    """The catalog review of 1.1.3 (hermes-agent#174106): one gateway, two profiles, each with a
    key of its own under the same variable, and the launch profile's in the process environment.
    Each feed opens with its own profile's key, never with the other's or the process's."""
    keys = {"a": "a" * 64, "b": "b" * 64, "process": PROCESS_KEY}
    ports = {"a": free_port(), "b": free_port()}

    async def scenario() -> None:
        started = []
        for name, port in ports.items():
            home = tmp_path / name
            home.mkdir()
            settings = _settings(monkeypatch, home, key=PROCESS_KEY, feed={"port": port})
            runtime = _register(load_plugin(), FakeContext(settings), runtimes)
            with profile_scope({feed_server.KEY_ENV: keys[name]}, home):
                runtime.wire(object(), FakeAdapter())
            started.append(runtime)
        opened = {name: await asyncio.to_thread(_opened_by, ports[name], keys) for name in ports}
        for runtime in started:
            runtime.task.cancel()
        assert opened == {"a": ["a"], "b": ["b"]}

    with caplog.at_level("DEBUG", logger=LOGGER):
        asyncio.run(scenario())
    assert not [owner for owner, key in keys.items() if key in caplog.text]


def test_a_profile_without_a_key_of_its_own_starts_no_feed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
    profile_scope: BindScope,
) -> None:
    """A served profile whose own secrets have no key is a profile with no key: the process's one
    is not taken in its place."""
    settings = _settings(monkeypatch, tmp_path, key=PROCESS_KEY, feed={"port": free_port()})
    with caplog.at_level("DEBUG", logger=LOGGER):
        runtime = _register(load_plugin(), FakeContext(settings), runtimes)
        with profile_scope({"OTHER": "value"}, tmp_path):
            _wired(runtime, FakeAdapter(), lambda: asyncio.sleep(0))

    assert [record.getMessage() for record in _feed_lines(caplog)] == [KEY_MISSING]
    assert runtime.feed is None and not _feed_threads()


def test_a_reload_reads_the_key_in_the_scope_of_the_profile_it_registers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    runtimes: list[Any],
    profile_scope: BindScope,
) -> None:
    """A takeover starts the feed from a callback on the gateway loop, not from ``connect()``: it
    runs in the context ``register()`` ran in, the reloaded profile's scope."""
    port = free_port()
    keys = {"own": KEY, "process": PROCESS_KEY}
    ctx = FakeContext(_settings(monkeypatch, tmp_path, key=PROCESS_KEY, feed={"port": port}))
    first = _register(load_plugin(), ctx, runtimes)

    async def scenario() -> None:
        with profile_scope({feed_server.KEY_ENV: KEY}, tmp_path):
            first.wire(object(), FakeAdapter())
        first.retire()  # the engine's unload
        with profile_scope({feed_server.KEY_ENV: KEY}, tmp_path):
            second = await asyncio.to_thread(_register, load_plugin(), ctx, runtimes)
        await until(lambda: second.feed is not None)
        opened = await asyncio.to_thread(_opened_by, port, keys)
        second.task.cancel()
        assert opened == ["own"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (None, "key not readable outside a profile scope"),
        (ValueError(PROCESS_KEY), "key lookup failed: ValueError"),
    ],
    ids=["outside-any-scope", "the-lookup-raises"],
)
def test_a_key_lookup_that_fails_starts_no_feed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
    profile_scope: BindScope,
    failure: Exception | None,
    reason: str,
) -> None:
    """The lookup fails inside Hermes (outside any scope, as the launch profile connects on a
    multiplexing gateway, or any other error): the port is not opened with the process's key
    instead, one WARNING says why, never the value, and the screen goes on."""
    if failure is not None:

        def broken(name: str, default: str | None = None) -> str | None:
            raise failure

        monkeypatch.setattr(sys.modules[SECRET_SCOPE], "get_secret", broken)
    port = free_port()
    settings = _settings(monkeypatch, tmp_path, key=PROCESS_KEY, feed={"port": port})
    with caplog.at_level("DEBUG", logger=LOGGER):
        runtime = _register(load_plugin(), FakeContext(settings), runtimes)
        adapter = FakeAdapter()

        async def scenario() -> None:
            await until(lambda: len(adapter.html_edits) >= 2)
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", port))  # the port is free
            assert runtime.feed is None and not _feed_threads()

        _wired(runtime, adapter, scenario)

    said = [record.getMessage() for record in _feed_lines(caplog)]
    assert said == [f"feed: HERMES_DASHBOARD_FEED_KEY not read ({reason}); the feed is off"]
    assert PROCESS_KEY not in caplog.text


@pytest.mark.parametrize(
    ("raw", "key_env"),
    [
        ({"port": 8791}, "HERMES_DASHBOARD_FEED_KEY"),
        ({"port": 8791, "key_env": "HERMES_DASHBOARD_FEED_KEY"}, "HERMES_DASHBOARD_FEED_KEY"),
        ({"port": 8791, "key_env": OWN_KEY_ENV}, OWN_KEY_ENV),
    ],
    ids=["unset", "the-default-written", "own"],
)
def test_key_env_unset_is_the_default_variable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    raw: dict[str, Any],
    key_env: str,
) -> None:
    plugin = load_plugin()
    with caplog.at_level("WARNING", logger=LOGGER):
        settings = plugin.read_settings(FakeContext(_settings(monkeypatch, tmp_path, feed=raw)))
    assert settings is not None
    assert (settings.feed_port, settings.feed_key_env) == (8791, key_env)
    assert not [record for record in caplog.records if record.name == LOGGER]


def test_feed_with_port_and_key_serves_after_a_tick(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
) -> None:
    """``waiting`` from the moment the loop starts, then the document of the screen the tick
    built: its status, mark and headline, the snapshot's time, the configured theme."""
    port = free_port()
    settings = _settings(monkeypatch, tmp_path, feed={"port": port, "theme": "midnight"})
    with caplog.at_level("DEBUG", logger=LOGGER):
        runtime = _register(load_plugin(), FakeContext(settings), runtimes)
        adapter = FakeAdapter()

        async def scenario() -> None:
            assert runtime.feed is not None and runtime.feed.bound_port == port
            assert _get(port) == (200, _waiting("midnight"))  # before the first tick
            await until(lambda: adapter.html_edits)
            status, body = await asyncio.to_thread(_get, port)
            assert status == 200
            document = json.loads(body)
            assert document["status"] == STATE.expect_overall == "warning"
            assert document["collected_at"] == STATE.snapshot.observed_at
            assert document["theme"]["name"] == "midnight"
            assert document["period_seconds"] == 1
            top = f"<b>{document['mark']} {document['headline']} · updated "
            assert adapter.html_edits[-1][0].startswith(top)
            assert len(_feed_threads()) == 1

        _wired(runtime, adapter, scenario)

    assert KEY not in caplog.text


def test_reload_rebinds_the_port_and_serves_the_last_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runtimes: list[Any]
) -> None:
    """A forced re-discovery: the unload closes the server, and the new registration, which the
    engine never wires, takes the loop over and binds the same port again; the first answer is
    the last document the earlier registration published, before any tick of its own."""
    port = free_port()
    ctx = FakeContext(_settings(monkeypatch, tmp_path, feed={"port": port}))
    first = _register(load_plugin(), ctx, runtimes)
    adapter = FakeAdapter()

    async def scenario() -> None:
        first.wire(object(), adapter)
        await until(lambda: adapter.html_edits)
        adapter.is_connected = False  # from here on no tick composes, so none publishes
        status, last = await asyncio.to_thread(_get, port)
        assert status == 200 and json.loads(last)["status"] == "warning"

        first.retire()  # the engine's unload

        assert first.feed is None and not _feed_threads()
        second = await asyncio.to_thread(_register, load_plugin(), ctx, runtimes)
        await until(lambda: second.feed is not None)
        assert await asyncio.to_thread(_get, port) == (200, last)
        assert second.task is not None
        await until(lambda: first.task.done())
        assert len(_feed_threads()) == 1
        second.task.cancel()

    asyncio.run(scenario())


def test_a_port_another_profile_used_serves_waiting_until_this_profile_publishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runtimes: list[Any]
) -> None:
    """Codex C2: the last document kept for a port is its profile's. Profile A publishes and is
    unloaded; profile B (another home, another ``key_env`` and key) takes the same port with its
    first publish held back (the adapter disconnected, so no tick composes): B's key gets
    ``waiting``, never A's document, and A's key opens nothing. The other half, a reload of the
    same profile serving its last document at once, is the reload test above."""
    port, other = free_port(), "o" * 64
    home_a, home_b = tmp_path / "a", tmp_path / "b"
    home_a.mkdir()
    home_b.mkdir()
    first = _register(
        load_plugin(), FakeContext(_settings(monkeypatch, home_a, feed={"port": port})), runtimes
    )
    adapter = FakeAdapter()

    async def published() -> None:
        await until(lambda: adapter.html_edits)
        status, body = await asyncio.to_thread(_get, port)
        assert status == 200 and json.loads(body)["collected_at"] is not None

    _wired(first, adapter, published)
    first.retire()
    feed_b = {"port": port, "key_env": OWN_KEY_ENV}
    settings_b = _settings(monkeypatch, home_b, key=None, feed=feed_b)
    monkeypatch.setenv(OWN_KEY_ENV, other)
    second = _register(load_plugin(), FakeContext(settings_b), runtimes)
    held = FakeAdapter()
    held.is_connected = False

    async def held_back() -> None:
        assert second.feed is not None and second.feed.bound_port == port
        assert await asyncio.to_thread(_get, port, other) == (200, _waiting())
        assert (await asyncio.to_thread(_get, port))[0] == 404

    _wired(second, held, held_back)


@pytest.mark.parametrize("stage", ["collector", "package"])
def test_a_failed_compose_publishes_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runtimes: list[Any], stage: str
) -> None:
    """The two notice paths: the feed says ``unknown``, no collection time, and the notice's own
    reason, never the exception's message."""
    plugin = load_plugin()
    if stage == "package":
        monkeypatch.setattr(plugin, "import_dashboard", lambda: None)
        reason = "package telegram_dashboard not importable, screen not built"
    else:
        reason = "screen not built: RuntimeError"
    port = free_port()
    runtime = _register(
        plugin, FakeContext(_settings(monkeypatch, tmp_path, feed={"port": port})), runtimes
    )

    async def boom(now: Any) -> Any:
        raise RuntimeError("chat_id=-100999 in the message")

    if stage == "collector":
        runtime.collector = boom
    adapter = FakeAdapter()

    async def scenario() -> None:
        await until(lambda: len(adapter.texts) >= 2)
        status, body = await asyncio.to_thread(_get, port)
        assert status == 200
        document = json.loads(body)
        assert document["status"] == "unknown" and document["collected_at"] is None
        assert document["attention"] == [reason]
        assert b"-100999" not in body
        assert adapter.texts[-1].startswith("⚠️") and reason in adapter.texts[-1]

    _wired(runtime, adapter, scenario)


def test_a_feed_failure_never_touches_the_screen(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
) -> None:
    """``feed.build`` raises on every tick: the screen is built and edited as before; the feed
    says ``unavailable`` with the class (F2: never the last document as if current); the
    journal has one traceback for the class and one line per tick after it."""

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the feed broke")

    monkeypatch.setattr(feed, "build", broken)
    port = free_port()
    settings = _settings(monkeypatch, tmp_path, feed={"port": port})
    with caplog.at_level("DEBUG", logger=LOGGER):
        runtime = _register(load_plugin(), FakeContext(settings), runtimes)
        adapter = FakeAdapter()

        async def scenario() -> None:
            await until(lambda: len(adapter.html_edits) >= 3)
            status, body = await asyncio.to_thread(_get, port)
            assert status == 200
            document = json.loads(body)
            assert (document["status"], document["collected_at"]) == ("unknown", None)
            assert document["attention"] == ["feed not built: RuntimeError"]
            assert b"the feed broke" not in body

        _wired(runtime, adapter, scenario)

    assert adapter.html_edits[-1][0].startswith("<b>🟡 Warning · updated ")
    assert not [text for text in adapter.texts if text.startswith("⚠️ HERMES DASHBOARD")]
    assert runtime.record["last_status"] == "edited"
    assert runtime.record["last_render_error"] is None
    failures = [record for record in _feed_lines(caplog) if "built" in record.getMessage()]
    tracebacks = [record for record in failures if record.exc_info]
    assert len(tracebacks) == 1
    short = [record.getMessage() for record in failures if not record.exc_info]
    assert short and set(short) == {"feed: still not built (RuntimeError)"}
    assert KEY not in caplog.text


def test_a_feed_that_cannot_say_unavailable_keeps_the_last_body(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
) -> None:
    """``feed.build`` and ``feed.unavailable`` both raise: the body published last stays (here
    ``waiting``), with one WARNING line per tick naming the class, and the screen goes on."""

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the feed broke")

    monkeypatch.setattr(feed, "build", broken)
    monkeypatch.setattr(feed, "unavailable", broken)
    port = free_port()
    settings = _settings(monkeypatch, tmp_path, feed={"port": port})
    with caplog.at_level("DEBUG", logger=LOGGER):
        runtime = _register(load_plugin(), FakeContext(settings), runtimes)
        adapter = FakeAdapter()

        async def scenario() -> None:
            await until(lambda: len(adapter.html_edits) >= 3)
            assert await asyncio.to_thread(_get, port) == (200, _waiting())

        _wired(runtime, adapter, scenario)

    assert runtime.record["last_status"] == "edited"
    kept = [
        record for record in _feed_lines(caplog) if "last document stays" in record.getMessage()
    ]
    assert kept and {record.getMessage() for record in kept} == {
        "feed: unavailable not published (RuntimeError); the last document stays"
    }
    assert all(record.levelno == logging.WARNING and not record.exc_info for record in kept)


@pytest.mark.parametrize(
    ("raw", "port", "theme", "said"),
    [
        ({"port": "x"}, None, "telegram", "probe: feed port must be"),
        ({"theme": "midnight"}, None, "telegram", "probe: feed port must be"),
        ([8791], None, "telegram", "probe: feed must be a mapping"),
        ({"port": 8791, "theme": 1}, 8791, "telegram", "feed: theme is not one of"),
        ({"port": 8791, "key_env": ""}, None, "telegram", KEY_ENV_NOT_A_NAME),
        ({"port": 8791, "key_env": None}, None, "telegram", KEY_ENV_NOT_A_NAME),
        ({"port": 8791, "key_env": 5}, None, "telegram", KEY_ENV_NOT_A_NAME),
        ({"port": 8791, "key_env": "MY KEY"}, None, "telegram", KEY_ENV_NOT_A_NAME),
        (
            {"port": 8791, "key_env": "TELEGRAM_BOT_TOKEN"},
            None,
            "telegram",
            "probe: feed key_env names a bot token variable; the feed is off",
        ),
        (
            {"port": 8791, "key_env": "HERMES_TELEGRAM_FEED_KEY"},
            None,
            "telegram",
            "probe: feed key_env names a variable Hermes shares between profiles; the feed is off",
        ),
    ],
    ids=[
        "port-text",
        "port-missing",
        "not-a-mapping",
        "theme-not-a-name",
        "key-env-empty",
        "key-env-null",
        "key-env-number",
        "key-env-not-a-name",
        "key-env-bot-token",
        "key-env-shared",
    ],
)
def test_bad_feed_settings_fall_back(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    raw: object,
    port: int | None,
    theme: str,
    said: str,
) -> None:
    """One WARNING naming the setting, never a traceback; a bad port turns the feed off, a bad
    theme is the default."""
    plugin = load_plugin()

    with caplog.at_level("WARNING", logger=LOGGER):
        settings = plugin.read_settings(FakeContext(_settings(monkeypatch, tmp_path, feed=raw)))

    assert settings is not None
    assert (settings.feed_port, settings.feed_theme) == (port, theme)
    warnings = [record for record in caplog.records if record.name == LOGGER]
    assert len(warnings) == 1 and warnings[0].getMessage().startswith(said)
    assert warnings[0].exc_info is None


@pytest.mark.parametrize("key", [KEY, None], ids=["key", "no-key"])
def test_register_alone_starts_no_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
    key: str | None,
) -> None:
    """``register()`` runs in every Hermes process that loads plugins (a CLI chat, ``hermes
    plugins``): with no wire and no takeover it binds no port and says nothing of the feed."""
    port = free_port()
    settings = _settings(monkeypatch, tmp_path, key=key, feed={"port": port})

    with caplog.at_level("DEBUG", logger=LOGGER):
        runtime = _register(load_plugin(), FakeContext(settings), runtimes)

    assert runtime.settings.feed_port == port
    assert runtime.feed is None and not _feed_threads()
    assert not _feed_lines(caplog)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))  # the port is free


def test_a_reconnect_keeps_one_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
) -> None:
    """``connect()`` runs the factory again with a new adapter while the loop runs: the same
    server serves on, one thread, no second start tried, and the ticks through the new adapter
    publish to it."""
    port = free_port()
    settings = _settings(monkeypatch, tmp_path, feed={"port": port})
    with caplog.at_level("DEBUG", logger=LOGGER):
        runtime = _register(load_plugin(), FakeContext(settings), runtimes)
        first, second = FakeAdapter(), FakeAdapter()

        async def scenario() -> None:
            server = runtime.feed
            assert server is not None
            await until(lambda: first.html_edits)
            first.is_connected = False

            runtime.wire(object(), second)  # the reconnect

            await until(lambda: len(second.html_edits) >= 2)
            assert runtime.feed is server and len(_feed_threads()) == 1
            status, body = await asyncio.to_thread(_get, port)
            assert status == 200 and json.loads(body)["status"] == "warning"

        _wired(runtime, first, scenario)

    said = [record.getMessage() for record in _feed_lines(caplog)]
    assert said == [f"feed: serving on loopback port {port}"]


def test_an_unload_while_the_server_starts_leaves_no_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runtimes: list[Any]
) -> None:
    """The engine unloads the registration (on its own thread) after the loop's start checked
    it and before the started server was recorded: the server closes again and the port is free
    for the next registration."""
    port = free_port()
    runtime = _register(
        load_plugin(),
        FakeContext(_settings(monkeypatch, tmp_path, feed={"port": port})),
        runtimes,
    )
    real_start = feed_server.FeedServer.start

    def start_then_unload(server: feed_server.FeedServer) -> bool:
        started = real_start(server)
        runtime.retire()
        return started

    monkeypatch.setattr(feed_server.FeedServer, "start", start_then_unload)

    async def scenario() -> None:
        runtime.wire(object(), FakeAdapter())
        assert runtime.feed is None and not _feed_threads()
        await until(lambda: runtime.task.done())

    asyncio.run(scenario())
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))  # the port is free


def test_a_busy_port_warns_once_and_the_screen_goes_on(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    runtimes: list[Any],
) -> None:
    port = free_port()
    settings = _settings(monkeypatch, tmp_path, feed={"port": port})
    with socket.socket() as taken, caplog.at_level("DEBUG", logger=LOGGER):
        taken.bind(("127.0.0.1", port))
        taken.listen()
        runtime = _register(load_plugin(), FakeContext(settings), runtimes)
        adapter = FakeAdapter()

        async def scenario() -> None:
            await until(lambda: len(adapter.html_edits) >= 2)

        _wired(runtime, adapter, scenario)

    said = [record.getMessage() for record in _feed_lines(caplog)]
    assert len(said) == 1 and said[0].startswith(f"feed: port {port} not bound: ")
    assert runtime.feed is None and not _feed_threads()
    assert runtime.record["last_status"] == "edited"


# ----------------------------------------------------------------- the key out of the agent's terminal

README = PLUGIN_DIR / "README.md"
# Where the engine's local terminal keeps its walk of the ``*key_env`` fields of ``config.yaml``
# (``_config_declared_key_envs``): the module moved between releases, so each place is tried and
# the walk is found by its name, a capability, never by a version.
KEY_ENV_WALK_MODULES = (
    "tools.environments.local_env_policy",
    "terminal_backends.local_env_policy",
)
NO_KEY_ENV_WALK = (
    "this engine has no _config_declared_key_envs: its terminal passes a key_env variable on"
)


def _readme_feed_block() -> str:
    """The ``feed`` block of "Turning the feed on", as the README gives it."""
    section = README.read_text(encoding="utf-8").split("### Turning the feed on", 1)[1]
    return textwrap.dedent(section.split("```yaml\n", 1)[1].split("```", 1)[0])


def _engine_key_env_walk() -> Callable[[Any], set[str]] | None:
    for name in KEY_ENV_WALK_MODULES:
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        walk = getattr(module, "_config_declared_key_envs", None)
        if callable(walk):
            found: Callable[[Any], set[str]] = walk
            return found
    return None


def test_the_engine_keeps_the_readme_s_feed_key_out_of_the_agent_s_terminal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Ruling R12 against the real engine: the README's ``feed`` block in ``config.yaml``, read
    by the engine's own raw reader (the one its terminal's scrub reads), names the key's variable
    to the walk the local terminal strips its children's environment by, and the plugin reads
    the same block as a feed whose key comes from that variable. Skipped by capability where the
    engine has no such walk (before 0.23.2): there the key is visible to the agent's terminal,
    as the README's "Secrets" says."""
    config = pytest.importorskip("hermes_cli.config", reason="Hermes engine not importable here")
    walk = _engine_key_env_walk()
    if walk is None:
        pytest.skip(NO_KEY_ENV_WALK)
    block = textwrap.indent(_readme_feed_block(), " " * 8)
    (tmp_path / "config.yaml").write_text(
        f"plugins:\n  entries:\n    telegram_dashboard_probe:\n      settings:\n"
        f"        chat_id: '{CHAT}'\n{block}",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    raw = config.read_raw_config_readonly()

    assert feed_server.KEY_ENV in walk(raw)
    settings = raw["plugins"]["entries"]["telegram_dashboard_probe"]["settings"]
    parsed = load_plugin().read_settings(FakeContext(dict(settings)))
    assert parsed is not None and parsed.feed_port == settings["feed"]["port"]
    assert parsed.feed_key_env == feed_server.KEY_ENV
