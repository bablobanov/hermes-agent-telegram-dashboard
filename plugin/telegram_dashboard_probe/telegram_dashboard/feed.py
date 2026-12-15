"""The feed of the phone widgets (1.1.3, contract 1): the main screen as one JSON document.

A widget on a phone's home screen reads this and draws the same screen the pinned message shows:
the status with its mark, what needs attention, a line per limit with its numbers, the Hermes
version and the cron counts, in the colours of one of the themes. The document never says more
than the main screen says: every string comes out of ``render_parts`` (the blocks the text form
is made of) or out of the helpers behind its lines, and what the screen leaves for its Details
(ages, counts, reasons, stamps) is not here. A provider without a number has words, never a zero.

The functions are pure and do no I/O: ``build`` is called with a collected snapshot on every
tick, ``waiting`` before the first one, ``unavailable`` when a screen could not be built, and
``encode`` turns a document into the bytes the loopback server sends.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from datetime import datetime, tzinfo
from typing import Any

from . import __version__
from .palettes import colours, valid_theme
from .policy import sanitize_public_text
from .render import (
    _LOGIN_EXPIRED,
    _TOP_LINE,
    QUOTA_WARN_PERCENT,
    ScreenParts,
    _state_cell,
    bound_text,
    drawn_quotas,
    render_parts,
    to_telegram_plain,
)
from .schema import CronSummary, DashboardSnapshot, QuotaMetric, QuotaWindow, VersionSummary
from .timeparse import parse_timestamp

CONTRACT = 1
# The lines of "Needs attention" a widget has room for; the rest is on the pinned message.
ATTENTION_LIMIT = 3
# The main screen is 150 to 300 characters; the bound keeps the document under 4 KB whatever
# a state brings (the tests count every demo state in every theme).
TEXT_LIMIT = 1500

_MARKS = {"normal": "🟢", "warning": "🟡", "critical": "🔴", "unknown": "⚪"}
_ATTENTION_TITLE = "## "
_ITEM_PREFIX = "- "
# What the main screen cuts a provider's name and a version to.
_PROVIDER_LIMIT = 40
_VERSION_LIMIT = 24
# What the collector cuts a provider's words for a window to (``collect._window_of``).
_NOTE_LIMIT = 24
_NO_DATA_YET = "No data yet"
_UNAVAILABLE = "Dashboard data unavailable"


def build(
    snapshot: DashboardSnapshot,
    *,
    now: datetime,
    period_seconds: int,
    zone: tzinfo,
    theme: str,
) -> dict[str, Any]:
    """The document of one collected snapshot, rendered at ``now`` in ``zone``. The message's
    banners (a stale or lost pinned message) are about the Telegram message, not the feed:
    ``delivery`` is ``None``."""
    parts = render_parts(snapshot, now=now, delivery=None, period_seconds=period_seconds, zone=zone)
    status = snapshot.overall if snapshot.overall in _MARKS else "unknown"
    return {
        "contract": CONTRACT,
        "dashboard": __version__,
        "collected_at": snapshot.observed_at or None,
        "period_seconds": period_seconds,
        "status": status,
        "mark": _MARKS[status],
        "headline": _headline(parts),
        "attention": _attention(parts),
        "limits": _limits(snapshot, now, zone),
        "hermes": _hermes(snapshot.version),
        "cron": _cron(snapshot.cron),
        "theme": _theme(theme),
        "text": _text(parts.lines),
    }


def waiting(*, period_seconds: int, theme: str) -> dict[str, Any]:
    """Before the first collection: nothing is known, and no time is made up for it."""
    return _unknown(_NO_DATA_YET, [], f"{_MARKS['unknown']} {_NO_DATA_YET}", period_seconds, theme)


def unavailable(reason: str, *, period_seconds: int, theme: str) -> dict[str, Any]:
    """A collection that gave no screen, with ``reason`` (a short phrase, never a traceback)."""
    text = f"{_MARKS['unknown']} {_UNAVAILABLE}\n{reason}"
    return _unknown(_UNAVAILABLE, [reason], text, period_seconds, theme)


def encode(document: dict[str, Any]) -> bytes:
    """The bytes the server sends: compact UTF-8, the marks and the words unescaped."""
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _unknown(
    headline: str, attention: list[str], text: str, period_seconds: int, theme: str
) -> dict[str, Any]:
    """A document of the keys of ``build`` with no snapshot behind it."""
    return {
        "contract": CONTRACT,
        "dashboard": __version__,
        "collected_at": None,
        "period_seconds": period_seconds,
        "status": "unknown",
        "mark": _MARKS["unknown"],
        "headline": headline,
        "attention": attention,
        "limits": [],
        "hermes": None,
        "cron": None,
        "theme": _theme(theme),
        "text": text,
    }


def _headline(parts: ScreenParts) -> str:
    """``Healthy``: the words of the top line between its mark and ``· updated …``, read by the
    pattern the text converters read that line with."""
    lines = (line for block in parts.blocks if block.key == "head" for line in block.lines)
    top = next((m for m in map(_TOP_LINE.fullmatch, lines) if m is not None), None)
    if top is None:
        raise ValueError("the main screen has no top line")
    return top.group(2).partition(" ")[2]


def _attention(parts: ScreenParts) -> list[str]:
    """The lines of "Needs attention" as the screen words them, without its title and the list
    dash, the first ``ATTENTION_LIMIT``."""
    for block in parts.blocks:
        if block.key == "attention":
            lines = [line for line in block.lines if not line.startswith(_ATTENTION_TITLE)]
            return [line.removeprefix(_ITEM_PREFIX) for line in lines][:ATTENTION_LIMIT]
    return []


def _limits(snapshot: DashboardSnapshot, now: datetime, zone: tzinfo) -> list[dict[str, Any]]:
    """An entry per provider that has a line on the screen (``drawn_quotas``)."""
    return [_provider(quota, now, zone) for quota in drawn_quotas(snapshot.capacity.quotas, now)]


def _provider(quota: QuotaMetric, now: datetime, zone: tzinfo) -> dict[str, Any]:
    """A provider whose windows the screen shows (``official``, with windows) has them and no
    ``state``; every other one has its ``state`` in words and no windows, never a made-up
    number."""
    numbered = quota.kind == "official" and bool(quota.windows)
    return {
        "provider": sanitize_public_text(quota.provider, limit=_PROVIDER_LIMIT),
        "state": None if numbered else _state(quota, now, zone),
        "windows": [_window(window) for window in quota.windows] if numbered else [],
    }


def _state(quota: QuotaMetric, now: datetime, zone: tzinfo) -> str:
    if quota.kind == "expired":
        return _LOGIN_EXPIRED
    return _state_cell(quota, now, zone)


def _window(window: QuotaWindow) -> dict[str, Any]:
    return {
        "label": window.label,
        "scope": window.scope,
        "used_percent": _percent(window.used_percent),
        "resets_at": _iso(window.reset_at),
        "level": _level(window),
        "note": _note(window),
    }


def _note(window: QuotaWindow) -> str | None:
    """The provider's words for a window it gave no number for (``unlimited``), where the screen
    says them in place of the share; with a number the screen shows the number and no words.
    The collector has cut and cleaned them; the same cut here keeps a note nobody cleaned off
    the feed."""
    if window.used_percent is not None or not window.note:
        return None
    return sanitize_public_text(window.note, limit=_NOTE_LIMIT) or None


def _percent(value: float | None) -> int | None:
    """The share to a whole percent as the screen rounds it; ``None`` for no number."""
    if value is None or not math.isfinite(value):
        return None
    return round(value)


def _iso(value: str | None) -> str | None:
    """The reset as ISO text in UTC; ``None`` when there is none or it cannot be read."""
    moment = parse_timestamp(value)
    return moment.isoformat() if moment is not None else None


def _level(window: QuotaWindow) -> int:
    """2 used up or called critical by the provider, 1 from ``QUOTA_WARN_PERCENT`` or called
    warning by the provider (the screen's own mark), else 0."""
    share = window.used_percent if window.used_percent is not None else 0.0
    if share >= 100 or window.severity == "critical":
        return 2
    if share >= QUOTA_WARN_PERCENT or window.severity == "warning":
        return 1
    return 0


def _hermes(version: VersionSummary | None) -> dict[str, Any] | None:
    if version is None:
        return None
    return {
        "running": _release(version.running),
        "latest": _release(version.latest),
        "behind": version.behind,
    }


def _release(value: str | None) -> str | None:
    return sanitize_public_text(value, limit=_VERSION_LIMIT) if value else None


def _cron(cron: CronSummary | None) -> dict[str, Any] | None:
    if cron is None:
        return None
    return {
        "state": cron.state,
        "active": cron.active,
        "paused": cron.paused,
        "failing": len(cron.failing),
    }


def _theme(name: str) -> dict[str, Any]:
    """The theme's name and every token of its palette with a ``#``; ``telegram`` has no colours
    of its own (the widget takes the system's), and a name that is no theme is the default."""
    theme = valid_theme(name)
    palette = colours(theme)
    if palette is None:
        return {"name": theme, "colors": None}
    return {"name": theme, "colors": {token: f"#{value}" for token, value in palette.items()}}


def _text(lines: Sequence[str]) -> str:
    """The main screen as the plain text form writes it, cut to ``TEXT_LIMIT``."""
    return bound_text(to_telegram_plain("\n".join(lines)), TEXT_LIMIT)
