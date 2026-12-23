"""External limit sources: a local HTTP endpoint that answers in contract 1.

The public extension point of 0.8.0. The plugin asks ``GET <url>`` on loopback, optionally with
``Authorization: Bearer <value of key_env>``, and reads the answer described in the README
("External limit sources"): provider, state, windows with scope, severity and reset, plan and
login date. Nothing here knows who answers; any local process can.

Guards: the URL is loopback http only; no proxy from the environment, no redirect, 64 KB at most.
The key is read here and nowhere else, with the engine's ``agent.secret_scope.get_secret`` (the
active profile's value; the process environment outside Hermes), and never from a bot token
variable: the engine's Telegram adapter reads ``TELEGRAM_BOT_TOKEN``, the cron path of this
dashboard reads ``HERMES_DASHBOARD_BOT_TOKEN``, and any ``*_BOT_TOKEN`` is refused with them. The
plugin never reads the bot token itself (the catalog review, hermes-agent#122408). A key with
whitespace or a control character is never sent, and a failed request names the error's class
only, with or without a key: the text of a transport error can quote the URL with its query, and
the header.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import re
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from .policy import sanitize_public_text
from .timeparse import is_from_the_future, parse_timestamp

CONTRACT = 1
MAX_SOURCES = 4
MAX_WINDOWS = 6
MAX_BODY_BYTES = 64 * 1024
DEFAULT_TIMEOUT_SECONDS = 20.0
MIN_TIMEOUT_SECONDS = 1.0
MAX_TIMEOUT_SECONDS = 120.0
# The tick waits this long for a source at most. The request itself runs on in its worker with
# the source's own timeout; a late answer is the next tick's line.
TICK_TIMEOUT_SECONDS = 25.0
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
BOT_TOKEN_VARIABLES = frozenset({"TELEGRAM_BOT_TOKEN", "HERMES_DASHBOARD_BOT_TOKEN"})
BOT_TOKEN_SUFFIX = "_BOT_TOKEN"
BOT_TOKEN_REFUSAL = "key_env names a bot token variable"
SECRET_SCOPE_MODULE = "agent.secret_scope"
UNSCOPED_REFUSAL = "key not readable outside a profile scope"
KEY_CHARACTERS_REFUSAL = "key has characters a header cannot carry"
# What a keyed source's answer shows where it echoed the key, and instead of a displayed string
# that still holds KEY_PIECE characters of the key in a row after cleaning and cutting.
KEY_PLACEHOLDER = "[key]"
KEY_HIDDEN = "[key hidden]"
KEY_PIECE = 8
# A key shorter than a piece is never sent: every displayed string can then be checked for pieces.
KEY_SHORT_REFUSAL = f"key shorter than {KEY_PIECE} characters"
SEVERITIES = ("normal", "warning", "critical")
SOURCE_LABEL = "external"
_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

HttpGet = Callable[[str, dict[str, str], float], tuple[int, bytes]]


@dataclass(frozen=True, slots=True)
class Source:
    """One configured entry. ``problem`` set: the entry was refused and is never asked."""

    number: int
    url: str
    key_env: str | None
    timeout_seconds: float
    problem: str | None = None

    @property
    def key(self) -> str:
        """The name of the source's cache and worker: stable per URL, the URL itself unshown."""
        seed = self.url or f"entry {self.number}"
        return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]


def is_bot_token_variable(name: str) -> bool:
    upper = name.upper()
    return upper in BOT_TOKEN_VARIABLES or upper.endswith(BOT_TOKEN_SUFFIX)


# ----------------------------------------------------------------------------- the setting


def read_sources(raw: object) -> tuple[Source, ...]:
    """``limits_sources`` from the config as entries; a bad entry is kept with its problem so
    the screen can say why, never dropped silently. Never raises."""
    if raw is None or raw == "" or (isinstance(raw, list | tuple) and not raw):
        return ()
    if not isinstance(raw, list | tuple):
        return (Source(1, "", None, DEFAULT_TIMEOUT_SECONDS, "limits_sources must be a list"),)
    sources = [_read_entry(number, entry) for number, entry in enumerate(raw, start=1)]
    extra = [replace(s, problem=f"more than {MAX_SOURCES} sources") for s in sources[MAX_SOURCES:]]
    return (*sources[:MAX_SOURCES], *extra)


def _read_entry(number: int, entry: object) -> Source:
    if not isinstance(entry, Mapping):
        return Source(number, "", None, DEFAULT_TIMEOUT_SECONDS, "entry is not a mapping")
    url = entry.get("url")
    url_text = url.strip() if isinstance(url, str) else ""
    key_env = entry.get("key_env")
    problem = _url_problem(url_text) or _key_env_problem(key_env)
    return Source(
        number,
        url_text,
        key_env if isinstance(key_env, str) and key_env else None,
        _timeout(entry.get("timeout_seconds")),
        problem,
    )


def _url_problem(url: str) -> str | None:
    if not url:
        return "url missing"
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - a port outside 0..65535 raises here
    except ValueError:
        return "url unreadable"
    if parts.scheme != "http":
        return "url must be http on loopback"
    if parts.username is not None or parts.password is not None:
        return "url must not carry credentials"
    if (parts.hostname or "") not in LOOPBACK_HOSTS:
        return "url must be on loopback"
    return None


def _key_env_problem(key_env: object) -> str | None:
    if key_env is None or key_env == "":
        return None
    return variable_problem(key_env)


def variable_problem(name: object) -> str | None:
    """Why ``name`` cannot be a ``key_env``: not a variable name, or a bot token's variable,
    which the plugin never reads. ``None`` when it can. The feed's ``key_env`` (1.1.3) is held
    to the same rule (``feed_server.key_env_problem``)."""
    if not isinstance(name, str) or not _VARIABLE_NAME.fullmatch(name):
        return "key_env is not a variable name"
    if is_bot_token_variable(name):
        return BOT_TOKEN_REFUSAL
    return None


def _timeout(raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, int | float) or not _finite(raw):
        return DEFAULT_TIMEOUT_SECONDS
    return min(max(float(raw), MIN_TIMEOUT_SECONDS), MAX_TIMEOUT_SECONDS)


def _finite(value: int | float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


# ----------------------------------------------------------------------------- one attempt


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is not followed: urllib would carry the key on to wherever it points."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def http_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    """One GET without proxies and redirects; the body of an error answer is not read."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    request = urllib.request.Request(url, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            return int(response.status), bytes(response.read(MAX_BODY_BYTES + 1))
    except urllib.error.HTTPError as exc:
        exc.close()
        return int(exc.code), b""


class KeyUnavailable(Exception):
    """No key to send; ``args[0]`` is the reason for the item (never an engine text, never any
    part of the key)."""


def read_secret(name: str) -> str:
    """The value of ``name`` through the engine's ``get_secret``, imported at call time: a
    source's key, and the feed's since 1.1.4 (``feed_server.read_key``).

    The process environment only when the engine module does not exist at all (the standalone
    CLI, CI). Raises ``KeyUnavailable`` with the public reason otherwise; never anything else.
    """
    try:
        module = importlib.import_module(SECRET_SCOPE_MODULE)
    except ModuleNotFoundError as exc:
        if exc.name in ("agent", SECRET_SCOPE_MODULE):
            return os.environ.get(name, "")
        raise KeyUnavailable(f"key lookup failed: {type(exc).__name__}") from None
    except Exception as exc:
        raise KeyUnavailable(f"key lookup failed: {type(exc).__name__}") from None
    try:
        key: Any = module.get_secret(name, "")
    except Exception as exc:
        if _is_unscoped(module, exc):
            raise KeyUnavailable(UNSCOPED_REFUSAL) from None
        raise KeyUnavailable(f"key lookup failed: {type(exc).__name__}") from None
    return key if isinstance(key, str) else ""


def _is_unscoped(module: object, exc: Exception) -> bool:
    """The engine's ``UnscopedSecretError`` or a subclass of it, by ``isinstance`` when the
    module exposes the class; by the class's name along the MRO only when it does not. Never
    raises."""
    try:
        engine_class = getattr(module, "UnscopedSecretError", None)
        if isinstance(engine_class, type):
            return isinstance(exc, engine_class)
        return any(c.__name__ == "UnscopedSecretError" for c in type(exc).__mro__)
    except Exception:
        return False


def _source_key(name: str, environ: Mapping[str, str] | None) -> str:
    """The key to send for ``key_env`` ``name``; ``KeyUnavailable`` with the public reason
    when there is none to send. The reason never carries any part of the value."""
    # read_sources refuses these names already; checked again so that an entry built any
    # other way cannot read a bot token either.
    if is_bot_token_variable(name):
        raise KeyUnavailable(BOT_TOKEN_REFUSAL)
    key = read_secret(name) if environ is None else environ.get(name, "")
    if not key:
        raise KeyUnavailable(f"{name} not set")
    if not _header_safe(key):
        raise KeyUnavailable(KEY_CHARACTERS_REFUSAL)
    if len(key) < KEY_PIECE:
        raise KeyUnavailable(KEY_SHORT_REFUSAL)
    return key


def _header_safe(key: str) -> bool:
    """No whitespace and no control character in the key. http.client refuses CR and LF in a
    header value and puts the whole value, ``Bearer <key>``, into the text of its error."""
    return not any(ch.isspace() or unicodedata.category(ch) == "Cc" for ch in key)


def fetch_item(
    source: Source,
    *,
    now: datetime,
    get: HttpGet = http_get,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """One attempt at the source as a payload item (the shape ``collect._quota_from_item``
    reads) with ``provider``, ``plan``, ``login_expires_at`` and per-window ``scope`` and
    ``severity``. Never raises."""
    item = _empty_item()
    if source.problem:
        item["reason"] = source.problem
        return item
    headers = {"Accept": "application/json"}
    # Set when the header is built, never read back from what ``get`` was handed.
    key: str | None = None
    if source.key_env:
        try:
            key = _source_key(source.key_env, environ)
        except KeyUnavailable as unavailable:
            item["reason"] = str(unavailable)
            return item
        headers["Authorization"] = f"Bearer {key}"
    try:
        status, body = get(source.url, dict(headers), source.timeout_seconds)
    except Exception as exc:
        item["reason"] = f"request failed: {_failure(exc)}"
        return item
    return _read_answer(status, body, now=now, key=key)


def _read_answer(
    status: int, body: bytes, *, now: datetime, key: str | None = None
) -> dict[str, Any]:
    """The answer as an item. From a source that was sent ``key`` every displayed string is
    kept free of it (``_text``); the control fields are read as received."""
    item = _empty_item()
    if status != 200:
        item["reason"] = _text(f"HTTP {status}", 16, key)
        return item
    if len(body) > MAX_BODY_BYTES:
        item["reason"] = "answer over 64 KB"
        return item
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        item["reason"] = "answer shape: not JSON"
        return item
    except RecursionError:
        item["reason"] = "answer shape: nested too deep"
        return item
    return parse_contract(payload, now=now, key=key)


# ----------------------------------------------------------------------------- the contract


def parse_contract(payload: object, *, now: datetime, key: str | None = None) -> dict[str, Any]:
    """Contract 1 as a payload item. Unknown keys are ignored. The control fields (contract,
    state, windows, severity, numbers, stamps) are checked as received, and a reason about one
    never quotes it; every displayed string is cleaned, and kept free of ``key`` when the
    source was sent one (``_text``). A shape the contract does not allow is "no data"."""
    item = _empty_item()
    if not isinstance(payload, dict):
        item["reason"] = "answer shape: not an object"
        return item
    version = payload.get("contract")
    if version != CONTRACT or isinstance(version, bool):
        # Fixed text: a refused control field is never quoted, it can hold anything (the key).
        whole = isinstance(version, int) and not isinstance(version, bool)
        item["reason"] = "unsupported contract" if whole else "answer shape: contract"
        return item
    provider = _text(payload.get("provider"), 24, key)
    if provider is None:
        item["reason"] = "answer without provider"
        return item
    item.update(
        provider=provider,
        plan=_text(payload.get("plan"), 24, key),
        login_expires_at=_moment(payload.get("login_expires_at")),
    )
    return _with_state(item, payload, now=now, key=key)


def _with_state(
    item: dict[str, Any], payload: dict[str, Any], *, now: datetime, key: str | None
) -> dict[str, Any]:
    state = payload.get("state")
    if state == "unavailable":
        item["reason"] = _text(payload.get("reason"), 60, key) or "source unavailable"
        return item
    if state == "login_expired":
        item.update(status="expired", fetched_at=_fetched(payload, now))
        return item
    if state != "ok":
        item["reason"] = "answer shape: state"
        return item
    windows = payload.get("windows")
    if not isinstance(windows, list):
        item["reason"] = "answer shape: windows"
        return item
    item.update(
        status="available",
        fetched_at=_fetched(payload, now),
        windows=[_window(raw, key) for raw in windows if isinstance(raw, dict)][:MAX_WINDOWS],
    )
    return item


def _window(raw: dict[str, Any], key: str | None) -> dict[str, Any]:
    severity = raw.get("severity")
    return {
        "label": _text(raw.get("label"), 24, key) or "window",
        "used_percent": _percent(raw.get("used_percent")),
        "reset_at": _moment(raw.get("resets_at")),
        "scope": _text(raw.get("scope"), 24, key),
        "severity": severity if severity in SEVERITIES else None,
    }


def _percent(used: object) -> float | None:
    """A share from 0 to 100; anything else is no number, never a clamped one."""
    if isinstance(used, bool) or not isinstance(used, int | float) or not _finite(used):
        return None
    return float(used) if 0 <= used <= 100 else None


def _fetched(payload: dict[str, Any], now: datetime) -> str:
    """The source's own stamp of its numbers; the time of reading when it has none or it is
    ahead of the clock (a stamp from the future cannot be proven)."""
    moment = _parsed_moment(payload.get("fetched_at"))
    if moment is None or is_from_the_future((now - moment).total_seconds()):
        return now.isoformat()
    return moment.isoformat()


def _moment(value: object) -> str | None:
    """A moment of the answer as this code renders the parsed time (UTC, ``isoformat``), never
    the received text: a key that is itself a valid moment does not pass through verbatim."""
    moment = _parsed_moment(value)
    return moment.isoformat() if moment is not None else None


def _parsed_moment(value: object) -> datetime | None:
    """The check on the received value: ISO-8601 text only."""
    return parse_timestamp(value) if isinstance(value, str) else None


def _text(value: object, limit: int, key: str | None = None) -> str | None:
    """A displayed string of the answer, stripped, cleaned and cut. From a source that was sent
    ``key``: ``Bearer <key>`` and the key are ``[key]`` before that (one pass, so no cut can
    leave a prefix of an exact echo), and a result that still holds a piece of the key (a
    service printing part of a token, a key cleaning put back together) is hidden as a whole."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = _key_echo(key).sub(KEY_PLACEHOLDER, value.strip()) if key else value.strip()
    shown = sanitize_public_text(text, limit=limit) or None
    if shown is not None and key and _holds_key_piece(shown, key):
        return KEY_HIDDEN
    return shown


def _key_echo(key: str) -> re.Pattern[str]:
    """``Bearer <key>`` or the key itself, in any case."""
    return re.compile(rf"(?:\bbearer\s+)?{re.escape(key)}", re.IGNORECASE)


def _holds_key_piece(text: str, key: str) -> bool:
    """Any ``KEY_PIECE`` characters of the key in a row, case aside (every key that is sent has
    at least that many, ``_source_key``). The windows are cut from the key's own characters and
    folded one by one: folding the key first would shift them where a character folds to two."""
    folded = text.casefold()
    windows = (key[i : i + KEY_PIECE].casefold() for i in range(len(key) - KEY_PIECE + 1))
    return any(window in folded for window in windows)


def _empty_item() -> dict[str, Any]:
    return {
        "provider": None,
        "status": "unavailable",
        "reason": None,
        "source": SOURCE_LABEL,
        "fetched_at": None,
        "windows": [],
    }


def _failure(exc: BaseException) -> str:
    """A failed request's error by its class, never its text: the text can quote the source's
    URL, its query among it (a token an operator put there), and with a key the header.
    ``URLError`` is named by the error it wraps (``ConnectionRefusedError``: the source is not
    running), whose class carries nothing of the URL either."""
    wrapped = getattr(exc, "reason", None) if isinstance(exc, urllib.error.URLError) else None
    return type(wrapped if isinstance(wrapped, BaseException) else exc).__name__
