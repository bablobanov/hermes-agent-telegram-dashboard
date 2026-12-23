"""The loopback server of the feed (1.1.3): the last feed bytes, to a request with the key.

Pinned, on real sockets: the key in ``Authorization: Bearer`` or the query opens the feed, one
value only; anything else (path, method, missing, wrong, repeated or disagreeing key, a request
line over 2048 bytes, a malformed line, HTTP/0.9) is an empty 404 with its status line; the published body with its headers, ``waiting``
before any publish, the last body after a reload of the same owner and never a body another
owner (profile) left on the port; nothing of a request in any log or on stderr,
a failing request included; an idle connection holds nobody; a short key and a bad port are
refused; a busy port is one warning naming the errno; ``close`` stops the thread, twice is safe.
"""

from __future__ import annotations

import http.client
import importlib.util
import logging
import socket
import sys
import threading
import time
import types
from collections.abc import Iterator
from typing import Any

import pytest

from telegram_dashboard import feed_server

KEY = "k" * 64
# The profile a server serves (the plugin gives its registry key, the state file's path).
OWNER = "profile-a"
LOGGER = "hermes.plugins.telegram_dashboard_probe"

# What a test opened: closed after it, so no socket is left to the garbage collector.
_OPEN: list[Any] = []


@pytest.fixture(autouse=True)
def no_holder() -> Iterator[None]:
    """The holder of the bodies is process-wide: no body leaks from one test into another."""
    sys.modules.pop(feed_server.HOLDER_MODULE, None)
    yield
    sys.modules.pop(feed_server.HOLDER_MODULE, None)


@pytest.fixture(autouse=True)
def closes_connections() -> Iterator[None]:
    yield
    while _OPEN:
        _OPEN.pop().close()


@pytest.fixture
def servers() -> Iterator[list[feed_server.FeedServer]]:
    """Every server a test makes goes here and is closed after it."""
    made: list[feed_server.FeedServer] = []
    yield made
    for server in made:
        server.close()


@pytest.fixture
def server(servers: list[feed_server.FeedServer]) -> feed_server.FeedServer:
    started = feed_server.FeedServer(0, KEY, waiting=b"{}", owner=OWNER)
    servers.append(started)
    assert started.start() is True
    return started


def request(
    server: feed_server.FeedServer, method: str, path: str, headers: dict[str, str] | None = None
) -> http.client.HTTPResponse:
    assert server.bound_port is not None
    connection = http.client.HTTPConnection("127.0.0.1", server.bound_port, timeout=5)
    _OPEN.append(connection)
    connection.request(method, path, headers=headers or {})
    response = connection.getresponse()
    _OPEN.append(response)
    return response


def get(
    server: feed_server.FeedServer, path: str, headers: dict[str, str] | None = None
) -> http.client.HTTPResponse:
    return request(server, "GET", path, headers)


def raw(server: feed_server.FeedServer, data: bytes) -> bytes:
    """Everything the server sends back to ``data`` until it closes the connection."""
    assert server.bound_port is not None
    with socket.create_connection(("127.0.0.1", server.bound_port), timeout=5) as connection:
        connection.sendall(data)
        chunks = []
        while chunk := connection.recv(65536):
            chunks.append(chunk)
    return b"".join(chunks)


def empty_404(reply: bytes) -> bool:
    return reply.startswith(b"HTTP/1.0 404 ") and reply.endswith(b"\r\n\r\n")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


def reloaded() -> types.ModuleType:
    """The module executed anew from its file, as a plugin reload does: fresh classes and module
    state, inside the package as the engine loads it (its relative import resolves). The
    imported module is left as it is for the tests after this one."""
    name = f"{feed_server.__package__}.feed_server_reloaded"
    spec = importlib.util.spec_from_file_location(name, feed_server.__file__)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def line_of(length: int) -> str:
    """A keyed path whose request line, ``GET <path> HTTP/1.1``, is ``length`` bytes."""
    base = f"/v1/feed?key={KEY}&pad="
    return base + "x" * (length - len("GET  HTTP/1.1") - len(base))


# ----------------------------------------------------------------------------- the brief


def test_the_key_in_the_header_or_the_query_opens_it(server: feed_server.FeedServer):
    assert get(server, "/v1/feed", headers={"Authorization": f"Bearer {KEY}"}).status == 200
    assert get(server, f"/v1/feed?key={KEY}").status == 200


def test_anything_else_is_404_without_a_body(server: feed_server.FeedServer):
    for path, headers in (
        ("/v1/feed", {}),
        (f"/v1/feed?key={KEY[:-1]}x", {}),
        (f"/?key={KEY}", {}),
        (f"/v1/feed/?key={KEY}", {}),
    ):
        response = get(server, path, headers=headers)
        assert response.status == 404 and response.read() == b""
    assert request(server, "POST", f"/v1/feed?key={KEY}").status == 404


def test_published_body_and_headers(server: feed_server.FeedServer):
    server.publish(b'{"contract":1}')
    response = get(server, f"/v1/feed?key={KEY}")
    assert response.read() == b'{"contract":1}'
    assert response.getheader("Cache-Control") == "no-store"
    assert response.getheader("Content-Type") == "application/json; charset=utf-8"
    assert response.getheader("Content-Length") == str(len(b'{"contract":1}'))
    assert response.getheader("Server") == "hermes-dashboard-feed"


def test_no_request_is_logged_with_its_key(
    server: feed_server.FeedServer,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
):
    get(server, f"/v1/feed?key={KEY}")
    get(server, "/nope?key=secret-in-path")
    out, err = capfd.readouterr()
    assert KEY not in out + err + caplog.text and "secret-in-path" not in out + err + caplog.text


def test_an_idle_connection_does_not_hold_others(server: feed_server.FeedServer):
    assert server.bound_port is not None
    with socket.create_connection(("127.0.0.1", server.bound_port)):
        started = time.monotonic()
        assert get(server, f"/v1/feed?key={KEY}").status == 200
        assert time.monotonic() - started < 1.0


def test_a_short_key_and_a_bad_port_are_refused(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setenv("HERMES_DASHBOARD_FEED_KEY", "short")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert feed_server.read_key() is None
    assert "short" not in caplog.text
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert "32" in caplog.text and feed_server.KEY_ENV in caplog.text
    assert feed_server.valid_port(True) is None and feed_server.valid_port(80) is None
    assert feed_server.valid_port(8791) == 8791


def test_a_busy_port_is_a_warning_not_an_error(
    server: feed_server.FeedServer,
    servers: list[feed_server.FeedServer],
    caplog: pytest.LogCaptureFixture,
):
    assert server.bound_port is not None
    second = feed_server.FeedServer(server.bound_port, KEY, waiting=b"{}", owner=OWNER)
    servers.append(second)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert second.start() is False and "not bound" in caplog.text
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert f"port {server.bound_port} not bound: " in caplog.text
    assert "EADDRINUSE" in caplog.text  # WSAEADDRINUSE on Windows
    assert KEY not in caplog.text and second.bound_port is None


# ----------------------------------------------------------------------------- the key


def test_a_long_enough_key_is_read_stripped(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """On a gateway that multiplexes no profiles the lookup reads the process environment, with
    the engine and without it."""
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        for value, key in ((f"  {KEY}\n", KEY), ("k" * 32, "k" * 32), ("  \n", None)):
            monkeypatch.setenv(feed_server.KEY_ENV, value)
            assert feed_server.read_key() == key
        monkeypatch.delenv(feed_server.KEY_ENV)
        assert feed_server.read_key() is None  # absent: the caller says how to set it
    assert caplog.records == []
    monkeypatch.setenv(feed_server.KEY_ENV, " " + "k" * 31 + " ")
    assert feed_server.read_key() is None


def test_the_key_is_read_from_the_variable_key_env_names(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """Ruling R12: the setting's ``key_env`` names the variable; the default one is not read
    then, and a short key's warning names the variable it came from."""
    monkeypatch.setenv(feed_server.KEY_ENV, "d" * 64)
    monkeypatch.delenv("PHONE_FEED_KEY", raising=False)
    assert feed_server.read_key("PHONE_FEED_KEY") is None
    monkeypatch.setenv("PHONE_FEED_KEY", f" {KEY} ")
    assert feed_server.read_key("PHONE_FEED_KEY") == KEY
    monkeypatch.setenv("PHONE_FEED_KEY", "short")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert feed_server.read_key("PHONE_FEED_KEY") is None
    assert "PHONE_FEED_KEY must be 32 characters or more" in caplog.text
    assert "short" not in caplog.text and feed_server.KEY_ENV not in caplog.text


def test_key_env_is_a_variable_name_and_never_a_bot_token_s():
    """The rule of a ``limits_sources`` entry's ``key_env``, in its words: a variable name of up
    to 64 characters, and never a bot token's variable."""
    for name in (feed_server.KEY_ENV, "PHONE_FEED_KEY", "_k1", "K" * 64):
        assert feed_server.key_env_problem(name) is None, name
    for value in ("", " ", "MY KEY", "1KEY", "K" * 65, 5, None, True, ["K"]):
        assert feed_server.key_env_problem(value) == "key_env is not a variable name", value
    for name in ("TELEGRAM_BOT_TOKEN", "HERMES_DASHBOARD_BOT_TOKEN", "my_bot_token"):
        assert feed_server.key_env_problem(name) == "key_env names a bot token variable", name


def test_key_env_is_never_a_variable_hermes_shares_between_profiles():
    """``get_secret`` answers these names from the process environment in any profile's scope, so
    one key would open every profile's feed again (hermes-agent#174106)."""
    for name in ("HERMES_TELEGRAM_FEED_KEY", "HERMES_KANBAN_FEED_KEY", "TERMINAL_FEED_KEY"):
        problem = feed_server.key_env_problem(name)
        assert problem == "key_env names a variable Hermes shares between profiles", name


def test_a_port_is_an_int_from_1024_to_65535():
    assert feed_server.valid_port(1024) == 1024 and feed_server.valid_port(65535) == 65535
    for value in (1023, 65536, 0, -1, "8791", 8791.0, None, False):
        assert feed_server.valid_port(value) is None


def test_one_key_value_only(server: feed_server.FeedServer):
    bearer = {"Authorization": f"Bearer {KEY}"}
    for path, headers in (
        (f"/v1/feed?key={KEY}&key={KEY}", {}),
        (f"/v1/feed?key=&key={KEY}", {}),
        (f"/v1/feed?key={KEY}&key", {}),
        ("/v1/feed?key=wrong", bearer),
        (f"/v1/feed?key={KEY}", {"Authorization": "Bearer wrong"}),
        (f"/v1/feed?key={KEY}", {"Authorization": f"Basic {KEY}"}),
    ):
        response = get(server, path, headers=headers)
        assert response.status == 404 and response.read() == b"", path
    twice = f"Authorization: Bearer {KEY}\r\n".encode()
    assert empty_404(raw(server, b"GET /v1/feed HTTP/1.1\r\n" + twice * 2 + b"\r\n"))
    assert get(server, f"/v1/feed?key={KEY}", headers=bearer).status == 200
    assert get(server, "/v1/feed", headers={"Authorization": f"bearer {KEY}"}).status == 200


def test_a_non_ascii_or_empty_key_is_a_mismatch(server: feed_server.FeedServer):
    for path, headers in (
        ("/v1/feed?key=", {}),
        ("/v1/feed?key", {}),
        ("/v1/feed", {"Authorization": "Bearer"}),
        ("/v1/feed", {"Authorization": "Bearer "}),
        ("/v1/feed?key=" + "%D0%BA" * 40, {}),
        ("/v1/feed?key=" + "%FF" * 40, {}),
    ):
        response = get(server, path, headers=headers)
        assert response.status == 404 and response.read() == b"", path
    word = "ключ".encode() * 10
    assert empty_404(raw(server, b"GET /v1/feed?key=" + word + b" HTTP/1.1\r\n\r\n"))
    assert empty_404(
        raw(server, b"GET /v1/feed HTTP/1.1\r\nAuthorization: Bearer " + word + b"\r\n\r\n")
    )
    assert get(server, f"/v1/feed?key={KEY}").status == 200


# ----------------------------------------------------------------------------- the request


def test_a_request_line_over_2048_bytes_is_404(server: feed_server.FeedServer):
    assert get(server, line_of(2048)).status == 200
    response = get(server, line_of(2049))
    assert response.status == 404 and response.read() == b""


def test_only_get_answers(server: feed_server.FeedServer):
    for method in ("HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
        response = request(server, method, f"/v1/feed?key={KEY}")
        assert response.status == 404, method
        assert response.getheader("Content-Length") == "0" and response.read() == b""


def test_exactly_the_path(server: feed_server.FeedServer):
    for path in (f"//v1/feed?key={KEY}", f"/v1/feed;x?key={KEY}", f"/v1/%66eed?key={KEY}"):
        response = get(server, path)
        assert response.status == 404 and response.read() == b"", path
    assert empty_404(raw(server, f"GET http://x/v1/feed?key={KEY} HTTP/1.1\r\n\r\n".encode()))


def test_a_malformed_or_http_0_9_request_is_404(server: feed_server.FeedServer):
    assert empty_404(raw(server, f"GET /v1/feed?key={KEY}\r\n\r\n".encode()))
    assert empty_404(raw(server, f"GET /v1/feed?key={KEY} HTTP/2.0\r\n\r\n".encode()))
    assert empty_404(raw(server, f"GET /v1/feed?key={KEY} HTTP/1.1 x\r\n\r\n".encode()))
    assert empty_404(raw(server, f"GET /v1/feed?key={KEY} HTTX/1.1\r\n\r\n".encode()))


def test_before_any_publish_it_serves_waiting(server: feed_server.FeedServer):
    assert get(server, f"/v1/feed?key={KEY}").read() == b"{}"


def test_a_server_started_after_a_reload_serves_the_last_body(
    servers: list[feed_server.FeedServer],
):
    port = free_port()
    first = feed_server.FeedServer(port, KEY, waiting=b"{}", owner=OWNER)
    servers.append(first)
    assert first.start() is True
    assert get(first, f"/v1/feed?key={KEY}").read() == b"{}"
    first.publish(b'{"n":1}')
    first.close()
    second = reloaded().FeedServer(port, KEY, waiting=b'{"waiting":true}', owner=OWNER)
    servers.append(second)
    assert second.start() is True
    assert get(second, f"/v1/feed?key={KEY}").read() == b'{"n":1}'


def test_a_body_another_profile_left_on_the_port_is_never_served(
    servers: list[feed_server.FeedServer],
):
    """Codex C2: the body kept for a port goes with the profile that published it. Profile A
    publishes and closes; profile B, another key, starts on the same port and has not published
    yet: B's key gets B's ``waiting``, never A's document, and B's own body from its first
    publish on."""
    port, other = free_port(), "o" * 64
    first = feed_server.FeedServer(port, KEY, waiting=b"{}", owner=OWNER)
    servers.append(first)
    assert first.start() is True
    first.publish(b'{"profile":"a"}')
    first.close()
    second = reloaded().FeedServer(port, other, waiting=b'{"waiting":true}', owner="profile-b")
    servers.append(second)
    assert second.start() is True
    bearer = {"Authorization": f"Bearer {other}"}
    assert get(second, "/v1/feed", headers=bearer).read() == b'{"waiting":true}'
    second.publish(b'{"profile":"b"}')
    assert get(second, "/v1/feed", headers=bearer).read() == b'{"profile":"b"}'


# ----------------------------------------------------------------------------- the gateway


def test_refusals_log_nothing(
    server: feed_server.FeedServer,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
):
    caplog.set_level(logging.DEBUG)
    request(server, "POST", f"/v1/feed?key={KEY}")
    get(server, line_of(2049))
    raw(server, f"BAD {KEY}\r\n\r\n".encode())
    raw(server, f"GET /v1/feed?key={KEY} HTTP/9.9\r\n\r\n".encode())
    out, err = capfd.readouterr()
    assert out + err == "" and caplog.text == ""


def test_a_failing_request_prints_no_traceback(
    server: feed_server.FeedServer,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
):
    caplog.set_level(logging.DEBUG)

    def broken(_self: object) -> bytes:
        raise RuntimeError(f"boom {KEY}")

    with monkeypatch.context() as patch:
        patch.setattr(feed_server._Server, "body", broken)
        with pytest.raises((http.client.HTTPException, OSError)):
            get(server, f"/v1/feed?key={KEY}")
    assert get(server, f"/v1/feed?key={KEY}").status == 200
    out, err = capfd.readouterr()
    assert out + err == ""
    assert KEY not in caplog.text and "boom" not in caplog.text
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.DEBUG, "feed: a request failed: RuntimeError")
    ]


def test_start_resolves_no_name(
    servers: list[feed_server.FeedServer], monkeypatch: pytest.MonkeyPatch
):
    def refuse(*_args: object) -> str:
        raise AssertionError("a name lookup")

    monkeypatch.setattr(socket, "getfqdn", refuse)
    started = feed_server.FeedServer(0, KEY, waiting=b"{}", owner=OWNER)
    servers.append(started)
    assert started.start() is True


def test_close_stops_its_thread_and_can_be_called_twice(servers: list[feed_server.FeedServer]):
    before = set(threading.enumerate())
    started = feed_server.FeedServer(0, KEY, waiting=b"{}", owner=OWNER)
    servers.append(started)
    assert started.start() is True and started.bound_port is not None
    threads = [t for t in threading.enumerate() if t not in before]
    assert [(t.name, t.daemon) for t in threads] == [("telegram-dashboard-feed", True)]
    started.close()
    started.close()
    assert not threads[0].is_alive() and started.bound_port is None
    feed_server.FeedServer(0, KEY, waiting=b"{}", owner=OWNER).close()  # never started
