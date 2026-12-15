"""The feed of the phone widgets (1.1.3, contract 1): the main screen as JSON.

Pinned: the keys and their order; the status, the mark and the headline of the main screen's top
line; the attention lines in the dashboard's own words, three at most; one entry per limits line
with the numbers the screen shows and words, never a zero, for a provider or a window without them; every
string of the document on the main screen and none of the message's banners or Details; the
five themes' colours with a ``#``, none for ``telegram``; a document of every demo state and
every theme under four kilobytes; ``waiting`` and ``unavailable`` unknown, without a time.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, timedelta, timezone
from typing import Any

import pytest

import telegram_dashboard
from telegram_dashboard import feed, palettes, render, states
from telegram_dashboard.schema import (
    CapacitySummary,
    DashboardSnapshot,
    Incident,
    QuotaMetric,
    QuotaWindow,
)


def state(number: int) -> states.State:
    return next(st for st in states.all_states() if st.number == number)


def build(st: states.State, theme: str = "telegram") -> dict[str, Any]:
    return feed.build(st.snapshot, now=st.now, period_seconds=60, zone=UTC, theme=theme)


def build_state(number: int, theme: str = "telegram") -> dict[str, Any]:
    return build(state(number), theme)


def main_screen_text(st: states.State) -> str:
    parts = render.render_parts(st.snapshot, now=st.now, delivery=None, period_seconds=60, zone=UTC)
    return render.to_telegram_plain("\n".join(parts.lines))


def with_quotas(number: int, *quotas: QuotaMetric) -> DashboardSnapshot:
    """The snapshot of a demo state with the limits of the test."""
    return replace(state(number).snapshot, capacity=CapacitySummary(quotas))


def build_snapshot(snapshot: DashboardSnapshot, number: int = 1) -> dict[str, Any]:
    return feed.build(snapshot, now=state(number).now, period_seconds=60, zone=UTC, theme="mono")


def test_contract_keys_in_order():
    doc = feed.build(
        state(1).snapshot, now=state(1).now, period_seconds=60, zone=UTC, theme="telegram"
    )
    assert list(doc) == [
        "contract",
        "dashboard",
        "collected_at",
        "period_seconds",
        "status",
        "mark",
        "headline",
        "attention",
        "limits",
        "hermes",
        "cron",
        "theme",
        "text",
    ]
    assert doc["contract"] == 1 and doc["status"] == "normal" and doc["headline"] == "Healthy"


def test_the_document_names_the_dashboard_and_the_moment_of_the_data():
    doc = build_state(1)
    assert doc["dashboard"] == telegram_dashboard.__version__
    assert doc["collected_at"] == state(1).snapshot.observed_at == "2026-09-09T21:00:00+00:00"
    assert doc["period_seconds"] == 60
    assert doc["mark"] == "🟢"


def test_status_mark_and_headline_follow_the_top_line():
    seen = {
        (doc["status"], doc["mark"], doc["headline"])
        for doc in (build(st) for st in states.all_states())
    }
    assert seen == {
        ("normal", "🟢", "Healthy"),
        ("warning", "🟡", "Warning"),
        ("critical", "🔴", "Critical"),
        ("unknown", "⚪", "Unknown"),
    }


def test_a_screen_without_a_top_line_is_an_error_not_a_guess(monkeypatch: pytest.MonkeyPatch):
    real = render.render_parts
    monkeypatch.setattr(
        feed, "render_parts", lambda *args, **kwargs: replace(real(*args, **kwargs), blocks=())
    )
    with pytest.raises(ValueError, match="top line"):
        build_state(1)


def test_attention_lines_in_dashboard_words():
    doc = build_state(3)
    assert doc["status"] == "warning"
    assert doc["attention"] == ["Cron undelivered: daily-digest", "Cron ⚠️ 1 of 9 failing"]


def test_a_healthy_screen_has_no_attention():
    assert build_state(1)["attention"] == []


def test_attention_is_cut_at_three_lines():
    incidents = tuple(Incident(f"i{n}", "warning", f"Event {n}") for n in range(5))
    doc = build_snapshot(replace(state(1).snapshot, incidents=incidents))
    assert doc["attention"] == ["Event 0", "Event 1", "Event 2"]
    assert feed.ATTENTION_LIMIT == 3


def test_limits_numbers_and_no_zero_for_no_data():
    claude, _codex, gemini = build_state(1)["limits"]
    assert claude["windows"][0] == {
        "label": "5h",
        "scope": None,
        "used_percent": 37,
        "resets_at": "2026-09-10T00:00:00+00:00",
        "level": 0,
        "note": None,
    }
    assert gemini["windows"] == [] and gemini["state"]  # words, never 0


def test_a_provider_with_windows_has_no_state_words():
    claude, codex, _gemini = build_state(1)["limits"]
    assert claude["provider"] == "Claude" and claude["state"] is None
    assert codex["provider"] == "Codex" and codex["state"] is None
    assert [w["label"] for w in claude["windows"]] == ["5h", "7d"]


def test_an_expired_login_is_said_as_such():
    claude = build_state(18)["limits"][0]
    assert claude == {"provider": "Claude", "state": "login expired", "windows": []}
    assert claude["state"] == render._LOGIN_EXPIRED


def test_a_provider_paused_by_its_refusal_says_so_in_words():
    gemini = build_state(20)["limits"][2]
    assert gemini["state"].startswith("⚠️ paused till ") and gemini["windows"] == []


def test_a_model_limit_keeps_its_scope_and_level():
    claude = build_state(17)["limits"][0]
    fable = next(w for w in claude["windows"] if w["scope"] == "Fable")
    assert (fable["used_percent"], fable["level"]) == (100, 2)
    assert all(w["level"] == 0 for w in claude["windows"] if w["scope"] != "Fable")


def test_the_level_of_a_window():
    windows = (
        QuotaWindow("a", 100.0),
        QuotaWindow("b", 99.6),
        QuotaWindow("c", 89.0),
        QuotaWindow("d", 10.0, severity="warning"),
        QuotaWindow("e", 10.0, severity="critical"),
        QuotaWindow("f", 10.0, severity="normal"),
        QuotaWindow("g", None),
        QuotaWindow("h", float("nan")),
    )
    doc = build_snapshot(with_quotas(1, QuotaMetric("Claude", "official", windows=windows)))
    levels = {w["label"]: (w["used_percent"], w["level"]) for w in doc["limits"][0]["windows"]}
    assert levels == {
        "a": (100, 2),
        "b": (100, 1),  # rounded as the screen's ``99.6%`` reads: 100, but not yet used up
        "c": (89, 0),
        "d": (10, 1),
        "e": (10, 2),
        "f": (10, 0),
        "g": (None, 0),
        "h": (None, 0),
    }


def test_a_window_with_words_and_no_number_keeps_its_words():
    quota = QuotaMetric("Claude", "official", windows=(QuotaWindow("5h", None, note="unlimited"),))
    snapshot = with_quotas(1, quota)
    (entry,) = build_snapshot(snapshot)["limits"]
    assert entry["state"] is None
    assert entry["windows"] == [
        {
            "label": "5h",
            "scope": None,
            "used_percent": None,
            "resets_at": None,
            "level": 0,
            "note": "unlimited",
        }
    ]
    assert "Claude · unlimited" in main_screen_text(replace(state(1), snapshot=snapshot))


def test_a_window_note_is_only_what_the_screen_says():
    windows = (
        QuotaWindow("a", 40.0, note="unlimited"),  # the screen shows the number, not the words
        QuotaWindow("b", None),  # no number and no words: the screen says ``?``
        QuotaWindow("c", None, note="unlimited", scope="Fable"),
        QuotaWindow("d", None, note="a" * 40 + " /home/ilya/key"),  # a note nobody cleaned
    )
    doc = build_snapshot(with_quotas(1, QuotaMetric("Claude", "official", windows=windows)))
    notes = {w["label"]: w["note"] for w in doc["limits"][0]["windows"]}
    assert notes == {"a": None, "b": None, "c": "unlimited", "d": "a" * 23 + "…"}


def test_the_window_reset_is_normalised_or_null():
    windows = (
        QuotaWindow("a", 1.0, reset_at="2026-09-10T03:00:00Z"),
        QuotaWindow("b", 1.0, reset_at="soon"),
        QuotaWindow("c", 1.0),
    )
    doc = build_snapshot(with_quotas(1, QuotaMetric("Claude", "official", windows=windows)))
    assert [w["resets_at"] for w in doc["limits"][0]["windows"]] == [
        "2026-09-10T03:00:00+00:00",
        None,
        None,
    ]


def test_windows_of_a_provider_the_screen_draws_without_them_are_left_out():
    stale = (QuotaWindow("5h", 12.0),)
    quota = QuotaMetric("Claude", "unavailable", windows=stale, detail="source unavailable")
    (entry,) = build_snapshot(with_quotas(1, quota))["limits"]
    assert entry["windows"] == [] and entry["state"] == "no data"


def test_a_provider_the_screen_does_not_draw_is_not_in_the_feed():
    quotas = (QuotaMetric("Claude", "not_configured"), QuotaMetric("Codex", "local", used=1200))
    entries = build_snapshot(with_quotas(1, *quotas))["limits"]
    assert [(e["provider"], e["state"]) for e in entries] == [("Codex", "locally 1,200 tokens")]


def test_a_provider_name_is_as_clean_as_on_the_screen():
    quota = QuotaMetric("Claude  /home/ilya/key", "official", windows=(QuotaWindow("5h", 1.0),))
    (entry,) = build_snapshot(with_quotas(1, quota))["limits"]
    assert "/home/ilya" not in entry["provider"] and "[path]" in entry["provider"]


def test_hermes_and_cron_come_from_the_snapshot_or_are_null():
    assert build_state(13)["hermes"] == {"running": "0.20.5", "latest": "0.21.1", "behind": 3}
    assert build_state(13)["cron"] is None
    assert build_state(3)["cron"] == {"state": "failing", "active": 9, "paused": 0, "failing": 1}
    bare = replace(state(1).snapshot, version=None, cron=None)
    doc = build_snapshot(bare)
    assert doc["hermes"] is None and doc["cron"] is None


def test_every_feed_string_is_on_the_main_screen():  # Review Focus 4
    for st in states.all_states():
        doc = build(st)
        screen = main_screen_text(st)
        assert doc["headline"] in screen
        for line in doc["attention"]:
            assert line in screen
        for limit in doc["limits"]:
            assert limit["provider"] in screen
            if limit["state"] is not None:  # the screen's mark stands before the name
                assert limit["state"].removeprefix(f"{render.WARN_MARK} ") in screen
            for window in limit["windows"]:
                assert window["note"] is None or window["note"] in screen
        assert doc["text"].rstrip("…") in screen or len(doc["text"]) == feed.TEXT_LIMIT
        assert "Details" not in doc["text"]


def test_the_text_is_the_main_screen_without_the_details():
    for st in states.all_states():
        assert build(st)["text"] == main_screen_text(st)


def test_the_text_is_cut_to_its_limit_with_an_ellipsis(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(feed, "TEXT_LIMIT", 50)
    text = build_state(3)["text"]
    assert len(text) == 50 and text.endswith("…")


def test_the_time_zone_moves_the_text_not_the_moment_of_the_data():
    st = state(1)
    zone = timezone(timedelta(hours=5))
    doc = feed.build(st.snapshot, now=st.now, period_seconds=60, zone=zone, theme="telegram")
    assert "updated Sep 10 02:00 UTC+05:00" in doc["text"]
    assert doc["collected_at"] == build(st)["collected_at"]


def test_every_state_and_theme_fits_four_kilobytes():
    for st in states.all_states():
        for theme in palettes.THEMES:
            assert len(feed.encode(build(st, theme=theme))) <= 4096


def test_theme_colours_with_hash_and_none_for_telegram():
    assert build_state(1, theme="neon")["theme"]["colors"]["bar2"] == "#f550b4"
    assert build_state(1, theme="telegram")["theme"] == {"name": "telegram", "colors": None}


def test_a_theme_carries_every_token_with_a_hash():
    for name in palettes.PALETTES:
        colors = build_state(1, theme=name)["theme"]["colors"]
        assert set(colors) == set(palettes.TOKENS)
        assert all(value == f"#{palettes.colours(name)[token]}" for token, value in colors.items())


def test_an_unknown_theme_is_the_default():
    assert build_state(1, theme="plaid")["theme"] == {"name": "telegram", "colors": None}


def test_waiting_and_unavailable_are_unknown_without_a_time():
    for doc in (
        feed.waiting(period_seconds=60, theme="mono"),
        feed.unavailable("screen not built: KeyError", period_seconds=60, theme="mono"),
    ):
        assert doc["status"] == "unknown" and doc["collected_at"] is None


def test_waiting_and_unavailable_say_so_in_the_main_screen_words():
    waiting = feed.waiting(period_seconds=60, theme="mono")
    assert waiting["mark"] == "⚪" and waiting["headline"] == "No data yet"
    assert waiting["attention"] == [] and waiting["text"] == "⚪ No data yet"
    reason = "screen not built: KeyError"
    gone = feed.unavailable(reason, period_seconds=60, theme="mono")
    assert gone["mark"] == "⚪" and gone["headline"] == "Dashboard data unavailable"
    assert gone["attention"] == [reason]
    assert gone["text"] == f"⚪ Dashboard data unavailable\n{reason}"


def test_waiting_and_unavailable_have_the_keys_of_a_screen_and_the_theme():
    keys = list(build_state(1))
    for doc in (
        feed.waiting(period_seconds=90, theme="neon"),
        feed.unavailable("no snapshot", period_seconds=90, theme="neon"),
    ):
        assert list(doc) == keys
        assert doc["contract"] == 1 and doc["period_seconds"] == 90
        assert doc["dashboard"] == telegram_dashboard.__version__
        assert doc["limits"] == [] and doc["hermes"] is None and doc["cron"] is None
        assert doc["theme"]["name"] == "neon" and doc["theme"]["colors"]["bar2"] == "#f550b4"


def test_encode_is_compact_utf8_that_reads_back():
    doc = build_state(24)  # a Cyrillic job name
    raw = feed.encode(doc)
    assert json.loads(raw) == doc
    assert raw.startswith(b'{"contract":1,"dashboard":"')  # no space after a colon or a comma
    assert "Утренняя сводка проекта".encode() in raw  # not escaped to \uXXXX
