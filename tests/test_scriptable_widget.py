"""The Scriptable widget of the feed (1.1.3): ``widgets/scriptable/hermes-dashboard.js``.

The script runs in Node on a fake of the Scriptable API, ``tests/scriptable_stub.mjs``, whose
members are only those the Scriptable docs list: a call the docs do not have, a value of a type
they do not take, or a script that throws fails here and not on a phone. Node runs the stub once
for the module: every demo state in every theme, an edge document (the limits no demo state
has), a document of five windows whose last is used up, ``waiting`` and ``unavailable``, in the
three widget sizes, fresh and with the request failing.

Pinned: the theme's background (the system's for ``telegram``); the mark and the headline; the
attention lines a size has room for; a row per window (or per provider's words) with its name
and share; when the rows outnumber the room, the loudest (level, then share, then order) drawn
in the document's order, so a warning is never the one left out, and ``+N more`` for the rest;
the small widget's one row the loudest; a bar per window with a number, its fill the share
of the track, in the theme's bar colours (a gradient in ``neon``) or warn and crit by level; the
Hermes and cron lines; the moment of the data; a refresh in five minutes, or sooner at the first
moment the data is older than two periods (Codex C3: staleness is drawn at a run, so the next
run is asked for then); the key in the request's header and the Keychain only, never drawn and
never cached; the cache holds the last good document, and a failed request draws it with
``⚠ stale``, the reason class and the moment it came; data older than two of its periods
(``collected_at`` against the phone's clock, which the stub fixes per run) is ``⚠ stale`` with
its mark muted, never green, and a document with no moment is never old; without a cache
``⚠ No data`` and the reason class, never the URL; no key over plain ``http``, and no redirect
followed (the stub models ``Request.onRedirect`` as the docs say); in the app a missing key, or a
404, is asked for and kept in the Keychain. Codex C1: the key and the cache are an address's own,
named by the SHA-256 of its origin and path (``digest``; round 2: a 32-bit name could be made to
collide): two widgets of one phone, sharing its Keychain and its Library (the stub's ``steps``),
never send one address's key to the other nor draw the other's document, an address picked to
collide with another's old name included; the script's SHA-256 against hashlib on known answers.

``widgets/demo-feed.json`` is the document of demo state 14 in ``neon``; the test never writes
into the tree: ``python tests/test_scriptable_widget.py --write-demo`` writes the file again.
Without ``node`` the module skips, unless ``CI`` is set: there it fails.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    # Run as a script (``--write-demo``): the pythonpath of pyproject's pytest section is not set.
    sys.path.insert(0, str(ROOT / "plugin" / "telegram_dashboard_probe"))

import pytest  # noqa: E402

from telegram_dashboard import feed, palettes, render, states  # noqa: E402
from telegram_dashboard.schema import CapacitySummary, QuotaMetric, QuotaWindow  # noqa: E402
from telegram_dashboard.timeparse import parse_timestamp  # noqa: E402

SCRIPT = ROOT / "widgets" / "scriptable" / "hermes-dashboard.js"
STUB = ROOT / "tests" / "scriptable_stub.mjs"
DEMO = ROOT / "widgets" / "demo-feed.json"
WRITE_DEMO = "python tests/test_scriptable_widget.py --write-demo"
DEMO_STATE, DEMO_THEME = 14, "neon"
DEMO_FILE = f"s{DEMO_STATE:02d}-{DEMO_THEME}.json"

URL = "https://feed.example/dashboard-feed"
PLAIN_URL = URL.replace("https:", "http:")
KEY = "5f1c" * 16
NEW_KEY = "a9e0" * 16
# A second feed on the same phone (Codex C1): another address, another key.
URL_B = "https://other.example/dashboard-feed"
KEY_B = "b7d2" * 16
# Codex round 2: an address whose 32-bit FNV-1a was URL's (d189bd84), found by a search over path
# suffixes. A name anyone can make collide sent URL's key there; SHA-256 does not collide.
URL_COLLIDING = "https://other.example/dashboard-feed/hIF4BP"
# The names of an address's Keychain entry and cache file, before its digest.
KEY_PREFIX = "hermes-dashboard-feed-key"
CACHE_PREFIX = "hermes-dashboard-feed"
FAMILIES = ("small", "medium", "large")
# What the script gives each size: lines of "Needs attention", rows of limits (the last row of a
# cut list says how many more; the small one shows its first row only).
ATTENTION = {"small": 0, "medium": 2, "large": 3}
ROWS = {"small": 1, "medium": 4, "large": 8}
# The screen's lines the large widget takes from the feed's text: what works, what was not checked.
SCREEN_LINES = ("✓", "❔")  # the marks only: the screen puts a no-break space after ✓
# Large draws its blocks' titles with this many lines of notes, screen and rows or fewer.
ROOMY_LINES = 9
LARGE_TITLES = ("🧠 Limits used",)
ATTENTION_TITLE = "🛠 Needs attention"
STALE = "⚠ stale"
STALE_MINUTES = 25
# The feed's mark for "unknown": what a stale document's mark is drawn as (no green for old data).
MUTED_MARK = "⚪"
# A phone's clock where the document has no moment of its own (``waiting``, ``unavailable``).
SOME_DAY = "2026-12-15T09:00:00+00:00"
# Where a redirect of the feed's address leads: a login page of another host.
ELSEWHERE = "https://login.example/sign-in"
REFRESH_MS = 5 * 60 * 1000
FEED_LAG_MS = 2 * 60 * 1000  # how long after its moment and a period the next document is out
# ``telegram`` has no colours of its own: the widget is white, or the grey of iOS's own widgets.
SYSTEM_BG = "dynamic(#ffffff,#1c1c1e)"
# The screen's words for a cron state without counts.
CRON_WORDS = {
    "unknown": "no data",
    "unsupported": "not observed",
    "stalled": "ticker silent",
    "ticks_failing": "ticks failing",
}
OFFLINE = {"offline": True}


def utf8_as_the_script(text: str) -> bytes:
    """The UTF-8 bytes the script hashes for ``text``, a string of UTF-16 code units in
    JavaScript: through UTF-16 with ``surrogatepass`` (a pair of surrogates becomes its code
    point) and back with ``replace``, so a lone surrogate becomes U+FFFD as in the script.
    ``encode("utf-8", "surrogatepass")`` alone would write a lone surrogate as three bytes of
    its own (``ED A0 80``) and disagree with the script."""
    units = text.encode("utf-16-le", "surrogatepass")
    return units.decode("utf-16-le", "replace").encode("utf-8")


def sha256_hex(text: str) -> str:
    """SHA-256 of ``text`` as the script takes it, by hashlib: 64 hex digits."""
    return hashlib.sha256(utf8_as_the_script(text)).hexdigest()


def address_of(url: str) -> str:
    """What names an address in the script: its origin (scheme and host lower-cased) and path,
    without the query or the fragment."""
    bare = re.split(r"[?#]", url, maxsplit=1)[0]
    at = bare.find("/", bare.find("//") + 2)
    return bare.lower() if at < 0 else bare[:at].lower() + bare[at:]


def digest(url: str) -> str:
    """The name the script gives an address (Codex C1 and round 2), written apart from the
    script's so a change of it shows here: SHA-256 of the UTF-8 bytes of ``address_of(url)``, as
    64 hex digits."""
    return sha256_hex(address_of(url))


def key_name(url: str) -> str:
    """The Keychain entry of an address's key."""
    return f"{KEY_PREFIX}-{digest(url)}"


def cache_name(url: str) -> str:
    """The file, in the app's Library, of an address's last good document."""
    return f"{CACHE_PREFIX}-{digest(url)}.json"


def _node_version() -> str:
    node = shutil.which("node")
    if node is None:
        return "no-node"
    done = subprocess.run(
        [node, "--version"], capture_output=True, text=True, timeout=60, check=False
    )
    return done.stdout.strip() or "unknown"


NODE_VERSION = _node_version()


def node_path() -> str:
    node = shutil.which("node")
    if node is None:
        if os.environ.get("CI"):
            pytest.fail("node is not on PATH: CI runs the Scriptable widget on the stub")
        pytest.skip("node is not on PATH")
    return node


def demo_state() -> states.State:
    return next(st for st in states.all_states() if st.number == DEMO_STATE)


def demo_document() -> dict[str, Any]:
    st = demo_state()
    return feed.build(st.snapshot, now=st.now, period_seconds=60, zone=UTC, theme=DEMO_THEME)


def edge_document(theme: str) -> dict[str, Any]:
    """Demo state 14 with the limits no demo state has: no share (no fill), a share rounded to
    none, one used up, a window with words and no number, one with neither (the screen's ``?``),
    a provider without windows."""
    windows = (
        QuotaWindow("5h", 0.0),
        QuotaWindow("7d", 100.0),
        QuotaWindow("week", 0.2, scope="Fable"),
        QuotaWindow("day", None, note="unlimited"),
        QuotaWindow("month", None),
    )
    quotas = (
        QuotaMetric("Claude", "official", windows=windows),
        QuotaMetric("Codex", "unavailable", detail="source unavailable"),
    )
    st = demo_state()
    snapshot = replace(st.snapshot, capacity=CapacitySummary(quotas))
    return feed.build(snapshot, now=st.now, period_seconds=60, zone=UTC, theme=theme)


def five_document(theme: str) -> dict[str, Any]:
    """Five windows in falling shares, the last used up: medium has room for three of them."""
    shares = {"a": 40.0, "b": 30.0, "c": 20.0, "d": 10.0, "e": 100.0}
    windows = tuple(QuotaWindow(label, share) for label, share in shares.items())
    st = demo_state()
    quotas = (QuotaMetric("Claude", "official", windows=windows),)
    snapshot = replace(st.snapshot, capacity=CapacitySummary(quotas))
    return feed.build(snapshot, now=st.now, period_seconds=60, zone=UTC, theme=theme)


def state_document(number: int, theme: str = "neon") -> dict[str, Any]:
    st = next(st for st in states.all_states() if st.number == number)
    return feed.build(st.snapshot, now=st.now, period_seconds=60, zone=UTC, theme=theme)


def demo_text() -> str:
    return json.dumps(demo_document(), indent=2, ensure_ascii=False) + "\n"


def documents() -> dict[str, dict[str, Any]]:
    """Every demo state in every theme, the edge, the five, ``waiting``, ``unavailable``."""
    docs: dict[str, dict[str, Any]] = {}
    for theme in palettes.THEMES:
        for st in states.all_states():
            docs[f"s{st.number:02d}-{theme}.json"] = feed.build(
                st.snapshot, now=st.now, period_seconds=60, zone=UTC, theme=theme
            )
        docs[f"edge-{theme}.json"] = edge_document(theme)
        docs[f"five-{theme}.json"] = five_document(theme)
        docs[f"waiting-{theme}.json"] = feed.waiting(period_seconds=60, theme=theme)
        docs[f"unavailable-{theme}.json"] = feed.unavailable(
            "screen not built: KeyError", period_seconds=60, theme=theme
        )
    return docs


def phone(name: str, family: str | None, *answers: dict[str, Any], **more: Any) -> dict[str, Any]:
    """A run of the stub: a widget of ``family`` with the URL as its parameter and the key in
    the Keychain, the HTTP ``answers`` in order, the phone's clock at ``SOME_DAY``; ``more``
    overrides any of it."""
    run = {
        "name": name,
        "family": family,
        "widget_parameter": URL,
        "keychain": {key_name(URL): KEY},
        "now": SOME_DAY,
    }
    return {**run, "answers": list(answers), **more}


def clock(doc: dict[str, Any], seconds: float = 60) -> str:
    """A phone's clock ``seconds`` after the document's moment (``SOME_DAY`` for none)."""
    at = doc["collected_at"]
    if at is None:
        return SOME_DAY
    return (datetime.fromisoformat(at) + timedelta(seconds=seconds)).isoformat()


def is_old(doc: dict[str, Any], minutes_later: float = 0) -> bool:
    """Whether a run whose clock starts a minute after the document's moment and moves
    ``minutes_later`` finds the document older than two periods."""
    return doc["collected_at"] is not None and 60 + minutes_later * 60 > 2 * doc["period_seconds"]


def ok(body: str) -> dict[str, Any]:
    return {"status": 200, "body": body}


# The feed's address answers with a redirect to another host: the widget never follows it.
REDIRECT = {"status": 302, "redirect": ELSEWHERE}
# A failure after a good document (cached, a minute old: not old by its period), and the reason
# the stale line names for it.
CACHED_FAILURES = [
    ("http-404", {"status": 404}, "HTTP 404"),
    ("offline", OFFLINE, "offline"),
    ("http-503", {"status": 503}, "HTTP 503"),
    ("redirect", REDIRECT, "HTTP 302"),
]
# The production period: a document is old past two of them, an hour.
LONG_PERIOD = 1800
LONG_FILE = "s14-neon-1800.json"


def _no_data_runs() -> list[tuple[dict[str, Any], str]]:
    runs = []
    for family in FAMILIES:
        runs.append((phone(f"no-data/http/{family}", family, {"status": 503}), "HTTP 503"))
        runs.append((phone(f"no-data/offline/{family}", family, OFFLINE), "offline"))
        runs.append((phone(f"no-data/redirect/{family}", family, REDIRECT), "HTTP 302"))
    return [
        *runs,
        (phone("no-data/no-key", "medium", keychain={}), "no key"),
        (phone("no-data/no-url", "medium", widget_parameter=None), "no feed URL"),
        (phone("no-data/plain-http", "medium", widget_parameter=PLAIN_URL), "not https"),
        (phone("no-data/not-json", "medium", ok("not-json.txt")), "bad JSON"),
        (phone("no-data/contract-2", "medium", ok("contract-2.json")), "contract 2"),
    ]


NO_DATA_RUNS = _no_data_runs()
APP_RUNS = [
    phone(
        "app/no-key",
        None,
        ok(DEMO_FILE),
        feed_url=URL,
        keychain={},
        alert_answers=[{"action": 0, "fields": [f" {NEW_KEY} "]}],
        now=clock(demo_document()),
    ),
    phone(
        "app/404",
        None,
        {"status": 404},
        ok(DEMO_FILE),
        feed_url=URL,
        alert_answers=[{"action": 0, "fields": [NEW_KEY]}],
        now=clock(demo_document()),
    ),
    phone(
        "app/cancelled",
        None,
        feed_url=URL,
        keychain={},
        alert_answers=[{"action": -1, "fields": [NEW_KEY]}],
    ),
    # No FEED_URL: a run in the app has no address to keep a key for.
    phone("app/no-url", None, keychain={}),
]


def run_stub(script: Path, folder: Path, runs: list[dict[str, Any]]) -> dict[str, Any]:
    (folder / "runs.json").write_text(json.dumps(runs), encoding="utf-8")
    done = subprocess.run(
        [node_path(), str(STUB), str(script), str(folder)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, f"the stub failed on node {NODE_VERSION}:\n{done.stderr}"
    return {report["name"]: report for report in json.loads(done.stdout)}


@pytest.fixture(scope="module")
def docs() -> dict[str, dict[str, Any]]:
    return documents()


@pytest.fixture(scope="module")
def reports(
    docs: dict[str, dict[str, Any]], tmp_path_factory: pytest.TempPathFactory
) -> dict[str, Any]:
    folder = tmp_path_factory.mktemp("scriptable")
    for name, doc in docs.items():
        (folder / name).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    (folder / "contract-2.json").write_text(
        json.dumps({**docs[DEMO_FILE], "contract": 2}), encoding="utf-8"
    )
    (folder / "not-json.txt").write_text("<html>502 Bad Gateway</html>", encoding="utf-8")
    (folder / LONG_FILE).write_text(json.dumps(long_document()), encoding="utf-8")
    for name, period in ODD_PERIODS.items():
        (folder / f"period-{name}.json").write_text(odd_period_text(period), encoding="utf-8")
    runs = APP_RUNS + _cached_runs() + _old_runs()
    runs += [_two_widgets_run(), _query_and_case_run(), _long_fresh_run(), _long_late_run()]
    runs += [_long_old_run(), _colliding_run(), *_ahead_runs(), *_odd_period_runs()]
    drawn = [run for run, _ in NO_DATA_RUNS]
    for family in FAMILIES:
        for name, doc in docs.items():
            drawn.append(phone(f"fresh/{family}/{name}", family, ok(name), now=clock(doc)))
            drawn.append(
                phone(
                    f"stale/{family}/{name}",
                    family,
                    ok(name),
                    OFFLINE,
                    times=2,
                    minutes_between=STALE_MINUTES,
                    now=clock(doc),
                )
            )
    # The same phones on Android (ScriptWidget): the test of the card compares the two.
    android = [{**run, "name": f"android/{run['name']}", "system": "Android"} for run in drawn]
    return run_stub(SCRIPT, folder, runs + drawn + android)


def long_document() -> dict[str, Any]:
    """Demo state 14 in ``neon`` at the production period, ``LONG_PERIOD``."""
    st = demo_state()
    return feed.build(
        st.snapshot, now=st.now, period_seconds=LONG_PERIOD, zone=UTC, theme=DEMO_THEME
    )


def _cached_runs() -> list[dict[str, Any]]:
    """A good document, then a failure a minute later: the cache drawn stale with the reason."""
    now = clock(demo_document())
    return [
        phone(
            f"cached/{name}", "medium", ok(DEMO_FILE), answer, times=2, minutes_between=1, now=now
        )
        for name, answer, _ in CACHED_FAILURES
    ]


def _old_runs() -> list[dict[str, Any]]:
    """A good answer whose data is two periods old to the second (not stale) or a second more
    (stale), at the tests' period and the production one; ``waiting`` years later."""
    demo, long = demo_document(), long_document()
    runs = [phone("old/waiting", "medium", ok(f"waiting-{DEMO_THEME}.json"), now="2031-01-01")]
    for family in FAMILIES:
        for tag, name, doc in (("60", DEMO_FILE, demo), ("1800", LONG_FILE, long)):
            limit = 2 * doc["period_seconds"]
            runs.append(phone(f"old/{family}/{tag}/at", family, ok(name), now=clock(doc, limit)))
            runs.append(
                phone(f"old/{family}/{tag}/past", family, ok(name), now=clock(doc, limit + 1))
            )
    return runs


# Codex C1 on one phone (one Keychain, one Library): widget A's feed answers; widget B's address
# has no key of its own; in the app B is given another key, which its feed refuses twice (404);
# B refused and offline; A again, with its own key; B's own document; both offline.
WIDGET_A = {"family": "medium", "widget_parameter": URL}
WIDGET_B = {"family": "medium", "widget_parameter": URL_B}
APP_B = {"family": None, "feed_url": URL_B}
B_FILE = f"five-{DEMO_THEME}.json"
TWO_WIDGETS: list[tuple[dict[str, Any], list[dict[str, Any]]]] = [
    (WIDGET_A, [ok(DEMO_FILE)]),
    (WIDGET_B, []),
    (APP_B, [{"status": 404}, {"status": 404}]),
    (WIDGET_B, [{"status": 404}]),
    (WIDGET_B, [OFFLINE]),
    (WIDGET_A, [ok(DEMO_FILE)]),
    (WIDGET_B, [ok(B_FILE)]),
    (WIDGET_A, [OFFLINE]),
    (WIDGET_B, [OFFLINE]),
]
# The address of ``URL`` written with a query, a fragment and the host in capitals.
URL_DRESSED = "https://FEED.example/dashboard-feed?v=2#top"


def _two_widgets_run() -> dict[str, Any]:
    answers = [answer for _, planned in TWO_WIDGETS for answer in planned]
    return phone(
        "address/two-widgets",
        "medium",
        *answers,
        steps=[step for step, _ in TWO_WIDGETS],
        alert_answers=[{"action": 0, "fields": [KEY_B]}] * 2,
        minutes_between=1,
        now=clock(demo_document()),
    )


# Codex round 2 on one phone: A's feed answers; the colliding address's widget has no key of its
# own; in the app it is given its own key and its feed answers with its own document; A offline.
WIDGET_COLLIDING = {"family": "medium", "widget_parameter": URL_COLLIDING}
APP_COLLIDING = {"family": None, "feed_url": URL_COLLIDING}
COLLIDING: list[tuple[dict[str, Any], list[dict[str, Any]]]] = [
    (WIDGET_A, [ok(DEMO_FILE)]),
    (WIDGET_COLLIDING, []),
    (APP_COLLIDING, [ok(B_FILE)]),
    (WIDGET_A, [OFFLINE]),
]


def _colliding_run() -> dict[str, Any]:
    return phone(
        "address/colliding",
        "medium",
        *[answer for _, planned in COLLIDING for answer in planned],
        steps=[step for step, _ in COLLIDING],
        alert_answers=[{"action": 0, "fields": [KEY_B]}],
        minutes_between=1,
        now=clock(demo_document()),
    )


def _query_and_case_run() -> dict[str, Any]:
    return phone(
        "address/query-and-case",
        "medium",
        ok(DEMO_FILE),
        widget_parameter=URL_DRESSED,
        now=clock(demo_document()),
    )


def _long_fresh_run() -> dict[str, Any]:
    """A minute after the data at the production period: old in 59 minutes."""
    return phone("refresh/long", "medium", ok(LONG_FILE), now=clock(long_document()))


def _long_late_run() -> dict[str, Any]:
    """Three minutes after the next document was due, the feed still serving this one."""
    late = long_document()["period_seconds"] + FEED_LAG_MS / 1000 + 180
    return phone("refresh/late", "medium", ok(LONG_FILE), now=clock(long_document(), late))


def _ahead_runs() -> list[dict[str, Any]]:
    """The phone's clock 3 minutes and an hour behind the server's: the data's moment ahead."""
    return [
        phone(f"refresh/ahead-{s}", "medium", ok(LONG_FILE), now=clock(long_document(), -s))
        for s in (180, 3600)
    ]


# A period too long for a date (1e13 s) and one JSON reads as Infinity.
ODD_PERIODS = {"huge": "1e13", "infinite": "1e309"}


def odd_period_text(period: str) -> str:
    """The long document with ``period`` written as it is, as a feed could send it."""
    text = json.dumps({**long_document(), "period_seconds": 12345.5})
    return text.replace('"period_seconds": 12345.5', f'"period_seconds": {period}')


def _odd_period_runs() -> list[dict[str, Any]]:
    at = clock(long_document())
    return [phone(f"refresh/{n}", "medium", ok(f"period-{n}.json"), now=at) for n in ODD_PERIODS]


def _long_old_run() -> dict[str, Any]:
    """A minute after the data turned old, the feed still serving it."""
    old = 2 * long_document()["period_seconds"] + 60
    return phone("refresh/old", "medium", ok(LONG_FILE), now=clock(long_document(), old))


def last(report: dict[str, Any]) -> dict[str, Any]:
    invocation: dict[str, Any] = report["invocations"][-1]
    return invocation


def header(doc: dict[str, Any], old: bool = False) -> str:
    """The top line: the mark (``MUTED_MARK`` for a document older than two periods) and the
    headline."""
    return f"{MUTED_MARK if old else doc['mark']} {doc['headline']}"


def sent(report: dict[str, Any]) -> list[tuple[str, dict[str, str]]]:
    """The requests of a run, or of one invocation of it: the URL and the headers."""
    return [(request["url"], request["headers"]) for request in report["requests"]]


def refresh_after(doc: dict[str, Any] | None, started_ms: int) -> int:
    """The moment the script asks the phone for its next run: when the feed's next document is
    due (a period and FEED_LAG_MS after this one's moment), five minutes on when that is past;
    Codex C3: the first millisecond the document is older than two periods when that is sooner
    and still ahead."""
    soon = started_ms + REFRESH_MS
    if doc is None or doc["collected_at"] is None:
        return soon
    at = int(datetime.fromisoformat(doc["collected_at"]).timestamp() * 1000)
    period = doc["period_seconds"] * 1000
    due = min(at, started_ms) + period + FEED_LAG_MS
    after = due if due > started_ms else soon
    old = at + 2 * period + 1
    return old if started_ms < old < after else after


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


class Row(NamedTuple):
    """A row of limits: its name, its window (``None`` for a provider's words), the value at
    the right (the share, ``⚠`` first on a problem, the words, or the screen's ``?`` for a window
    with neither), its level and its share."""

    name: str
    window: dict[str, Any] | None
    value: str
    level: int
    used: int | None


def rows(doc: dict[str, Any]) -> list[Row]:
    """The rows of limits in the document's order."""
    out: list[Row] = []
    for limit in doc["limits"]:
        if not limit["windows"]:
            words = limit["state"] or ""
            level = 1 if words.startswith("⚠") else 0
            out.append(Row(limit["provider"], None, words, level, None))
        for window in limit["windows"]:
            name = f"{limit['provider']} {window['scope'] or window['label']}"
            used, level = window["used_percent"], window["level"]
            value = (window["note"] or "?") if used is None else f"{'⚠ ' if level else ''}{used}%"
            out.append(Row(name, window, value, level, used))
    return out


def loudest(every: list[Row], room: int) -> list[Row]:
    """Ruling R8: the ``room`` loudest rows (level, then share with none last, then order), in
    the document's order."""

    def loudness(index: int) -> tuple[int, int, int]:
        row = every[index]
        return (-row.level, -(row.used if row.used is not None else -1), index)

    return [every[i] for i in sorted(sorted(range(len(every)), key=loudness)[:room])]


def shown_rows(doc: dict[str, Any], family: str) -> tuple[list[Row], int]:
    """The rows a size draws and how many it leaves out (``+N more``; the small widget has no
    such line)."""
    every = rows(doc)
    room = ROWS[family]
    if len(every) <= room:
        return every, 0
    if family == "small":
        return loudest(every, room), 0
    return loudest(every, room - 1), len(every) - room + 1


def bars(node: dict[str, Any]) -> list[dict[str, Any]]:
    """The bars of a drawn widget in order: a stack of a fixed width and height with a colour,
    the track, holding the fill (a stack with a gradient) or nothing for no share."""
    found: list[dict[str, Any]] = []
    if node["type"] == "stack" and node["size"] and min(node["size"]) > 0 and node["background"]:
        fills = [child for child in node["children"] if child["type"] == "stack"]
        fill = fills[0] if fills else None
        found.append(
            {
                "track": node["size"],
                "color": node["background"],
                "fills": len(fills),
                "fill": fill["size"] if fill else None,
                "colors": fill["gradient"]["colors"] if fill and fill["gradient"] else None,
            }
        )
        return found
    for child in node.get("children", []):
        found.extend(bars(child))
    return found


def stale_line(node: dict[str, Any]) -> list[dict[str, Any]]:
    """The elements of the line of ``⚠ stale`` (none without it): the mark, the reason of a
    failed request, how long ago the cached document came."""
    children = node.get("children", [])
    if any(child["type"] == "text" and child["text"] == STALE for child in children):
        return [child for child in children if child["type"] in ("text", "date")]
    return [element for child in children for element in stale_line(child)]


def stale_dates(node: dict[str, Any]) -> list[dict[str, Any]]:
    """The dates on the line of ``⚠ stale``: how long ago the cached document came."""
    return [element for element in stale_line(node) if element["type"] == "date"]


def stale_texts(node: dict[str, Any]) -> list[str]:
    """The words on the line of ``⚠ stale``: the mark and the reason of a failed request."""
    return [element["text"] for element in stale_line(node) if element["type"] == "text"]


def bar_colours(window: dict[str, Any], colors: dict[str, str]) -> list[str]:
    if window["level"] >= 2:
        return [colors["crit"], colors["crit"]]
    if window["level"] == 1:
        return [colors["warn"], colors["warn"]]
    return [colors["bar"], colors["bar2"]]


def bar_problems(doc: dict[str, Any], family: str, widget: dict[str, Any]) -> list[str]:
    colors = doc["theme"]["colors"]
    shown, _ = shown_rows(doc, family)
    windows = [
        r.window for r in shown if r.window is not None and r.window["used_percent"] is not None
    ]
    drawn = bars(widget)
    if len(drawn) != len(windows):
        return [f"{len(drawn)} bars for {len(windows)} windows with a number"]
    problems = []
    for window, bar in zip(windows, drawn, strict=True):
        width, height = bar["track"]
        share = width * min(max(window["used_percent"], 0), 100) / 100
        fill = bar["fill"]
        if share < 0.5:
            if fill is not None:
                problems.append(f"{window['label']}: a fill for no share")
            continue
        if bar["fills"] != 1 or fill is None or abs(fill[0] - share) > 1 or fill[1] != height:
            problems.append(f"{window['label']}: fill {fill} in track {bar['track']} for {share}")
        if colors and bar["colors"] != bar_colours(window, colors):
            problems.append(f"{window['label']}: bar colours {bar['colors']}")
        if colors and bar["color"] != colors["trk"]:
            problems.append(f"{window['label']}: track {bar['color']}")
        if not colors and len(bar["colors"] or []) != 2:
            problems.append(f"{window['label']}: bar colours {bar['colors']}")
    return problems


def hermes_line(doc: dict[str, Any]) -> str | None:
    hermes = doc["hermes"]
    if hermes is None or not (hermes["running"] or hermes["latest"]):
        return None
    line = f"🤖 Hermes {hermes['running']}" if hermes["running"] else "🤖 Hermes"
    behind = hermes["behind"]
    if behind is not None and behind > 0 and hermes["latest"]:
        return f"{line} → {hermes['latest']}"  # as the Telegram screen words it
    return f"{line} ✓" if behind == 0 and hermes["running"] else line


def cron_line(doc: dict[str, Any], paused: bool = False) -> str | None:
    """The footer's cron words; ``paused`` (large) counts the paused jobs too."""
    cron = doc["cron"]
    if cron is None:
        return None
    if cron["state"] in CRON_WORDS:
        return f"Cron {CRON_WORDS[cron['state']]}"
    parts = [f"Cron {cron['active'] or 0} active"]
    if paused and (cron["paused"] or 0) > 0:
        parts.append(f"{cron['paused']} paused")
    if cron["failing"]:
        parts.append(f"{cron['failing']} failing")
    return " · ".join(parts)


def reset_words(moment: str | None, now_ms: int) -> str:
    """A window's time to its reset from the phone's clock, worded as the screen words it
    (``render._duration_words``); ``""`` without a reset."""
    at = parse_timestamp(moment) if moment else None
    if at is None:
        return ""
    minutes = max(0, math.ceil((at.timestamp() * 1000 - now_ms) / 60_000))
    return render._duration_words(minutes)


def large_problems(doc: dict[str, Any], run: dict[str, Any]) -> list[str]:
    """What the large widget draws beyond medium: the screen's lines of what works and what was
    not checked (from the text), and each shown window's time to its reset."""
    texts, lines = run["texts"], doc["text"].split("\n")
    screen = [next((line for line in lines if line.startswith(s)), None) for s in SCREEN_LINES]
    problems = [f"no screen line {line!r}" for line in screen if line and line not in texts]
    shown, _ = shown_rows(doc, "large")
    numbered = [r.window for r in shown if r.window and r.window["used_percent"] is not None]
    resets = [reset_words(w["resets_at"], run["started_ms"]) for w in numbered]
    problems += [f"no reset {words!r}" for words in resets if words and words not in texts]
    spacious = roomy(doc, STALE in texts)
    if spacious:
        problems += [f"no title {title!r}" for title in LARGE_TITLES if title not in texts]
    else:
        problems += [f"title {title!r} drawn" for title in LARGE_TITLES if title in texts]
    if (ATTENTION_TITLE in texts) != (spacious and bool(doc["attention"])):
        problems.append(f"attention title drawn: {ATTENTION_TITLE in texts}")
    words = [r.value for r in shown if r.window is None or r.window["used_percent"] is None]
    problems += [f"words {text!r} in a column" for text in words if in_column(run["widget"], text)]
    return problems


def roomy(doc: dict[str, Any], stale: bool = False) -> bool:
    """Large with ``ROOMY_LINES`` lines of notes, screen, rows and the stale line or fewer: the
    blocks' titles (the limits' always, the attention's when there are notes) and bigger type."""
    lines = doc["text"].split("\n")
    screen = [s for s in SCREEN_LINES if any(line.startswith(s) for line in lines)]
    notes = doc["attention"][: ATTENTION["large"]]
    shown = min(len(rows(doc)), ROWS["large"])
    return len(notes) + len(screen) + shown + int(stale) <= ROOMY_LINES


def in_column(node: dict[str, Any], text: str, bounded: bool = False) -> bool:
    """Whether ``text`` is drawn anywhere inside a stack of a fixed width (a column of large's
    rows, or a stack within one), where words longer than a share are cut; every match counts."""
    size = node.get("size")
    bounded = bounded or bool(node["type"] == "stack" and size and size[0] > 0)
    for child in node.get("children", []):
        if child["type"] == "text":
            if child["text"] == text and bounded:
                return True
        elif in_column(child, text, bounded):
            return True
    return False


# The large widget of a 6.1" iPhone (338 by 354 points) less the script's padding (14 and 12 a
# side), and how the budget counts: a line as 1.2 of its type (the system font's line is about
# 1.19 of it), a flexible spacer as 8, the default spacing of iOS's stacks, so at least that.
LARGE_INSIDE = (310, 330)
LINE_HEIGHT = 1.2
FLEXIBLE = 8


def type_size(node: dict[str, Any]) -> float:
    match = re.search(r"\(([\d.]+)\)", node["font"] or "")
    assert match, f"a text without a size of type: {node}"
    return float(match.group(1))


def height(node: dict[str, Any], across: bool = False, line: float = LINE_HEIGHT) -> float:
    """The height ``node`` takes by the budget; ``across``: in a horizontal stack, where a spacer
    takes width, not height; ``line``: a line's height in its type (Android's is taller)."""
    if node["type"] in ("text", "date"):
        return line * type_size(node)
    if node["type"] == "spacer":
        return 0 if across else (FLEXIBLE if node["length"] is None else node["length"])
    size = node.get("size")
    if size and size[1] > 0:
        return size[1]
    children = node["children"]
    if node["type"] == "stack" and node["layout"] == "h":
        return max((height(child, True, line) for child in children), default=0)
    gaps = (node["spacing"] or 0) * max(len(children) - 1, 0)
    return sum(height(child, False, line) for child in children) + gaps


def row_width(row: dict[str, Any]) -> float | None:
    """The width of a row of fixed parts (stacks of a fixed width, spacers) with its gaps;
    ``None`` for a row with a part of no fixed width (a text that takes what is left)."""
    parts = []
    for child in row["children"]:
        if child["type"] == "spacer":
            parts.append(FLEXIBLE if child["length"] is None else child["length"])
        elif child["type"] == "stack" and child["size"] and child["size"][0] > 0:
            parts.append(child["size"][0])
        else:
            return None
    return sum(parts) + (row["spacing"] or 0) * max(len(parts) - 1, 0)


def drawn_problems(
    doc: dict[str, Any], family: str, report: dict[str, Any], old: bool = False
) -> list[str]:
    """What is wrong with the widget the last run of ``report`` drew for ``doc``; ``old``: the
    document is older than two periods by the phone's clock, so stale with its mark muted."""
    run = last(report)
    texts, widget = run["texts"], run["widget"]
    problems = [f"error: {error}" for error in report["errors"]]
    if run["set_widget"] != 1 or run["presented"] or widget is None:
        return [*problems, f"set_widget {run['set_widget']}, presented {run['presented']}"]
    colors = doc["theme"]["colors"]
    if widget["background"] != (colors["bg"] if colors else SYSTEM_BG):
        problems.append(f"background {widget['background']}")
    if header(doc, old) not in texts:
        problems.append(f"no {header(doc, old)!r}")
    if old and (STALE not in texts or any("🟢" in text for text in texts)):
        problems.append(f"old data not marked stale, or green: {texts}")
    room = ATTENTION[family]
    problems += [f"no attention {line!r}" for line in doc["attention"][:room] if line not in texts]
    problems += [f"attention {line!r} drawn" for line in doc["attention"][room:] if line in texts]
    problems += bar_problems(doc, family, widget)
    shown, more = shown_rows(doc, family)
    drawn_rows = [text for row in shown for text in (row.name, row.value)]
    problems += [f"no row text {text!r}" for text in drawn_rows if text not in texts]
    names = {row.name for row in rows(doc)}
    if [text for text in texts if text in names] != [row.name for row in shown]:
        problems.append(f"rows {[t for t in texts if t in names]}, want {[r.name for r in shown]}")
    if more and f"+{more} more" not in texts:
        problems.append(f"no '+{more} more'")
    footer = [hermes_line(doc), cron_line(doc, family == "large")] if family != "small" else []
    problems += [f"no {line!r}" for line in footer if line is not None and line not in texts]
    if family == "large":
        problems += large_problems(doc, run)
    at = doc["collected_at"]
    beside = stale_dates(widget)
    dates = [(date["date_ms"], date["style"]) for date in run["dates"] if date not in beside]
    want = [(int(datetime.fromisoformat(at).timestamp() * 1000), "relative")] if at else []
    if dates != want:
        problems.append(f"dates {dates}, want {want}")
    want_refresh = refresh_after(doc, run["started_ms"])
    if widget["refresh_after_ms"] != want_refresh:
        problems.append(f"refresh at {widget['refresh_after_ms']}, want {want_refresh}")
    problems += [
        f"secret drawn in {text!r}" for text in texts if KEY in text or "feed.example" in text
    ]
    return problems


def stale_problems(
    report: dict[str, Any], reason: str, minutes: float = STALE_MINUTES
) -> list[str]:
    """``⚠ stale`` with the failure's ``reason`` (never the URL) beside the moment the cache
    was written (the first run, ``minutes`` before the last on the stub's clock), in the relative
    style iOS keeps current."""
    first, drawn = report["invocations"][0], last(report)
    widget = drawn["widget"] or {}
    beside = [(date["date_ms"], date["style"]) for date in stale_dates(widget)]
    written = first["started_ms"]
    if drawn["started_ms"] - written != minutes * 60_000:
        return [f"the clock moved {drawn['started_ms'] - written} ms, not {minutes} minutes"]
    problems = [] if stale_texts(widget) == [STALE, reason] else [f"stale {stale_texts(widget)}"]
    if beside != [(written, "relative")]:
        problems.append(f"stale mark {beside} in {drawn['texts']}")
    return problems


def cache_problems(doc: dict[str, Any], report: dict[str, Any]) -> list[str]:
    """The cache: one file of the app's own, named by the address, holding the address's
    digest and the document and nothing more."""
    files = report["files"]
    if len(files) != 1 or not next(iter(files)).endswith(f"/{cache_name(URL)}"):
        return [f"files {list(files)}"]
    content = next(iter(files.values()))
    want = {"address": digest(URL), "doc": doc}
    problems = [] if json.loads(content) == want else ["the cache is not the address's document"]
    if KEY in content or "feed.example" in content:
        problems.append("the key or the URL in the cache")
    return problems


def failed(problems: list[str]) -> str:
    return f"{len(problems)} problems:\n" + "\n".join(problems[:25])


def test_the_demo_feed_is_the_document_of_state_14_in_neon() -> None:
    actual = DEMO.read_text(encoding="utf-8") if DEMO.is_file() else None
    assert actual == demo_text(), f"widgets/demo-feed.json is out of date: {WRITE_DEMO}"


@pytest.mark.parametrize("version", [NODE_VERSION])
def test_node_runs_the_stub(version: str) -> None:
    """The test's id names the Node that runs the stub; it needs 18 or later."""
    node_path()
    match = re.fullmatch(r"v(\d+)\.\d+\.\d+", version)
    assert match is not None and int(match.group(1)) >= 18, version


@pytest.mark.parametrize("family", FAMILIES)
def test_every_document_is_drawn_in_every_size(
    reports: dict[str, Any], docs: dict[str, dict[str, Any]], family: str
) -> None:
    problems = []
    for name, doc in docs.items():
        report = reports[f"fresh/{family}/{name}"]
        found = drawn_problems(doc, family, report) + cache_problems(doc, report)
        if sent(report) != [(URL, bearer(KEY))]:
            found.append(f"requests {sent(report)}")
        if STALE in last(report)["texts"]:
            found.append("a fresh document marked stale")
        problems += [f"{name}: {problem}" for problem in found]
    assert not problems, failed(problems)


THEME_BACKGROUND = 'const BACKGROUND = "theme";'


def test_a_clear_background_is_clear_in_every_size_over_any_theme(
    docs: dict[str, dict[str, Any]], tmp_path: Path
) -> None:
    """``BACKGROUND = "clear"``: no colour of the script's, a theme's own included, so iOS 26
    draws its glass under the widget (tried on a phone 17.12)."""
    source = SCRIPT.read_text(encoding="utf-8")
    assert source.count(THEME_BACKGROUND) == 1, "the script no longer sets BACKGROUND in one line"
    script = tmp_path / "clear.js"
    clear = source.replace(THEME_BACKGROUND, 'const BACKGROUND = "clear";')
    script.write_text(clear, encoding="utf-8")
    doc = docs[DEMO_FILE]
    (tmp_path / DEMO_FILE).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    runs = [phone(f"clear/{f}", f, ok(DEMO_FILE), now=clock(doc)) for f in FAMILIES]
    got = run_stub(script, tmp_path, runs)
    backgrounds = {f: last(got[f"clear/{f}"])["widget"]["background"] for f in FAMILIES}
    assert backgrounds == dict.fromkeys(FAMILIES, "#00000000")


CLEAR = "#00000000"
CARD_RADIUS = 20  # the card that holds the lines on Android (ScriptWidget)
SHADE = "59"  # its opacity there, 0.35: picked by eye on a home screen (21.12)
NO_PADDING = [0, 0, 0, 0]
FLEX = {"type": "spacer", "length": None}
GAP = {"type": "gap"}  # what a stack's spacing puts between two of its children
MAX_SLOTS = 10  # RemoteViews' children of a column; ScriptWidget nests the slots past the ninth
# Inside the card of the three rows of a Xiaomi's home screen (21.12): a widget of 343 by 283 dp
# less the card's padding (14 and 12 a side); a line there is about 1.37 of its type (10.2 sp
# took 14 dp).
ANDROID_INSIDE = (315, 259)
ANDROID_LINE = 1.37
# A character's width in ems on that Xiaomi (MiSans), from its widget 21.12: "⚠ 100%" in bold at
# 10.2 took 40 dp, "Claude week" at 10.2 took 58.
EM = {"bold": 0.66, "regular": 0.53}


def text_width(node: dict[str, Any]) -> float:
    """About how wide a text is drawn on that Xiaomi, in dp."""
    em = EM["bold"] if (node["font"] or "").startswith("bold") else EM["regular"]
    return len(node["text"]) * em * type_size(node)


def tree_nodes(node: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    """Every node of ``kind`` in a widget tree, ``node`` itself included."""
    found = [node] if node["type"] == kind else []
    for child in node.get("children", []):
        found += tree_nodes(child, kind)
    return found


def night(colour: str | None) -> str | None:
    """The dark one of a colour that follows the phone's theme (iOS's ``dynamic``), as Android
    always draws; any other colour as it is."""
    if colour and colour.startswith("dynamic("):
        return colour[len("dynamic(") : -1].split(",")[1]
    return colour


def bare(node: dict[str, Any], dark: bool = False) -> dict[str, Any]:
    """The tree without the texts' ``minimumScaleFactor``: what iOS and Android draw alike;
    ``dark``: its colours as Android draws them."""
    kept = {key: value for key, value in node.items() if key != "scale"}
    if dark and "color" in kept:
        kept["color"] = night(kept["color"])
    if "children" in node:
        kept["children"] = [bare(child, dark) for child in node["children"]]
    return kept


def marks(node: dict[str, Any], fonts: bool = True, dark: bool = False) -> list[tuple[Any, ...]]:
    """The texts and dates of a tree in its order, each with its colour (``dark``: as Android
    draws it) and font."""
    if node["type"] in ("text", "date"):
        mark = (
            node.get("text", node.get("date_ms")),
            night(node["color"]) if dark else node["color"],
        )
        return [(*mark, node["font"]) if fonts else mark]
    return [mark for child in node.get("children", []) for mark in marks(child, fonts, dark)]


def shaded(ios_background: str) -> str:
    """Android's card under what iOS draws opaque: black for the system's grey, a theme's own
    colour, at SHADE."""
    return f"#000000{SHADE}" if ios_background == SYSTEM_BG else f"{ios_background}{SHADE}"


def slots(stack: dict[str, Any]) -> list[dict[str, Any]]:
    """A stack's children with the gaps its spacing puts between them, as ScriptWidget lays
    them out in one row or column."""
    out: list[dict[str, Any]] = []
    for child in stack["children"]:
        out += [GAP, child] if out and stack["spacing"] else [child]
    return out


def weight_trap(column: list[dict[str, Any]]) -> bool:
    """Whether ScriptWidget's column of these slots shares its free height between a flexible
    spacer and the inner column it nests the slots past the ninth in that holds one too (Glance's
    weights): the inner column's lines are then cut short, as large's limits were (21.12)."""
    if len(column) <= MAX_SLOTS:
        return False
    direct, rest = column[: MAX_SLOTS - 1], column[MAX_SLOTS - 1 :]
    return (FLEX in direct and FLEX in rest) or weight_trap(rest)


def is_fill(nodes: list[dict[str, Any]]) -> bool:
    """The end of "No data"'s card on Android: a row holding only a flexible spacer (it takes the
    card across the widget), then a flexible spacer (down to the widget's foot)."""
    if len(nodes) != 2:
        return False
    row, spacer = nodes
    return row["type"] == "stack" and row["children"] == [FLEX] and spacer == FLEX


def fit_problems(card: dict[str, Any]) -> list[str]:
    """One flexible spacer, above the foot (the footer's line, the moment) or last without one;
    a share and a reset within their columns (a text never shrinks on Android); rows of fixed
    parts within ANDROID_INSIDE's width."""
    children, found = card["children"], []
    flexible = [i for i, child in enumerate(children) if child == FLEX]
    if len(flexible) != 1 or flexible[0] < len(children) - 2:
        found.append(f"flexible spacers at {flexible}, not one above the foot")
    cells = [c for c in tree_nodes(card, "stack") if c["size"] and c["children"][:1] == [FLEX]]
    for cell in cells:
        for text in tree_nodes(cell, "text"):
            if text_width(text) > cell["size"][0]:
                found.append(f"{text['text']!r} runs past its {cell['size'][0]}-dp column")
    widths = [row_width(child) for child in children if child["type"] == "stack"]
    found += [f"a row of {w} dp" for w in widths if w and w > ANDROID_INSIDE[0]]
    return found


def card_problems(name: str, reports: dict[str, Any]) -> list[str]:
    """How the Android widget of run ``name`` differs from its iOS one beyond the card
    (``[]``: it does not); medium and large draw large's texts in their own type."""
    ios, android = last(reports[name])["widget"], last(reports[f"android/{name}"])["widget"]
    if (android["background"], android["padding"]) != (CLEAR, NO_PADDING):
        return [f"the widget has {android['background']} and padding {android['padding']}"]
    if len(android["children"]) != 1:
        return ["not one card"]
    card = android["children"][0]
    keys = ("type", "layout", "radius", "border", "background", "padding")
    own = [card[key] for key in keys]
    want = ["stack", "v", CARD_RADIUS, None, shaded(ios["background"]), ios["padding"]]
    found = [] if own == want else [f"the card is {own}, not {want}"]
    if "dynamic(" in json.dumps(android):
        found.append("a colour that follows the phone's theme: Android's are the dark ones")
    if any(stack["border"] for stack in tree_nodes(android, "stack")):
        found.append("a border: ScriptWidget draws a bordered stack's lines in no height")
    if weight_trap(slots(card)):
        found.append("a flexible spacer shares the height with an inner column of lines")
    if {date["style"] for date in tree_nodes(card, "date")} - {"time"}:
        found.append("an age: ScriptWidget writes it down when it draws, not its time")
    scales = [n["scale"] for kind in ("text", "date") for n in tree_nodes(card, kind)]
    if any(scale is not None for scale in scales):
        found.append(f"a text may shrink: {sorted(set(map(str, scales)))}")
    if name.startswith("no-data/"):
        lines = [bare(child) for child in card["children"]]
        if not is_fill(lines[-2:]) or lines[:-2] != [bare(c, dark=True) for c in ios["children"]]:
            found.append("not iOS's lines and a row and a spacer that stretch the card")
        return found
    if "/small/" in name:
        same = marks(card) == marks(ios, dark=True)
    else:
        large = last(reports[name.replace("/medium/", "/large/")])["widget"]
        same = marks(card, fonts=False) == marks(large, fonts=False, dark=True)
    found += bar_problems_android(card, ios if "/small/" in name else large)
    return found + fit_problems(card) + ([] if same else ["not the texts of iOS"])


def bar_problems_android(card: dict[str, Any], ios: dict[str, Any]) -> list[str]:
    """Android's bars against iOS's: as many, each fill the same share of its track (to a dp of
    the narrower), the same colours in their dark ones, one fill at the track's height."""
    mine, theirs = bars(card), bars(ios)
    if len(mine) != len(theirs):
        return [f"{len(mine)} bars, iOS {len(theirs)}"]
    found = []
    for bar, them in zip(mine, theirs, strict=True):
        share = [b["fill"][0] / b["track"][0] if b["fill"] else 0.0 for b in (bar, them)]
        if abs(share[0] - share[1]) > 1 / min(bar["track"][0], them["track"][0]):
            found.append(f"a bar filled {share[0]:.2f}, iOS {share[1]:.2f}")
        if bar["fill"] and (bar["fills"] != 1 or bar["fill"][1] != bar["track"][1]):
            found.append(f"a fill {bar['fill']} in a track {bar['track']}")
        dark = [night(c) for c in them["colors"] or []] or None
        if (bar["colors"], bar["color"]) != (dark, night(them["color"])):
            found.append(f"bar colours {bar['colors']} on {bar['color']}, want {dark}")
    return found


def test_android_draws_in_a_black_card_with_rounded_corners(reports: dict[str, Any]) -> None:
    """ScriptWidget (Android; tried on a Xiaomi with HyperOS 21.12) draws a widget square: there
    the lines go in a card with rounded corners and the background at 0.35, black for the
    system's grey, with no border (ScriptWidget's greyed the card and drew its lines in no
    height, 21.12), over a widget of no colour and no padding, in the dark colours whatever the
    phone's theme, for every document in every size, fresh, from a stale cache and with no
    data. A text never shrinks there (ScriptWidget draws a text that may shrink as a
    picture of its own width, and the age stuck to the headline). "No data" draws iOS's lines,
    small iOS's texts; medium (three rows of a home screen: large starts at 300 dp) and large draw
    large's texts, as the Telegram screen. One flexible spacer, above the foot: no column shares
    its height between a flexible spacer and lines it nests, as large's limits were cut (21.12)."""
    names = [n for n in reports if n.startswith(("fresh/", "stale/", "no-data/"))]
    problems = [f"{name}: {problem}" for name in names for problem in card_problems(name, reports)]
    assert names and not problems, failed(problems)
    ios = [n for n in tree_nodes(last(reports[names[0]])["widget"], "text")]
    assert ios and all(n["scale"] == 0.75 for n in ios), "an iOS text that may not shrink"


def test_android_fits_three_rows_fresh_and_stale_roomy_and_full(
    docs: dict[str, dict[str, Any]], tmp_path: Path
) -> None:
    """Android's one widget, three rows of a Xiaomi's home screen (medium): every mix of notes
    (0-3), screen lines (0-2) and windows (0-9), fresh and from the cache with ``⚠ stale``, all
    of large's lines within ANDROID_INSIDE by Android's taller line, the footer one line."""
    cases, runs = {}, []
    for notes in range(4):
        for screen in range(3):
            for windows in range(10):
                name = f"n{notes}-s{screen}-w{windows}"
                doc = large_doc(docs[DEMO_FILE], notes, screen, windows)
                (tmp_path / name).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
                cases[name] = doc
                at, android = clock(doc), {"system": "Android"}
                runs.append(phone(f"fresh/{name}", "medium", ok(name), now=at, **android))
                stale = {"times": 2, "minutes_between": STALE_MINUTES, "now": at, **android}
                runs.append(phone(f"stale/{name}", "medium", ok(name), OFFLINE, **stale))
    got, problems = run_stub(SCRIPT, tmp_path, runs), []
    for run_name, report in got.items():
        doc, run = cases[run_name.partition("/")[2]], last(report)
        card = run["widget"]["children"][0]
        found = [f"error: {error}" for error in report["errors"]] + fit_problems(card)
        if height(card, line=ANDROID_LINE) > ANDROID_INSIDE[1]:
            found.append(f"height {height(card, line=ANDROID_LINE):.1f} > {ANDROID_INSIDE[1]}")
        footer = [hermes_line(doc), cron_line(doc, paused=True)]
        if run["texts"][-2:] != footer:
            found.append(f"the footer {run['texts'][-2:]}, not {footer}")
        problems += [f"{run_name}: {problem}" for problem in found]
    assert not problems, failed(problems)
    assert "+3 more" in last(got["fresh/n3-s2-w9"])["texts"]


def test_a_number_background_is_the_themes_at_that_opacity(
    docs: dict[str, dict[str, Any]], tmp_path: Path
) -> None:
    """``BACKGROUND = 0.6``: the theme's background at that opacity, a theme's own colour and the
    system's grey for ``telegram`` (and "No data"), on iOS and in Android's card (black there);
    a number past 1 is opaque."""
    source = SCRIPT.read_text(encoding="utf-8")
    assert source.count(THEME_BACKGROUND) == 1, "the script no longer sets BACKGROUND in one line"
    for value, alpha in (("0.6", "99"), ("2", "")):
        script = tmp_path / f"background-{value}.js"
        script.write_text(
            source.replace(THEME_BACKGROUND, f"const BACKGROUND = {value};"), encoding="utf-8"
        )
        names = [DEMO_FILE, f"s{DEMO_STATE:02d}-telegram.json"]
        for name in names:
            (tmp_path / name).write_text(json.dumps(docs[name], ensure_ascii=False), "utf-8")
        runs = [
            phone(f"{system}/{name}", "medium", ok(name), now=clock(docs[name]), system=system)
            for system in ("iOS", "Android")
            for name in names
        ]
        runs += [phone(f"{s}/no-key", "medium", keychain={}, system=s) for s in ("iOS", "Android")]
        got = run_stub(script, tmp_path, runs)
        assert not [r["errors"] for r in got.values() if r["errors"]], value
        theme = docs[DEMO_FILE]["theme"]["colors"]["bg"]
        greys = {"iOS": f"dynamic(#ffffff{alpha},#1c1c1e{alpha})", "Android": f"#000000{alpha}"}
        for system, grey in greys.items():
            want = {DEMO_FILE: f"{theme}{alpha}", names[1]: grey, "no-key": grey}
            for name, colour in want.items():
                widget = last(got[f"{system}/{name}"])["widget"]
                drawn = widget if system == "iOS" else widget["children"][0]
                assert drawn["background"] == colour, (value, system, name)


OPEN_URL_LINE = 'const OPEN_URL = "";'


def test_a_tap_opens_open_url_and_without_one_runs_the_script(
    docs: dict[str, dict[str, Any]], tmp_path: Path
) -> None:
    """``OPEN_URL`` (the chat with the agent in Telegram): the widget's ``url``, which a tap
    opens in Scriptable and in ScriptWidget alike, with data and with none; empty, the widget
    has none and a tap runs the script."""
    source = SCRIPT.read_text(encoding="utf-8")
    assert source.count(OPEN_URL_LINE) == 1, "the script no longer sets OPEN_URL in one line"
    chat = "https://t.me/example_bot"
    (tmp_path / DEMO_FILE).write_text(json.dumps(docs[DEMO_FILE], ensure_ascii=False), "utf-8")
    for setting, url in ((f" {chat} ", chat), ("", None)):
        script = tmp_path / f"open-{url is not None}.js"
        line = f"const OPEN_URL = {json.dumps(setting)};"
        script.write_text(source.replace(OPEN_URL_LINE, line), encoding="utf-8")
        runs = []
        for system in ("iOS", "Android"):
            at = clock(docs[DEMO_FILE])
            runs.append(phone(f"{system}/data", "medium", ok(DEMO_FILE), now=at, system=system))
            runs.append(phone(f"{system}/no-key", "medium", keychain={}, system=system))
        got = run_stub(script, tmp_path, runs)
        assert not [r["errors"] for r in got.values() if r["errors"]], setting
        urls = {name: last(report)["widget"]["url"] for name, report in got.items()}
        assert urls == dict.fromkeys(urls, url), setting


WORKS_LINE = "✓\xa0Gateway ✓\xa0Telegram ✓\xa0Backup ✓\xa0Drift ✓\xa0Cron"
UNCHECKED_LINE = "❔ Not checked: Grok limits (unavailable)"


def large_doc(base: dict[str, Any], notes: int, screen: int, windows: int) -> dict[str, Any]:
    """``base`` with ``notes`` lines of attention, the first ``screen`` of the screen's two lines
    (what works, what was not checked) and ``windows`` numbered windows, one per provider."""
    window = next(w for limit in base["limits"] for w in limit["windows"] if w["resets_at"])
    limits = [
        {"provider": f"P{i}", "state": None, "windows": [{**window, "label": f"w{i}"}]}
        for i in range(windows)
    ]
    kept = [line for line in base["text"].split("\n") if not line.startswith(SCREEN_LINES)]
    text = "\n".join([kept[0], *[WORKS_LINE, UNCHECKED_LINE][:screen], *kept[1:]])
    attention = [f"note {i}" for i in range(notes)]
    return {**base, "attention": attention, "limits": limits, "text": text}


def test_large_fits_a_6_1_inch_iphone_fresh_and_stale_roomy_and_full(
    docs: dict[str, dict[str, Any]], tmp_path: Path
) -> None:
    """Codex 17.12: every mix of notes (0-3), screen lines (0-2) and windows (0-9; nine is full:
    seven rows and ``+2 more``), fresh and from the cache with ``⚠ stale``: all drawn, the height
    within the budget of a 6.1" iPhone's large widget and every row of fixed parts within its
    width (no demo state is that full). The budget checks the parts a row holds, not what a bar
    holds inside: there the fill is left-aligned and the track clips it."""
    cases, runs = {}, []
    for notes in range(4):
        for screen in range(3):
            for windows in range(10):
                name = f"n{notes}-s{screen}-w{windows}"
                doc = large_doc(docs[DEMO_FILE], notes, screen, windows)
                (tmp_path / name).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
                cases[name] = doc
                at = clock(doc)
                runs.append(phone(f"fresh/{name}", "large", ok(name), now=at))
                stale = {"times": 2, "minutes_between": STALE_MINUTES, "now": at}
                runs.append(phone(f"stale/{name}", "large", ok(name), OFFLINE, **stale))
    got, problems = run_stub(SCRIPT, tmp_path, runs), []
    for run_name, report in got.items():
        doc = cases[run_name.partition("/")[2]]
        old = run_name.startswith("stale/") and is_old(doc, STALE_MINUTES)
        found = drawn_problems(doc, "large", report, old)
        widget = last(report)["widget"]
        if height(widget) > LARGE_INSIDE[1]:
            found.append(f"height {height(widget):.1f} > {LARGE_INSIDE[1]}")
        widths = [row_width(child) for child in widget["children"] if child["type"] == "stack"]
        found += [f"row width {w} > {LARGE_INSIDE[0]}" for w in widths if w and w > LARGE_INSIDE[0]]
        problems += [f"{run_name}: {problem}" for problem in found]
    assert not problems, failed(problems)
    assert "+2 more" in last(got["fresh/n3-s2-w9"])["texts"]


def test_large_gives_words_the_row_not_a_column(
    docs: dict[str, dict[str, Any]], tmp_path: Path
) -> None:
    """Codex 17.12: a provider's words (``⚠ login expired``) and a window's words without a
    number are drawn across the row, not in the share's column of 52 points where they are cut."""
    base = docs[DEMO_FILE]
    window = next(w for limit in base["limits"] for w in limit["windows"] if w["resets_at"])
    unnumbered = {**window, "label": "w", "used_percent": None, "note": "not observed"}
    limits = [
        {"provider": "Gone", "state": "⚠ login expired", "windows": []},
        {"provider": "Odd", "state": None, "windows": [unnumbered]},
    ]
    doc = {**base, "limits": limits}
    (tmp_path / "words.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    got = run_stub(SCRIPT, tmp_path, [phone("words", "large", ok("words.json"), now=clock(doc))])
    widget = last(got["words"])["widget"]
    problems = drawn_problems(doc, "large", got["words"])
    words = ("⚠ login expired", "not observed")
    problems += [f"{text!r} in a column" for text in words if in_column(widget, text)]
    assert not problems, failed(problems)


@pytest.mark.parametrize("family", FAMILIES)
def test_a_failed_request_draws_the_cache_as_stale(
    reports: dict[str, Any], docs: dict[str, dict[str, Any]], family: str
) -> None:
    """Offline 25 minutes after a good answer: the cache with ``⚠ stale``, ``offline`` and the
    moment it came; a document with a moment is then 26 minutes old, past two periods of 60 s,
    so its mark is muted too."""
    problems = []
    for name, doc in docs.items():
        report = reports[f"stale/{family}/{name}"]
        old = is_old(doc, STALE_MINUTES)
        found = drawn_problems(doc, family, report, old) + cache_problems(doc, report)
        found += stale_problems(report, "offline")
        if sent(report) != [(URL, bearer(KEY))] * 2:
            found.append(f"requests {sent(report)}")
        problems += [f"{name}: {problem}" for problem in found]
    assert not problems, failed(problems)


@pytest.mark.parametrize(
    ("name", "reason"),
    [(name, reason) for name, _, reason in CACHED_FAILURES],
    ids=[name for name, _, _ in CACHED_FAILURES],
)
def test_a_failure_with_a_cache_says_why_on_the_stale_line(
    reports: dict[str, Any], name: str, reason: str
) -> None:
    """M1: a 404 (a rotated key) is not drawn as an outage: the stale line names the failure's
    class, never the URL. A minute after a good answer the data is not old, so the mark stays;
    a redirect is not followed, so nothing goes to its host."""
    doc = demo_document()
    report = reports[f"cached/{name}"]
    problems = drawn_problems(doc, "medium", report) + cache_problems(doc, report)
    problems += stale_problems(report, reason, minutes=1)
    assert not problems, failed(problems)
    assert sent(report) == [(URL, bearer(KEY))] * 2
    assert not any("example" in text for text in last(report)["texts"])


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("tag", ["60", "1800"])
def test_a_document_older_than_two_periods_is_stale_with_its_mark_muted(
    reports: dict[str, Any], family: str, tag: str
) -> None:
    """F2: a ``200`` with old data (a stopped loop, an adapter away) is not drawn as fresh.
    Two periods after ``collected_at`` to the second the document is fresh, its mark its own; a
    second later ``⚠ stale`` with no reason and no moment of its own (the data's age is drawn
    already), and the mark muted: no green. The period is the document's own."""
    doc = demo_document() if tag == "60" else long_document()
    at, past = reports[f"old/{family}/{tag}/at"], reports[f"old/{family}/{tag}/past"]
    assert doc["mark"] == "🟢"
    assert not drawn_problems(doc, family, at), failed(drawn_problems(doc, family, at))
    assert STALE not in last(at)["texts"]
    problems = drawn_problems(doc, family, past, old=True)
    assert not problems, failed(problems)
    widget = last(past)["widget"]
    assert stale_texts(widget) == [STALE] and stale_dates(widget) == []
    assert sent(past) == [(URL, bearer(KEY))]


def test_a_document_with_no_moment_is_never_old(reports: dict[str, Any]) -> None:
    """``collected_at`` null (``waiting``): "No data yet" as it is, years later too."""
    doc = feed.waiting(period_seconds=60, theme=DEMO_THEME)
    report = reports["old/waiting"]
    assert not drawn_problems(doc, "medium", report), failed(drawn_problems(doc, "medium", report))
    assert STALE not in last(report)["texts"]


def drawn_names(doc: dict[str, Any], report: dict[str, Any]) -> list[str]:
    """The names of the rows a widget drew, in its order, read off its texts."""
    names = {row.name for row in rows(doc)}
    return [text for text in last(report)["texts"] if text in names]


@pytest.mark.parametrize("family", FAMILIES)
def test_a_loud_row_is_never_the_one_left_out(
    reports: dict[str, Any], docs: dict[str, dict[str, Any]], family: str
) -> None:
    """Ruling R8, read off what was drawn: no row left out is louder than a row drawn."""
    problems = []
    for name, doc in docs.items():
        drawn = drawn_names(doc, reports[f"fresh/{family}/{name}"])
        levels = {row.name: row.level for row in rows(doc)}
        hidden = [levels[row] for row in levels if row not in drawn]
        if hidden and drawn and max(hidden) > min(levels[row] for row in drawn):
            problems.append(f"{name}: drew {drawn}, left out a louder row ({levels})")
    assert not problems, failed(problems)


def test_state_17_draws_its_warnings_past_the_row_limit(reports: dict[str, Any]) -> None:
    """Six windows: medium has room for three and ``+3 more``; Codex 93 % (level 1) and the
    used-up Fable window (level 2) are drawn, the rows in the document's order; small draws
    the used-up window."""
    doc = state_document(17)
    medium = last(reports["fresh/medium/s17-neon.json"])
    assert drawn_names(doc, reports["fresh/medium/s17-neon.json"]) == [
        "Claude week",
        "Claude Fable",
        "Codex 5h",
    ]
    assert {"⚠ 100%", "⚠ 93%", "+3 more"} <= set(medium["texts"])
    assert drawn_names(doc, reports["fresh/small/s17-neon.json"]) == ["Claude Fable"]


def test_five_windows_draw_the_used_up_last_one_in_medium(reports: dict[str, Any]) -> None:
    doc = five_document("neon")
    assert drawn_names(doc, reports["fresh/medium/five-neon.json"]) == [
        "Claude a",
        "Claude b",
        "Claude e",
    ]
    assert {"⚠ 100%", "+2 more"} <= set(last(reports["fresh/medium/five-neon.json"])["texts"])
    assert drawn_names(doc, reports["fresh/small/five-neon.json"]) == ["Claude e"]
    large = reports["fresh/large/five-neon.json"]
    assert drawn_names(doc, large) == [f"Claude {label}" for label in "abcde"]
    assert not any(text.endswith(" more") for text in last(large)["texts"])


def test_a_window_without_a_number_or_words_says_question_mark(
    reports: dict[str, Any], docs: dict[str, dict[str, Any]]
) -> None:
    """The feed gives the edge's ``month`` window neither a share nor words: wherever its row
    is drawn, its value is ``?`` as on the main screen, never a blank."""
    drawn_in = []
    for family in FAMILIES:
        for theme in palettes.THEMES:
            name = f"edge-{theme}.json"
            shown, _ = shown_rows(docs[name], family)
            if "Claude month" not in [row.name for row in shown]:
                continue
            texts = last(reports[f"fresh/{family}/{name}"])["texts"]
            assert texts[texts.index("Claude month") + 1] == "?", (family, theme, texts)
            drawn_in.append(family)
    assert "large" in drawn_in


@pytest.mark.parametrize(("run", "reason"), NO_DATA_RUNS, ids=[r["name"] for r, _ in NO_DATA_RUNS])
def test_without_a_cache_the_widget_says_no_data_and_why(
    reports: dict[str, Any], run: dict[str, Any], reason: str
) -> None:
    report = reports[run["name"]]
    drawn = last(report)
    assert report["errors"] == []
    assert drawn["set_widget"] == 1 and drawn["alerts"] == []
    assert drawn["texts"] == ["⚠ No data", reason]
    assert report["files"] == {}
    if reason in ("no key", "no feed URL", "not https"):
        assert report["requests"] == []
    else:
        assert sent(report) == [(run["widget_parameter"], bearer(KEY))]


def test_in_the_app_a_missing_key_is_asked_for_and_kept(reports: dict[str, Any]) -> None:
    report = reports["app/no-key"]
    drawn = last(report)
    assert report["errors"] == []
    assert [[field["secure"] for field in alert["fields"]] for alert in drawn["alerts"]] == [[True]]
    assert report["keychain_sets"] == [[key_name(URL), NEW_KEY]]
    assert sent(report) == [(URL, bearer(NEW_KEY))]
    assert drawn["presented"] == ["presentMedium"] and drawn["set_widget"] == 0
    assert header(demo_document()) in drawn["texts"]
    assert not any(NEW_KEY in text for text in drawn["texts"])


def test_in_the_app_a_404_asks_for_the_key_again(reports: dict[str, Any]) -> None:
    report = reports["app/404"]
    drawn = last(report)
    assert report["errors"] == []
    assert len(drawn["alerts"]) == 1
    assert report["keychain_sets"] == [[key_name(URL), NEW_KEY]]
    assert sent(report) == [(URL, bearer(KEY)), (URL, bearer(NEW_KEY))]
    assert drawn["presented"] == ["presentMedium"]
    assert header(demo_document()) in drawn["texts"]


def test_in_the_app_a_cancelled_key_is_not_kept(reports: dict[str, Any]) -> None:
    report = reports["app/cancelled"]
    drawn = last(report)
    assert report["errors"] == []
    assert len(drawn["alerts"]) == 1 and report["keychain_sets"] == []
    assert report["requests"] == []
    assert drawn["texts"] == ["⚠ No data", "no key"]
    assert drawn["presented"] == ["presentMedium"]


def test_in_the_app_without_an_address_no_key_is_asked_for(reports: dict[str, Any]) -> None:
    """A key is an address's own (Codex C1): a run in the app without ``FEED_URL`` has none to
    keep a key for, so it asks for nothing and says ``no feed URL``."""
    report = reports["app/no-url"]
    drawn = last(report)
    assert report["errors"] == [] and report["requests"] == []
    assert drawn["alerts"] == [] and report["keychain_sets"] == []
    assert drawn["texts"] == ["⚠ No data", "no feed URL"]
    assert drawn["presented"] == ["presentMedium"]


def names_in(texts: list[str], doc: dict[str, Any]) -> list[str]:
    """The names of ``doc``'s rows among the drawn ``texts``: whose document a widget drew."""
    names = {row.name for row in rows(doc)}
    return [text for text in texts if text in names]


def test_each_address_has_its_own_key_and_cache(
    reports: dict[str, Any], docs: dict[str, dict[str, Any]]
) -> None:
    """Codex C1: two widgets of one phone, one Keychain and one Library. B's address without a
    key of its own sends nothing (never A's key) and says ``no key``; given another key in the
    app, refused (404) and offline, it never draws A's document; A's key, kept before B's,
    still opens A; each draws its own cache when offline."""
    report = reports["address/two-widgets"]
    a_doc, b_doc = docs[DEMO_FILE], docs[B_FILE]
    assert report["errors"] == []
    assert not set(names_in([row.name for row in rows(a_doc)], b_doc))
    runs = report["invocations"]

    def drew(index: int, doc: dict[str, Any]) -> bool:
        return bool(names_in(runs[index]["texts"], doc))

    assert sent(runs[0]) == [(URL, bearer(KEY))] and drew(0, a_doc)
    assert runs[1]["requests"] == [] and runs[1]["texts"] == ["⚠ No data", "no key"]
    assert len(runs[2]["alerts"]) == 2 and sent(runs[2]) == [(URL_B, bearer(KEY_B))] * 2
    assert runs[2]["keychain_sets"] == [[key_name(URL_B), KEY_B]] * 2
    assert runs[2]["texts"] == ["⚠ No data", "HTTP 404"]
    assert sent(runs[3]) == [(URL_B, bearer(KEY_B))]
    assert runs[3]["texts"] == ["⚠ No data", "HTTP 404"]
    assert sent(runs[4]) == [(URL_B, bearer(KEY_B))]
    assert runs[4]["texts"] == ["⚠ No data", "offline"]
    assert sent(runs[5]) == [(URL, bearer(KEY))] and drew(5, a_doc)
    assert sent(runs[6]) == [(URL_B, bearer(KEY_B))] and drew(6, b_doc) and not drew(6, a_doc)
    assert drew(7, a_doc) and not drew(7, b_doc) and STALE in runs[7]["texts"]
    assert drew(8, b_doc) and not drew(8, a_doc) and STALE in runs[8]["texts"]
    assert not [url for url, headers in sent(report) if url == URL_B and headers == bearer(KEY)]
    assert report["keychain_sets"] == [[key_name(URL_B), KEY_B]] * 2
    caches = {path.rsplit("/", 1)[1]: json.loads(text) for path, text in report["files"].items()}
    assert caches == {
        cache_name(URL): {"address": digest(URL), "doc": a_doc},
        cache_name(URL_B): {"address": digest(URL_B), "doc": b_doc},
    }


def test_an_address_made_to_collide_gets_neither_the_key_nor_the_cache(
    reports: dict[str, Any], docs: dict[str, dict[str, Any]]
) -> None:
    """Codex round 2: ``URL_COLLIDING`` shared URL's 32-bit FNV-1a name, so its widget sent
    URL's key and drew URL's cache. On one phone (one Keychain, one Library), after A's feed
    answers: the colliding widget, with no key of its own, sends nothing and says ``no key``;
    given its own key in the app it fetches its own document; A's Keychain entry and cache file
    stay A's, and A offline draws A's document."""
    report = reports["address/colliding"]
    a_doc, b_doc = docs[DEMO_FILE], docs[B_FILE]
    runs = report["invocations"]
    assert report["errors"] == []
    assert digest(URL_COLLIDING) != digest(URL)
    assert sent(runs[0]) == [(URL, bearer(KEY))] and names_in(runs[0]["texts"], a_doc)
    assert runs[1]["requests"] == [] and runs[1]["texts"] == ["⚠ No data", "no key"]
    assert sent(runs[2]) == [(URL_COLLIDING, bearer(KEY_B))]
    assert names_in(runs[2]["texts"], b_doc) and not names_in(runs[2]["texts"], a_doc)
    assert sent(runs[3]) == [(URL, bearer(KEY))]
    assert names_in(runs[3]["texts"], a_doc) and STALE in runs[3]["texts"]
    assert report["keychain_sets"] == [[key_name(URL_COLLIDING), KEY_B]]
    assert report["keychain"] == {key_name(URL): KEY, key_name(URL_COLLIDING): KEY_B}
    caches = {path.rsplit("/", 1)[1]: json.loads(text) for path, text in report["files"].items()}
    assert caches == {
        cache_name(URL): {"address": digest(URL), "doc": a_doc},
        cache_name(URL_COLLIDING): {"address": digest(URL_COLLIDING), "doc": b_doc},
    }


# The digest's known answers (FIPS 180-4 examples and NIST's test vectors for SHA-256).
NIST_448 = "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"
KNOWN_SHA256 = {
    "": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "abc": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    NIST_448: "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
}
# Every padding edge (55, 56, 63, 64 bytes), several blocks (1000 characters), two- to four-byte
# UTF-8 (a Cyrillic path, an emoji path) and lone surrogates (U+FFFD, as the script writes them).
DIGEST_TEXTS = [
    *KNOWN_SHA256,
    "a" * 55,
    "a" * 56,
    "a" * 63,
    "a" * 64,
    ("abcdefghij" * 100),
    "https://feed.example/лента/дашборд",
    "https://feed.example/📈/feed",
    "\ud800",
    "a\udc00b\ud800c",
    "\udc00\ud800",
]
MAIN_CALL = "await main();"


def digest_script() -> str:
    """The real script, its last line (the call of ``main``) in place of a widget that draws
    ``digestOf`` of each of ``DIGEST_TEXTS``: the script's own function, run on the stub."""
    source = SCRIPT.read_text(encoding="utf-8").rstrip()
    assert source.endswith(MAIN_CALL), "the script no longer ends with its call of main"
    texts = json.dumps(DIGEST_TEXTS)  # ASCII escapes: \uXXXX, lone surrogates included
    harness = (
        "const widget = new ListWidget();\n"
        f"for (const text of {texts}) widget.addText(digestOf(text));\n"
        "Script.setWidget(widget);\n"
    )
    return source[: -len(MAIN_CALL)] + harness


def test_the_script_s_digest_is_sha_256_of_utf_8(tmp_path: Path) -> None:
    """Codex round 2: the script's ``digestOf`` is SHA-256 of the text's UTF-8 bytes, a lone
    surrogate as U+FFFD, against hashlib on known answers, every padding edge, several blocks and
    non-ASCII text."""
    for text, want in KNOWN_SHA256.items():
        assert sha256_hex(text) == want
    assert utf8_as_the_script("\ud800") == "\ufffd".encode()
    script = tmp_path / "digest.js"
    script.write_text(digest_script(), encoding="utf-8")
    report = run_stub(script, tmp_path, [phone("digest", "medium")])["digest"]
    assert report["errors"] == []
    assert last(report)["texts"] == [sha256_hex(text) for text in DIGEST_TEXTS]


def test_the_query_and_the_host_s_case_name_the_same_address(reports: dict[str, Any]) -> None:
    """The name is of the origin and the path: the key kept for ``URL`` opens it written with a
    query, a fragment and the host in capitals, and the cache is the same file; another path or
    host is another address."""
    report = reports["address/query-and-case"]
    assert report["errors"] == []
    assert sent(report) == [(URL_DRESSED, bearer(KEY))]
    assert [path.rsplit("/", 1)[1] for path in report["files"]] == [cache_name(URL)]
    assert digest(URL_DRESSED) == digest(URL)
    assert len({digest(URL), digest(URL_B), digest(f"{URL}/x")}) == 3


def test_the_next_run_is_asked_for_when_the_next_document_is_due_or_the_data_turns_old(
    reports: dict[str, Any],
) -> None:
    """A run oftener than the feed's documents draws the same data and spends the battery (the
    feed's period was 30 minutes, 21.12): the script asks for the next run when the next document
    is due, a period and two minutes after this one's moment: a minute after data of period
    1800 s, in 31 minutes; never later than a period and two minutes, with the data's moment
    ahead of the phone's clock too (3 minutes, an hour). Codex C3: ``⚠ stale`` and the muted mark are drawn at a run, so at the
    first millisecond the data is older than two periods when that is sooner: a minute after
    data of period 60 s, in 60 s and 1 ms; at two periods to the second, in 1 ms; already old,
    a second later, when its next one is due. The next document late, data already old and its
    next one late, a document with no moment and no document at all: in five minutes."""

    def asked(name: str) -> int:
        run = last(reports[name])
        refresh: int = run["widget"]["refresh_after_ms"] - run["started_ms"]
        return refresh

    assert asked(f"fresh/medium/{DEMO_FILE}") == 60_001
    assert asked("old/medium/60/at") == 1
    assert asked("refresh/long") == 1800_000 + FEED_LAG_MS - 60_000
    # Codex 22.12: the phone's clock behind the server's must not add to the wait.
    assert asked("refresh/ahead-180") == 1800_000 + FEED_LAG_MS
    assert asked("refresh/ahead-3600") == 1800_000 + FEED_LAG_MS
    assert asked("refresh/huge") == REFRESH_MS
    assert asked("refresh/infinite") == REFRESH_MS
    assert asked("refresh/late") == REFRESH_MS
    assert asked("old/medium/60/past") == 59_000
    assert asked("refresh/old") == REFRESH_MS
    assert asked("old/waiting") == REFRESH_MS
    assert asked("no-data/no-key") == REFRESH_MS


BAD_SCRIPT = """
const widget = new ListWidget();
try { widget.backgroundColor = "#1c1028"; } catch (e) {}
try { widget.addProgressBar(42); } catch (e) {}
try { widget.addSpacer(); } catch (e) {}
try { new Color("teal"); } catch (e) {}
try { config.runsInApp = true; } catch (e) {}
widget.addText("fine").textColor = Color.white();
Script.setWidget(widget);
"""


def test_the_stub_refuses_what_the_docs_do_not_list(tmp_path: Path) -> None:
    """The fake is as strict as the docs, or a green run here proves nothing."""
    script = tmp_path / "bad.js"
    script.write_text(BAD_SCRIPT, encoding="utf-8")
    report = run_stub(script, tmp_path, [phone("bad", "medium")])["bad"]
    assert [error.split(":")[0] for error in report["errors"]] == [
        "ListWidget.backgroundColor",
        "ListWidget.addProgressBar",
        "ListWidget.addSpacer(length)",
        "new Color(hex)",
        "config.runsInApp is read-only",
    ]
    assert last(report)["texts"] == ["fine"] and last(report)["set_widget"] == 1


REDIRECT_SCRIPT = """
const request = new Request(args.widgetParameter);
request.headers = { Authorization: "Bearer HEADER" };
STOP
await request.loadString();
const widget = new ListWidget();
widget.addText(String(request.response.statusCode));
Script.setWidget(widget);
"""


@pytest.mark.parametrize(
    ("stop", "status", "requests"),
    [
        ("", "200", [URL, ELSEWHERE]),
        ("request.onRedirect = () => null;", "302", [URL]),
        ("request.onRedirect = (next) => next;", "200", [URL, ELSEWHERE]),
    ],
    ids=["no-function-follows", "null-stops", "the-request-back-follows"],
)
def test_the_stub_redirects_as_the_docs_of_on_redirect_say(
    tmp_path: Path, stop: str, status: str, requests: list[str]
) -> None:
    """The model behind F3: by default a redirect is followed with the request's headers;
    ``onRedirect`` returning null stops it, and the request ends with the redirect's status;
    returning the request it was given follows it. A green widget test without this proves
    nothing about redirects."""
    script = tmp_path / "redirect.js"
    script.write_text(REDIRECT_SCRIPT.replace("STOP", stop), encoding="utf-8")
    (tmp_path / "doc.json").write_text("{}", encoding="utf-8")
    answers = [REDIRECT] if status == "302" else [REDIRECT, ok("doc.json")]
    report = run_stub(script, tmp_path, [phone("redirect", "medium", *answers)])["redirect"]
    assert report["errors"] == []
    assert sent(report) == [(url, {"Authorization": "Bearer HEADER"}) for url in requests]
    assert last(report)["texts"] == [status]


def main(argv: list[str]) -> int:
    if argv != ["--write-demo"]:
        print(f"usage: {WRITE_DEMO}", file=sys.stderr)
        return 2
    DEMO.parent.mkdir(parents=True, exist_ok=True)
    DEMO.write_text(demo_text(), encoding="utf-8", newline="\n")
    print(f"wrote {DEMO.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
