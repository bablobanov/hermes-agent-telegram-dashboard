"""The plugin serves the feed (1.1.3): a port and a key set, the server starts with the loop.

``feed: {port, theme}`` in the plugin's config entry and ``HERMES_DASHBOARD_FEED_KEY`` in the
environment turn the feed on. The server starts where a registration starts its tick loop (the
first wire, a takeover after a reload), never in ``register()``, which every Hermes process that
loads plugins runs while only the gateway runs the loop; a reconnect keeps it, ``retire()``
closes it. Every tick publishes the screen's document, or ``unavailable`` with the notice's own
reason; a failure in the feed's code never touches the screen. On fakes and loopback sockets.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import socket
import sys
import threading
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from probe_fakes import CHAT, FakeAdapter, FakeContext, load_plugin, until

from telegram_dashboard import feed, feed_server
from telegram_dashboard.states import all_states

KEY = "k" * 64
LOGGER = "hermes.plugins.telegram_dashboard_probe"
LIVE_MODULE = "_telegram_dashboard_probe_live"
KEY_MISSING = "feed: set HERMES_DASHBOARD_FEED_KEY (32+ characters) to serve the feed"
SHORT_KEY = "short-feed-key-xyz"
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


def _settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, key: str | None = KEY, **overrides: Any
) -> dict[str, Any]:
    """A temp home, no limits, the key in the environment unless ``key`` is ``None``."""
    for name in [name for name in os.environ if name.startswith("HERMES_DASHBOARD_")]:
        monkeypatch.delenv(name)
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


def _get(port: int) -> tuple[int, bytes]:
    """The feed asked with the key: the status and the body."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", feed_server.FEED_PATH, headers={"Authorization": f"Bearer {KEY}"})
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
    """``feed.build`` raises on every tick: the screen is built and edited as before, the feed
    keeps ``waiting``, the journal has one traceback for the class and one line per tick
    after it."""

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
            assert await asyncio.to_thread(_get, port) == (200, _waiting())

        _wired(runtime, adapter, scenario)

    assert adapter.html_edits[-1][0].startswith("<b>🟡 Warning · updated ")
    assert not [text for text in adapter.texts if text.startswith("⚠️ HERMES DASHBOARD")]
    assert runtime.record["last_status"] == "edited"
    assert runtime.record["last_render_error"] is None
    failures = [record for record in _feed_lines(caplog) if "published" in record.getMessage()]
    tracebacks = [record for record in failures if record.exc_info]
    assert len(tracebacks) == 1
    short = [record.getMessage() for record in failures if not record.exc_info]
    assert short and set(short) == {"feed: still not published (RuntimeError)"}
    assert KEY not in caplog.text


@pytest.mark.parametrize(
    ("raw", "port", "theme", "said"),
    [
        ({"port": "x"}, None, "telegram", "probe: feed port must be"),
        ({"theme": "midnight"}, None, "telegram", "probe: feed port must be"),
        ([8791], None, "telegram", "probe: feed must be a mapping"),
        ({"port": 8791, "theme": 1}, 8791, "telegram", "feed: theme is not one of"),
    ],
    ids=["port-text", "port-missing", "not-a-mapping", "theme-not-a-name"],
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
