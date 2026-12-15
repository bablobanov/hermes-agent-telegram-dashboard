"""The colour palettes of the widget themes (1.1.3).

Copied from the Telegram widget mode of ``main`` (``widget/packets.py``, section ``themes``,
and ``valid_theme`` of ``widget/mode.py``), values and comments unchanged, so the phone widgets
of the JSON feed colour by the same themes. This is the one source: the port to ``main`` makes
``widget/packets.py`` import it and drops its own copy.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("hermes.plugins.telegram_dashboard_probe")

DEFAULT_THEME = "telegram"
# Palettes for Telegram's dark theme; the light theme and ``telegram`` keep the chat's own
# colours. Six base colours each (midnight, ember and mono by Anton; neon from the owner's
# reference of 10.11), warn and crit chosen to differ from the accent and the bars in hue and to
# keep 3:1 to the bar's track (the tests check both). Optional: ``bar`` (default the accent),
# ``val`` (the values; the text), ``bar2`` (the bar's far end, a gradient; the bar), ``alw`` (the
# "Needs attention" card; warn over the card at 20%).
PALETTES: dict[str, dict[str, str]] = {
    "midnight": {
        "bg": "0f121e",
        "card": "191d2e",
        "line": "31364c",
        "ink": "ebeaf5",
        "mut": "a4a9c0",
        "acc": "a69beb",
        "warn": "f2b84b",
        "crit": "f47a80",
    },
    "ember": {
        "bg": "191311",
        "card": "271d19",
        "line": "49352a",
        "ink": "f5e3d2",
        "mut": "bca390",
        "acc": "cd965e",
        "warn": "e9e05c",
        "crit": "f2667d",
        "alw": "4e3819",  # warm amber (#e8a317 at 20%): the lemon warn over brown reads olive
    },
    "mono": {
        "bg": "121414",
        "card": "1c1f1e",
        "line": "353b38",
        "ink": "e8e9e5",
        "mut": "a6aea8",
        "acc": "c7d1c9",
        "warn": "e8b54a",
        "crit": "ef6f6c",
    },
    "neon": {
        "bg": "1c1028",
        "card": "2a1836",
        "line": "43304f",
        "ink": "f6eeff",
        "mut": "b8a8c8",
        "acc": "f550b4",
        "warn": "ffd60a",
        "crit": "ff6a3d",
        "bar": "a068f0",
        "val": "48dce6",
        "bar2": "f550b4",
    },
}
THEMES = (DEFAULT_THEME, *PALETTES)
# The order the widget reads a palette in: six hex digits each.
TOKENS = (
    "bg",
    "card",
    "line",
    "ink",
    "mut",
    "acc",
    "on",
    "warn",
    "crit",
    "trk",
    "alw",
    "alc",
    "bar",
    "val",
    "bar2",
)


def mix(a: str, b: str, share: float) -> str:
    """``a`` over ``b`` at ``share``, channel by channel in sRGB (``color-mix(in srgb …)``)."""
    channels = (
        round(int(a[i : i + 2], 16) * share + int(b[i : i + 2], 16) * (1 - share))
        for i in (0, 2, 4)
    )
    return "".join(f"{c:02x}" for c in channels)


def colours(name: str) -> dict[str, str] | None:
    """All the tokens of a palette: the button text is the background, the bar's track the text
    over the card at 10%, the tinted cards warn and crit over the card at 20%."""
    base = PALETTES.get(name)
    if base is None:
        return None
    out = dict(base)
    out.setdefault("on", base["bg"])
    out.setdefault("trk", mix(base["ink"], base["card"], 0.10))
    out.setdefault("alw", mix(base["warn"], base["card"], 0.20))
    out.setdefault("alc", mix(base["crit"], base["card"], 0.20))
    out.setdefault("bar", base["acc"])
    out.setdefault("val", base["ink"])
    out.setdefault("bar2", out["bar"])
    return out


def valid_theme(value: object) -> str:
    """A theme of ``THEMES``; anything else, of any type, is the default with a WARNING."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return DEFAULT_THEME
    name = value.strip().lower() if isinstance(value, str) else None
    if name in THEMES:
        return str(name)
    themes = ", ".join(THEMES)
    logger.warning("feed: theme is not one of %s; using %s", themes, DEFAULT_THEME)
    return DEFAULT_THEME
