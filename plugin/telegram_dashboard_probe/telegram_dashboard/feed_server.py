"""The loopback server of the feed (1.1.3): the last feed bytes, to a request with the key.

The phone widgets read the feed through a reverse proxy or a tunnel in front of this port, so
this is where the agent's data first meets the internet. The rules:

- loopback only: ``127.0.0.1``, never a wildcard address, and no name lookup at bind
- the key or 404: a ``GET`` on exactly ``FEED_PATH`` with exactly one key value, in
  ``Authorization: Bearer <key>`` or the query ``key=<key>``, compared with
  ``hmac.compare_digest``. Everything else is the same empty ``404``: another path or method,
  no key, a wrong one, two of them, a request line over ``MAX_REQUEST_LINE_BYTES``, a request
  the standard library refuses on its own (a malformed line, an unknown version, a header too
  long), a line without a version (HTTP/0.9)
- nothing logged: a request's line can carry the key, so no request is logged, a refused or a
  failing one included; a failure inside the handler leaves only its class name at DEBUG
- nobody held: a thread per connection with a socket timeout, so an idle or slow client holds
  only its own thread; one request per connection (HTTP/1.0)

Bytes in, bytes out: the server never builds a document, it serves what ``publish`` was last
given, or ``waiting`` before that. The bodies live in a plain module in ``sys.modules``
(``HOLDER_MODULE``), which outlives a plugin reload, so a server started after one serves the
last body at once. Each port's body is kept with its owner, the profile that published it (the
plugin's registry key of the profile, which a reload of that profile keeps): a server serves a
kept body only for its own owner, so a port another profile used and freed says ``waiting``
until this profile's first publish, never that profile's document to this one's key. The body
is published from the gateway's event loop and read from the handler threads: swapping an
immutable ``(owner, bytes)`` pair in a dict needs no lock.

Standard library only; of the package, only the rule of a ``key_env`` and the engine's lookup of
a key (``external``) are imported here, and ``feed.py`` is not.
"""

from __future__ import annotations

import errno
import hmac
import logging
import os
import socketserver
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl

from .external import KeyUnavailable as KeyUnavailable
from .external import read_secret, variable_problem

logger = logging.getLogger("hermes.plugins.telegram_dashboard_probe")

FEED_PATH = "/v1/feed"
KEY_ENV = "HERMES_DASHBOARD_FEED_KEY"
HOST = "127.0.0.1"
MIN_KEY_LENGTH = 32
# Hermes keeps variables of these names for the whole process: ``get_secret`` answers them from the
# process environment in any profile's scope, so a key under one would open every profile's feed.
SHARED_PREFIXES = ("HERMES_KANBAN_", "HERMES_TELEGRAM_", "TERMINAL_")
SHARED_REFUSAL = "key_env names a variable Hermes shares between profiles"
SOCKET_TIMEOUT_SECONDS = 5.0
HOLDER_MODULE = "_telegram_dashboard_probe_feed"
THREAD_NAME = "telegram-dashboard-feed"
# The request line without its line end: method, target and version.
MAX_REQUEST_LINE_BYTES = 2048
JOIN_SECONDS = 2.0
# How often the serving loop looks for a shutdown: ``close`` waits at most this long for it.
_POLL_SECONDS = 0.1
_JSON = "application/json; charset=utf-8"


def valid_port(value: object) -> int | None:
    """``value`` when it is an int from 1024 to 65535, else ``None`` (a ``bool`` too)."""
    return value if type(value) is int and 1024 <= value <= 65535 else None


def key_env_problem(name: object) -> str | None:
    """Why ``name`` cannot be the setting's ``key_env``, by the rule and in the words of a
    ``limits_sources`` entry's (``external.variable_problem``): not a variable name, or a bot
    token's variable; and, for the feed alone, a variable Hermes shares between profiles
    (``SHARED_PREFIXES``, 1.1.4). ``None`` when it can name the key's variable."""
    problem = variable_problem(name)
    if problem is None and str(name).startswith(SHARED_PREFIXES):
        return SHARED_REFUSAL
    return problem


def read_key(name: str = KEY_ENV) -> str | None:
    """The key from the variable ``name`` (the setting's ``key_env``, ``KEY_ENV`` unless set),
    stripped; ``None`` when absent or shorter than ``MIN_KEY_LENGTH``, a short one with one
    WARNING that names the variable and the rule, never the value.

    Looked up with the engine's ``get_secret``, as a ``limits_sources`` key is
    (``external.read_secret``): the value of the profile in whose scope this is called, never
    another profile's (1.1.4). ``KeyUnavailable``, with the public reason, when the lookup fails
    inside Hermes; the process environment is not read in its place.

    The setting names the variable, not only the plugin, because the engine reads the raw config:
    from Hermes 0.23.2 the local terminal keeps every variable a ``*key_env`` field of
    ``config.yaml`` points at out of the commands the agent runs, so the key never reaches the
    agent's terminal (``printenv``) when the setting is written out."""
    key = read_secret(name).strip()
    if not key:
        return None
    if len(key) < MIN_KEY_LENGTH:
        logger.warning(
            "feed: %s must be %d characters or more; the feed is off", name, MIN_KEY_LENGTH
        )
        return None
    return key


def _bodies() -> dict[int, tuple[str, bytes]]:
    """The holder's bodies by port, each with its owner, the holder made on first use. Only
    ``publish`` calls this (the gateway's event loop): a handler thread reads the holder and
    never makes one."""
    bodies = getattr(sys.modules.get(HOLDER_MODULE), "bodies", None)
    if isinstance(bodies, dict):
        return bodies
    fresh: dict[int, tuple[str, bytes]] = {}
    holder = types.ModuleType(HOLDER_MODULE, "telegram_dashboard_probe: the feed's last bodies")
    vars(holder)["bodies"] = fresh
    sys.modules[HOLDER_MODULE] = holder
    return fresh


def _kept(port: int, owner: str) -> bytes | None:
    """The body kept for ``port`` when ``owner`` published it; ``None`` for none, another
    owner's, or anything else in the holder."""
    bodies = getattr(sys.modules.get(HOLDER_MODULE), "bodies", None)
    kept = bodies.get(port) if isinstance(bodies, dict) else None
    if not isinstance(kept, tuple) or len(kept) != 2 or kept[0] != owner:
        return None
    body = kept[1]
    return body if isinstance(body, bytes) else None


def _bearer(value: str) -> str:
    """The token of ``Bearer <token>``; empty, which no key matches, for any other scheme."""
    scheme, _, token = value.strip().partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _presented(authorizations: list[str], query: str) -> list[str]:
    """Every key value of a request: the token of each ``Authorization`` header and each ``key``
    of the query, a blank one included. Empty when either place gives more than one."""
    tokens = [_bearer(value) for value in authorizations]
    keys = [value for name, value in parse_qsl(query, keep_blank_values=True) if name == "key"]
    return tokens + keys if len(tokens) <= 1 and len(keys) <= 1 else []


def _errno_name(exc: OSError) -> str:
    """The errno's symbolic name (``EADDRINUSE``), else the class; never the message."""
    code = exc.errno
    name = errno.errorcode.get(code) if isinstance(code, int) else None
    return name or type(exc).__name__


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets another socket bind a port in use (a hijack); on Linux it
    # lets a reload rebind the port while closed connections linger in TIME_WAIT.
    allow_reuse_address = os.name != "nt"

    def __init__(self, port: int, key: bytes, waiting: bytes, owner: str) -> None:
        self.port, self.key, self.waiting, self.owner = port, key, waiting, owner
        super().__init__((HOST, port), _Handler)

    def server_bind(self) -> None:
        """``HTTPServer.server_bind`` resolves the host's name only to store it: no lookup here."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = HOST, int(self.server_address[1])

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Instead of a traceback on stderr, which can quote the request: the class at DEBUG."""
        logger.debug("feed: a request failed: %s", type(sys.exception()).__name__)

    def opens(self, authorizations: list[str], query: str) -> bool:
        """Exactly one key value given, in one place or in both, and every one is the key."""
        given = _presented(authorizations, query)
        same = [hmac.compare_digest(value.encode("utf-8"), self.key) for value in given]
        return bool(same) and all(same)

    def body(self) -> bytes:
        """The last body this server's owner published for this port, else ``waiting``: a
        body another profile left on the port is never served."""
        body = _kept(self.port, self.owner)
        return self.waiting if body is None else body


class _Handler(BaseHTTPRequestHandler):
    timeout = SOCKET_TIMEOUT_SECONDS
    server_version = "hermes-dashboard-feed"
    sys_version = ""
    # The version of a request refused before its own was read: its 404 still has a status line
    # (under the standard "HTTP/0.9" it would go out as nothing at all).
    default_request_version = "HTTP/1.0"

    def version_string(self) -> str:
        return self.server_version

    def log_message(self, format: str, *args: Any) -> None:
        """Nothing: a request's line can carry the key."""

    def log_error(self, format: str, *args: Any) -> None:
        """Nothing, as ``log_message``."""

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Every refusal of the standard library's own is the same empty 404."""
        self._send(404, b"")

    def parse_request(self) -> bool:
        """The standard parse, then the line's length and its three parts: a line without a
        version (HTTP/0.9) is refused, whatever it asks."""
        if not super().parse_request():
            return False  # its refusal went out through send_error
        line = self.requestline  # decoded as Latin-1: one character per byte, no line end
        if len(line) > MAX_REQUEST_LINE_BYTES or len(line.split()) != 3:
            self._send(404, b"")
            return False
        return True

    def do_GET(self) -> None:
        server = self.server
        if isinstance(server, _Server) and self._keyed(server):
            self._send(200, server.body())
        else:
            self._send(404, b"")

    def _keyed(self, server: _Server) -> bool:
        """Exactly ``FEED_PATH``, and the key given once."""
        # The target as sent: ``self.path`` has a leading "//" folded into "/".
        path, _, query = self.requestline.split()[1].partition("?")
        authorizations = [str(value) for value in self.headers.get_all("Authorization", [])]
        return path == FEED_PATH and server.opens(authorizations, query)

    def _send(self, status: int, body: bytes) -> None:
        self.close_connection = True
        self.send_response(status)
        if status == 200:
            self.send_header("Content-Type", _JSON)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FeedServer:
    """The feed on ``HOST:port`` behind ``key`` for the profile ``owner`` (the plugin's registry
    key of it, which a reload of the profile keeps): ``start`` binds and serves in a daemon
    thread, ``publish`` swaps the body, ``close`` stops it. Nothing here logs the key."""

    def __init__(self, port: int, key: str, waiting: bytes, *, owner: str) -> None:
        self.port = port
        self._owner = owner
        # An environment value can carry undecodable bytes as surrogates: such a key matches no
        # request (a request's key is valid UTF-8) and does not raise here.
        self._key = key.encode("utf-8", "surrogateescape")
        self._waiting = waiting
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self.bound_port: int | None = None

    def start(self) -> bool:
        """True when serving (already, or now); False with one WARNING when the port cannot be
        bound. Any ``OSError`` of the bind is that warning, never an exception."""
        if self._server is not None:
            return True
        try:
            server = _Server(self.port, self._key, self._waiting, self._owner)
        except OSError as exc:
            logger.warning("feed: port %s not bound: %s", self.port, _errno_name(exc))
            return False
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": _POLL_SECONDS},
            name=THREAD_NAME,
            daemon=True,
        )
        thread.start()
        self._server, self._thread, self.bound_port = server, thread, server.server_port
        return True

    def publish(self, body: bytes) -> None:
        """The body every keyed request gets from now on, by this server or the next of the
        same owner on the port (after a reload too), kept with the owner."""
        _bodies()[self.port] = (self._owner, body)

    def close(self) -> None:
        """Stops serving and frees the port, waiting at most ``JOIN_SECONDS`` for the thread; a
        request still being answered ends in its own daemon thread. Safe to call twice."""
        server, thread = self._server, self._thread
        self._server, self._thread, self.bound_port = None, None, None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        if thread is not None:
            thread.join(timeout=JOIN_SECONDS)
