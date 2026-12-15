"""The palettes of the widget themes (1.1.3), copied from the Telegram widget mode of ``main``.

Pinned: the five themes and their order; ``telegram`` has no colours of its own; every palette
carries every token the widget reads; the derived tokens are those ``main`` derives; a theme
that is not one of the five is the default, said in a WARNING, whatever its type.
"""

from __future__ import annotations

import logging

import pytest

from telegram_dashboard import palettes

LOGGER = "hermes.plugins.telegram_dashboard_probe"


def test_themes_are_the_widget_themes():
    assert palettes.THEMES == ("telegram", "midnight", "ember", "mono", "neon")


def test_telegram_has_no_colours():
    assert palettes.colours("telegram") is None


def test_every_palette_has_every_token():
    for name in palettes.PALETTES:
        assert set(palettes.colours(name)) == set(palettes.TOKENS)


def test_derived_tokens_follow_main():
    assert palettes.colours("neon")["bar2"] == "f550b4"
    assert palettes.colours("ember")["alw"] == "4e3819"
    assert palettes.colours("midnight")["on"] == "0f121e"
    assert palettes.colours("midnight")["trk"] == palettes.mix("ebeaf5", "191d2e", 0.10)


def test_an_unknown_theme_falls_back_with_a_warning(caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert palettes.valid_theme("sunset") == "telegram"
        assert palettes.valid_theme(7) == "telegram"
    assert "theme is not one of" in caplog.text
    assert caplog.records[0].getMessage().startswith("feed: theme is not one of ")
    assert caplog.records[0].getMessage().endswith("; using telegram")


def test_a_known_theme_passes_in_any_case_and_an_empty_one_is_the_default_silently(
    caplog: pytest.LogCaptureFixture,
):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert palettes.valid_theme(" Neon ") == "neon"
        assert palettes.valid_theme(None) == "telegram"
        assert palettes.valid_theme("  ") == "telegram"
    assert caplog.records == []
