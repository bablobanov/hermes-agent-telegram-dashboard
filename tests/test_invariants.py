"""The five properties the catalog review (hermes-agent#122408) checked by hand, pinned here so
a later change cannot undo one of them quietly:

1. in plugin mode the bot token is never read; delivery goes through the gateway's adapter
2. no port unless the owner sets ``feed`` with a valid key; then feed_server.py only, on 127.0.0.1
3. ``drift_command`` runs as a list of arguments, never through a shell
4. state is written through the engine's ``PluginState`` only (``HERMES_HOME/plugin-data/``)
5. nothing outlives a disable: the one task is spawned through ``ctx.spawn_task``

Four more since 0.9.0 (the cron sources and the traffic probe), numbered 6 to 9 below
their tests; 6 widened and 10 and 11 added in 0.10.0 (the rules line reads ``state.db``; no
invisible character), 12 in 0.10.1 (no word of the screen becomes a link or a command), 13 in
0.11.0 (the memory section reads the notebooks, the queue and the log, and writes nothing), 14
in 1.1.0 (issue #16: the usage facade's answers kept in the record are read field by field) and
15 (the plain edits keep to the engine's pacing of the chat: no ``finalize``, nothing of its
slot touched), 16 in 1.1.1 (no raw Bot API call; the engine's bot read for its id only) and 17
(``disk.py`` makes one call, ``shutil.disk_usage``, and opens, writes, runs and logs nothing);
2 narrowed in 1.1.3 (the feed of the phone widgets: a loopback server, off by default).

These read the plugin's source. The live behaviour behind each is exercised elsewhere:
``test_probe_screen.py`` and ``test_probe_plugin.py`` (delivery through the adapter, the record
through the state object, one task across reconnects), ``test_collect.py`` (the drift command).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from probe_fakes import PLUGIN_DIR

ENTRY = PLUGIN_DIR / "__init__.py"
PACKAGE = PLUGIN_DIR / "telegram_dashboard"
# The cron path (a separate bot, ``python -m telegram_dashboard``) owns its own token and its own
# Bot API client; the plugin must not reach either.
CRON_ONLY_MODULES = ("__main__", "telegram_api", "delivery")
# The one module that may listen (property 2, 1.1.3), and what no other module may name: its
# server's internals (the plugin reaches them through ``FeedServer`` only) and the standard
# library's servers.
FEED_SERVER = PACKAGE / "feed_server.py"
FEED_SERVER_INTERNALS = frozenset({"_Server", "_Handler"})
STDLIB_SERVERS = frozenset({"HTTPServer", "ThreadingHTTPServer", "TCPServer", "ThreadingTCPServer"})


def _plugin_sources() -> list[tuple[Path, str]]:
    files = [ENTRY, *sorted(PACKAGE.glob("*.py"))]
    return [(path, path.read_text(encoding="utf-8")) for path in files]


def _code_only(source: str) -> str:
    """The source without docstrings and comments: prose may name what code must not do."""
    tree = ast.parse(source)
    lines = source.splitlines()
    drop: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            doc = node.body[0] if node.body else None
            if isinstance(doc, ast.Expr) and isinstance(doc.value, ast.Constant):
                drop.update(range(doc.lineno - 1, doc.end_lineno or doc.lineno))
    kept = [line.split("#", 1)[0] for i, line in enumerate(lines) if i not in drop]
    return "\n".join(kept)


def test_plugin_mode_never_reads_the_bot_token() -> None:
    entry = _code_only(ENTRY.read_text(encoding="utf-8"))
    assert not re.search(r"token", entry, re.IGNORECASE)
    # The only environment the entry reads: its own settings, the engine home and the engine's
    # TERMINAL_CWD (a path, for the rules line's sandbox case, 0.10.0).
    env_names = re.findall(r"os\.environ\.get\((\w+)", entry)
    allowed = {"ENV_HOME", "ENV_TERMINAL_CWD", "env_name"}
    assert env_names and set(env_names) <= allowed, env_names
    assert not re.search(r"\.env\b|dotenv", entry)
    # Delivery is the adapter's job: no Bot API client of its own in the entry ...
    assert not re.search(r"\b(import telegram|urllib|http\.client|requests|aiohttp|httpx)\b", entry)
    # ... and the cron-path modules that carry one are never imported by the plugin, neither
    # by an import statement nor by name through importlib (DASHBOARD_MODULES).
    for name in CRON_ONLY_MODULES:
        assert not re.search(rf"(import|from)\s+[\w.]*\b{name}\b", entry), name
        assert f'"{name}"' not in entry and f"'{name}'" not in entry, name


def test_the_plugin_listens_on_no_port() -> None:
    """Every source but ``feed_server.py``, whose one listener the next test pins."""
    for path, source in _plugin_sources():
        if path == FEED_SERVER:
            continue
        code = _code_only(source)
        assert not re.search(r"\bimport socket\b|\bfrom socket\b", code), path.name
        assert not re.search(r"http\.server|start_server|aiohttp\.web|\.listen\(|\.bind\(", code), (
            path.name
        )


def _name(node: ast.AST) -> str:
    """The name a call or a base class is written with: ``X`` or the last part of ``a.X``."""
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else ""


def _is_super_init(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "__init__"
        and isinstance(node.func.value, ast.Call)
        and _name(node.func.value.func) == "super"
    )


def _server_constructions(tree: ast.Module) -> list[ast.Call]:
    """Every call that makes a standard-library server: one by its name, or the
    ``super().__init__`` of a class derived from one."""
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and {_name(b) for b in node.bases} & STDLIB_SERVERS:
            calls += [c for c in ast.walk(node) if isinstance(c, ast.Call) and _is_super_init(c)]
        elif isinstance(node, ast.Call) and _name(node.func) in STDLIB_SERVERS:
            calls.append(node)
    return calls


def _identifiers(source: str) -> set[str]:
    """Every name, attribute, imported name and string constant: a class reached through
    ``getattr`` or ``REQUIRED_API`` is a string."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.alias):
            found.update(node.name.split("."))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
    return found


def test_only_the_feed_server_binds_and_only_to_loopback() -> None:
    """Property 2 since 1.1.3: ``feed_server.py`` alone makes a server, at ``(HOST, port)`` with
    ``HOST`` the loopback address and assigned once; it binds nothing itself. No other module
    names its server's internals or a standard-library server, nor imports ``socketserver``."""
    from telegram_dashboard import feed_server

    assert feed_server.HOST == "127.0.0.1"
    source = FEED_SERVER.read_text(encoding="utf-8")
    tree = ast.parse(source)
    addresses = [ast.unparse(call.args[0]) for call in _server_constructions(tree) if call.args]
    assert addresses == ["(HOST, port)"], addresses
    stores = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
    assert [n.id for n in stores].count("HOST") == 1
    code = _code_only(source)
    assert not re.search(r"\bimport socket\b|\bfrom socket\b|\.listen\(|\.bind\(", code)
    assert not re.search(r"server_address\s*=[^=]", code)
    forbidden = FEED_SERVER_INTERNALS | STDLIB_SERVERS | {"socketserver"}
    for path, other in _plugin_sources():
        if path != FEED_SERVER:
            assert not _identifiers(other) & forbidden, path.name


def test_the_drift_command_runs_as_argv_without_a_shell() -> None:
    source = (PACKAGE / "collect.py").read_text(encoding="utf-8")
    calls = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("Popen", "run", "call", "check_output", "check_call")
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
    ]
    assert calls, "collect.py runs the drift command through subprocess"
    for call in calls:
        keywords = {kw.arg for kw in call.keywords}
        assert "shell" not in keywords
        first = call.args[0] if call.args else None
        # ``list(argv)`` for the drift command; ``taskkill`` below it is a literal list too.
        assert isinstance(first, ast.Call | ast.List), ast.dump(first) if first else first
    assert "shell=True" not in source
    for path, code in _plugin_sources():
        assert "os.system(" not in code, path.name


def test_state_goes_through_the_engine_s_plugin_state_only() -> None:
    entry = _code_only(ENTRY.read_text(encoding="utf-8"))
    # The entry writes nothing to disk itself: the record is ``ctx.state.set`` (the engine puts
    # it under HERMES_HOME/plugin-data/<namespace>/state.json), the reads are the collectors'.
    assert not re.search(r"\bopen\(|write_text|write_bytes|mkdir|unlink|rename|shutil", entry)
    assert re.search(r"state\.set\(STATE_KEY", entry)
    assert "plugin-data" in ENTRY.read_text(encoding="utf-8")


def test_the_one_task_is_spawned_through_the_context_and_nothing_else() -> None:
    entry = _code_only(ENTRY.read_text(encoding="utf-8"))
    assert entry.count("spawn_task(") == 1
    assert not re.search(r"create_task\(|ensure_future\(|Thread\(|Timer\(|atexit|signal\.", entry)
    # threading for one lock only, the registry's (issue #12): register() runs on the engine's
    # load worker thread, wire() on the gateway loop. No thread is started.
    assert re.findall(r"threading\.\w+", entry) == ["threading.Lock"]
    assert not re.search(r"from threading import|import threading as", entry)
    assert not re.search(r"subprocess|Popen", entry)


def test_a_bot_token_variable_is_never_a_source_key(monkeypatch) -> None:
    """Ilya's amendment of 29.09 to the subscription plan: an external limit source may name the
    variable its key lives in, but never one that holds the bot token, or the plugin would read
    the token after all (property 1 above).

    The list: the engine's Telegram adapter reads ``TELEGRAM_BOT_TOKEN`` (v2026.9.14:
    ``plugins/platforms/telegram/adapter.py:6645``, ``:6655``, ``gateway/config.py:350``); the
    cron path of this dashboard reads ``HERMES_DASHBOARD_BOT_TOKEN``; and any ``*_BOT_TOKEN``, in
    any case, for safety."""
    import json
    from datetime import UTC, datetime

    from telegram_dashboard import external
    from telegram_dashboard.__main__ import _DEFAULT_TOKEN_ENV

    assert {"TELEGRAM_BOT_TOKEN", _DEFAULT_TOKEN_ENV} == external.BOT_TOKEN_VARIABLES
    secret = "123456789:AAE-planted-bot-secret-for-this-test-only"
    now = datetime(2026, 9, 29, tzinfo=UTC)
    calls: list[object] = []

    def get(*args: object) -> tuple[int, bytes]:
        calls.append(args)
        return 200, b"{}"

    names = (
        "TELEGRAM_BOT_TOKEN",
        "HERMES_DASHBOARD_BOT_TOKEN",
        "SOME_BOT_TOKEN",
        "telegram_bot_token",
        "Other_Bot_Token",
    )
    for name in names:
        monkeypatch.setenv(name, secret)
        (source,) = external.read_sources([{"url": "http://127.0.0.1:18080/u", "key_env": name}])
        assert source.problem == "key_env names a bot token variable", name
        item = external.fetch_item(source, now=now, get=get)
        assert secret not in json.dumps(item)
    # An entry built by hand, past the settings check, is refused just the same.
    forged = external.Source(1, "http://127.0.0.1:18080/u", "TELEGRAM_BOT_TOKEN", 20.0)
    item = external.fetch_item(forged, now=now, get=get)
    assert calls == [] and item["reason"] == "key_env names a bot token variable"


# ----------------------------------------------------------------------------- 0.9.0, cron sources
#
# Four more properties for 0.9.0 (plan of 01.10): the run history is read-only at the
# connection and at the statement, nothing under HERMES_HOME/cron is ever written, the entry
# registers nothing but the platform handler and the one task, and the traffic probe reads
# the adapter's counters without calling anything on it.

CRON_SOURCE_MODULES = ("cron_jobs.py", "cron_frequency.py", "cron_runs.py", "telegram_traffic.py")


def test_the_runs_database_is_opened_read_only_and_query_only() -> None:
    """6. Two SQLite files are ever opened, executions.db (0.9.0) and state.db (0.10.0, the rules
    line), both through the one ``sqlite3.connect`` in ``cron_runs.open_readonly``: mode=ro in
    the URI, uri=True, PRAGMA query_only right after; no write statement, no sqlite3 CLI."""
    sources = _plugin_sources()
    assert any(path.name == "cron_runs.py" for path, _ in sources)
    for path, source in sources:
        code = _code_only(source)
        if path.name == "context_files.py":
            assert "sqlite3.connect" not in code and "open_readonly(" in code
            assert not re.search(r"\b(INSERT|UPDATE|DELETE|CREATE|DROP|VACUUM|ALTER)\b", code)
            assert not re.search(r"journal_mode|\.commit\(|executescript|immutable", code)
            assert "subprocess" not in code
            continue
        if path.name != "cron_runs.py":
            assert "sqlite3" not in code, path.name
            continue
        calls = [
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "sqlite3.connect"
        ]
        assert len(calls) == 1
        (call,) = calls
        assert {kw.arg for kw in call.keywords} >= {"uri", "timeout"}
        assert any(
            isinstance(kw.value, ast.Constant) and kw.value.value is True
            for kw in call.keywords
            if kw.arg == "uri"
        )
        assert "?mode=ro" in code and "PRAGMA query_only = 1" in code
        assert not re.search(r"\b(INSERT|UPDATE|DELETE|CREATE|DROP|VACUUM|ALTER|REPLACE)\b", code)
        assert not re.search(r"journal_mode|\.commit\(|executescript|immutable=1", code)
        assert "state.db" not in code and "subprocess" not in code


def test_the_cron_sources_never_write_under_the_engine_home_and_never_reach_the_network() -> None:
    """7. jobs.json, the ticker stamps and the database are read; nothing under HERMES_HOME/cron
    is ever written, renamed or removed, and the new modules import no network client (the
    words themselves may appear: ``cron_jobs`` names ``socket`` in an error-kind pattern)."""
    clients = r"urllib|http\.client|requests|aiohttp|httpx|socket"
    for name in CRON_SOURCE_MODULES:
        code = _code_only((PACKAGE / name).read_text(encoding="utf-8"))
        assert not re.search(
            r"write_text|write_bytes|\.open\((\"|')[wax]|mkdir|unlink|rename\(|os\.replace"
            r"|shutil|os\.remove",
            code,
        ), name
        assert not re.search(rf"\b(import|from)\s+({clients})\b", code), name


def test_the_rules_line_reads_and_never_writes_logs_text_or_reaches_the_network() -> None:
    """10. The rules line (0.10.0) reads the engine's prompts and the agent's context files:
    nothing is written, renamed or removed anywhere, no network client is imported, and the
    one log call names an exception class, never a prompt, a file's text or a path."""
    code = _code_only((PACKAGE / "context_files.py").read_text(encoding="utf-8"))
    assert not re.search(
        r"write_text|write_bytes|\.open\(|mkdir|unlink|rename\(|os\.replace|shutil|os\.remove",
        code,
    )
    clients = r"urllib|http\.client|requests|aiohttp|httpx|socket"
    assert not re.search(rf"\b(import|from)\s+({clients})\b", code)
    log_calls = re.findall(r"logger\.\w+\((.*)\)", code)
    assert log_calls == ['"rules: config.yaml not read (%s)", type(exc).__name__'], log_calls


def test_the_memory_section_reads_only_logs_nothing_and_reaches_no_network() -> None:
    """13. The memory section (0.11.0) reads the agent's notebooks, its approval queue and the
    tail of the engine's errors log: every file is opened to read bytes, nothing is written,
    renamed or removed, no database is opened, no network client is imported, and nothing is
    logged at all, so no text of a notebook, a pending write or a log line can reach a log."""
    code = _code_only((PACKAGE / "memory.py").read_text(encoding="utf-8"))
    assert not re.search(
        r"write_text|write_bytes|mkdir|unlink|rename\(|os\.replace|shutil|os\.remove|sqlite3",
        code,
    )
    assert re.findall(r"\.open\(([^)]*)\)", code) == ['"rb"']
    clients = r"urllib|http\.client|requests|aiohttp|httpx|socket"
    assert not re.search(rf"\b(import|from)\s+({clients})\b", code)
    assert not re.search(r"\blogg(er|ing)\b", code)


def test_the_plugin_registers_no_hook_tool_middleware_or_command() -> None:
    """8. The catalog entry says ``no tools or hooks`` (provides_hooks: [], provides_tools: []):
    the entry asks the context for a platform handler factory and a task, nothing else."""
    entry = _code_only(ENTRY.read_text(encoding="utf-8"))
    assert not re.search(r"register_(hook|tool|middleware|command|locale)", entry)
    assert entry.count("register_platform_handler(") == 1


def test_the_traffic_probe_reads_attributes_and_calls_no_adapter_method() -> None:
    """9. The adapter's four counters and its public send gate are read as attributes of the
    object; the probe calls nothing
    on it, so a renamed attribute is no data, never an exception in the adapter."""
    source = (PACKAGE / "telegram_traffic.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    probe = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "probe_adapter"
    )
    allowed = {"getattr", "isinstance", "all", "Probe", "_age", "time.monotonic"}
    for node in ast.walk(probe):
        if isinstance(node, ast.Call):
            assert ast.unparse(node.func) in allowed, ast.unparse(node)


def test_the_plugin_folder_carries_no_invisible_character() -> None:
    """11. The catalog's validator scans the plugin for invisible Unicode (a literal BOM, zero
    width and bidirectional marks) and warns; 0.10.0 once shipped two literal U+FEFF where the
    escape was meant. Every file of the plugin folder, escapes only."""
    invisible = {0xFEFF, 0x200B, 0x200C, 0x200D, 0x2060, 0x00AD}
    invisible |= set(range(0x202A, 0x202F)) | set(range(0x2066, 0x206A))
    for path in sorted(PLUGIN_DIR.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        assert not [c for c in text if ord(c) in invisible], path.name


# Telegram's own rules for the entities it finds in a word (invariant 12).
_ENTITIES = {
    "link": re.compile(r"[\w-]+\.[^\W\d_]{2,}(?![\w])"),
    "url": re.compile(r"://"),
    "command": re.compile(r"(?<![\w/])/\w"),
    "mention": re.compile(r"(?<!\w)@\w{3,}"),
    "hashtag": re.compile(r"(?<!\w)#\w+"),
    "cashtag": re.compile(r"(?<![\w$])\$[A-Z]{1,8}(?!\w)"),
}


def test_no_word_of_the_screen_becomes_a_link_a_command_a_mention_or_a_hashtag() -> None:
    """12. Telegram turns words into entities by itself, ``parse_mode=HTML`` or not: a word
    ending in a top-level domain into a link (``AGENTS.md`` opened a site in the window of
    07.10), a ``/word`` into a command a tap sends to the chat the dashboard lives in (``/new``
    would reset that chat's session), ``@word`` and ``#word`` into a mention and a hashtag. Every
    demo state as HTML, outside ``<code>`` (where Telegram finds none), holds none of them, and
    neither do the forms Telegram finds inside a longer word, which a cron job's name or a reason
    could carry. The detectors are Telegram's rules, not the renderer's."""
    import html as html_module

    from telegram_dashboard.render import render_dashboard, to_telegram_html
    from telegram_dashboard.states import PERIOD_SECONDS, all_states

    screens = [
        render_dashboard(s.snapshot, now=s.now, delivery=s.delivery, period_seconds=PERIOD_SECONDS)
        for s in all_states()
    ]
    # Review of 0.10.1: a command or a domain inside a word, a digit after the slash, a digit name.
    screens.append(
        "- Cron send /new-session: failing\n> x ./new · -/new · /2fa · see x.com/y · 2.ai · "
        "AGENTS.md/ · state.db. · https://api.example.org/bot/x"
    )
    checked = 0
    for number, text in enumerate(screens, start=1):
        markup = to_telegram_html(text)
        shown = html_module.unescape(
            re.sub(r"<[^>]+>", " ", re.sub(r"<code>.*?</code>", " ", markup))
        )
        for name, pattern in _ENTITIES.items():
            assert not pattern.findall(shown), (number, name, pattern.findall(shown))
        checked += markup.count("<code>")
    assert checked >= 12  # AGENTS.md (25, 26), /new (26), state.db (8) and the nine forms above


def test_no_word_of_the_rich_screen_becomes_a_link_a_command_a_mention_or_a_hashtag() -> None:
    """12, the rich form (0.12.0): every demo state, and the forms of the test above as cron job
    names and schedules in each of the three parts of the cron table (the active, the paused,
    the done), hold no entity outside ``<code>``."""
    import html as html_module
    from dataclasses import replace
    from datetime import timedelta

    from telegram_dashboard.rich import to_telegram_rich
    from telegram_dashboard.schema import CronJob, CronSummary
    from telegram_dashboard.states import PERIOD_SECONDS, all_states

    states = all_states()
    markups = [
        to_telegram_rich(s.snapshot, now=s.now, delivery=s.delivery, period_seconds=PERIOD_SECONDS)
        for s in states
    ]
    forms = ("send /new-session", "x ./new", "-/new", "/2fa", "see x.com/y", "2.ai")
    forms += ("AGENTS.md/", "state.db.", "https://api.example.org/b", "@someone", "#tag x")
    forms += ("report-#weekly", "backup-@ilya", "deploy/#ops", "watch $BTC", "$@user", "@#alerts")
    last = states[-1]
    past = (last.now - timedelta(days=2)).isoformat()
    places = ("active", "paused", "done")
    jobs = tuple(
        CronJob(
            f"t{i}",
            form,
            places[i % 3],
            schedule=form,
            next_run_at=past,
            last_run_at=past,
            paused_past_due=places[i % 3] == "paused",
        )
        for i, form in enumerate(forms)
    )
    cron = CronSummary("ok", active=4, paused=4, jobs=jobs)
    markups.append(to_telegram_rich(replace(last.snapshot, cron=cron), now=last.now))
    for number, markup in enumerate(markups, start=1):
        assert markup is not None, number
        shown = html_module.unescape(
            re.sub(r"<[^>]+>", " ", re.sub(r"<code>.*?</code>", " ", markup))
        )
        for name, pattern in _ENTITIES.items():
            assert not pattern.findall(shown), (number, name, pattern.findall(shown))
    # Every name; the schedules of the active jobs, all in ``Other`` (1.0.0: the paused and the
    # done rows show none, a named frequency's header says how often instead).
    assert markups[-1].count("<code>") == len(forms) + 6


# ----------------------------------------------------------------------------- 1.1.0, issue #16


def test_the_facade_s_answer_is_read_by_field_and_its_secrets_stay_out_of_the_record() -> None:
    """14. The usage facade's providers keep their last answer in the plugin's record
    (``facade_cache``, issue #16). Of a snapshot ``limits.py`` reads only the fields the screen
    uses, each by name: never the account's principal (``identity``), the whole answer (``raw``)
    or the details (a credit balance and the like), and of an exception only its class, never
    its text. A snapshot carrying all of them, an exception and a token-looking string leave
    none of it in the record, not even a token planted in a field that IS read (the reason,
    the plan): those are cleaned before they are kept (B1 review M2)."""
    import json
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from telegram_dashboard.limits import Cadence, build_limits_payload

    code = _code_only((PACKAGE / "limits.py").read_text(encoding="utf-8"))
    read = set(re.findall(r'getattr\(\w+, "(\w+)"', code))
    snapshot_fields = {"available", "unavailable_reason", "source", "fetched_at", "plan", "windows"}
    assert read == snapshot_fields | {"label", "used_percent", "reset_at"}, read
    assert not re.search(r"\.(identity|raw|details)\b|\bvars\(|__dict__|asdict\(", code)
    assert not re.search(r"str\(exc\)|\{exc\}|exc\.args|repr\(exc\)", code)

    planted = "sk-ant-oat01-PLANTEDfakeTOKENforThisInvariant00"
    now = datetime(2026, 11, 6, 9, 0, tzinfo=UTC)

    def fetch(provider: str) -> object:
        if provider == "openai-codex":
            raise RuntimeError(f"refresh failed with {planted}")
        return SimpleNamespace(
            available=True,
            unavailable_reason=f"refused for {planted}",
            source="oauth_usage_api",
            fetched_at=now,
            plan=f"Max {planted}",
            windows=(SimpleNamespace(label="5h", used_percent=12.0, reset_at=None),),
            identity="principal@example.invalid",
            raw={"access_token": planted},
            details={"credits": "99.10"},
            access_token=planted,
        )

    caches: dict[str, object] = {}
    build_limits_payload(lambda: fetch, Cadence(caches, now, 300.0, 600.0))

    stored = json.dumps(caches)
    assert '"used_percent": 12.0' in stored and '"reason": "RuntimeError"' in stored
    for text in ("sk-ant-oat01", "PLANTED", "principal@", "99.10", "credits", "access_token"):
        assert text not in stored, text


# ------------------------------------------------------------------------- 1.1.0, the chat's slot


def test_the_plugin_keeps_to_the_engine_s_pacing_of_the_chat() -> None:
    """15. The engine paces each chat's sends and edits through one shared slot (telegram
    adapter, #116312) and holds back an interim ``edit_message`` while a reply in the same chat
    has it; the plugin takes that as a deferred edit and tries again on its next tick. Its plain
    edits never get past the slot: no ``finalize`` (the engine never holds back a final edit)
    and nothing of the slot itself, read or written. ``_edit_text`` is not gated by the slot:
    it neither waits for it nor arms it."""
    entry = ENTRY.read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(entry)):
        if isinstance(node, ast.Call):
            assert all(kw.arg != "finalize" for kw in node.keywords), ast.unparse(node)
    assert not re.search(r"outbound_slot|_slot_secs|_slot_until", _code_only(entry))


# ------------------------------------------------------------------- 1.1.1, no raw Bot API call


def test_the_plugin_makes_no_raw_bot_api_call() -> None:
    """16. The review of the catalog entry asked to remove the engine bot's raw call
    (``_bot.do_api_request``), which goes past the adapter's per-chat slot and flood handling.
    The entry's code names neither that call nor a Bot API method by its wire name: every send
    and edit goes through the adapter's verbs. The prose may still say what 1.1.0 did."""
    code = _code_only(ENTRY.read_text(encoding="utf-8"))
    for name in ("do_api_request", "sendRichMessage", "editMessageText", "rich_message"):
        assert name not in code, name


def test_the_engine_s_bot_is_read_for_its_id_only() -> None:
    """16, the rest of it. The adapter's private ``_bot`` is named once, as ``BOT_ATTRIBUTE``,
    and used only in ``_bot_id``, which reads ``BOT_ID_ATTRIBUTE`` (``id``) off it: no method of
    the bot is reached, typed (``send_message``, ``pin_chat_message``) or raw. No module of the
    package the tick imports names the bot or the raw call."""
    tree = ast.parse(ENTRY.read_text(encoding="utf-8"))
    named = [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and n.value == "_bot"]
    assigned = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Assign)
        and [getattr(target, "id", None) for target in n.targets] == ["BOT_ATTRIBUTE"]
    ]
    assert len(named) == 1 and len(assigned) == 1 and assigned[0].value is named[0]
    assert not any(isinstance(n, ast.Attribute) and n.attr == "_bot" for n in ast.walk(tree))
    users = {
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(isinstance(n, ast.Name) and n.id == "BOT_ATTRIBUTE" for n in ast.walk(function))
    }
    assert users == {"_bot_id"}
    bot_id = next(
        f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == "_bot_id"
    )
    reads = [
        ast.unparse(n)
        for n in ast.walk(bot_id)
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "getattr"
    ]
    assert reads == [
        "getattr(getattr(live, BOT_ATTRIBUTE, None), BOT_ID_ATTRIBUTE, None)",
        "getattr(live, BOT_ATTRIBUTE, None)",
    ]
    modules = ("collect", "compat", "freshness", "render", "telegram_traffic")
    for name in modules:
        source = _code_only((PACKAGE / f"{name}.py").read_text(encoding="utf-8"))
        assert "do_api_request" not in source and "_bot" not in source, name


def test_the_disk_line_makes_one_read_only_call_and_nothing_else() -> None:
    """17. The disk line's module (1.1.1) asks the system one thing, the free space of the
    partition the profile home lies on (``shutil.disk_usage``): no file is opened, nothing is
    written, renamed or removed, no command runs, no network client is imported and the module
    logs nothing (a failure it does not foresee is the collector's, ``collect._disk_guarded``)."""
    source = (PACKAGE / "disk.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = {
        alias.name if isinstance(node, ast.Import) else node.module or ""
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    assert imported == {
        "__future__",
        "math",
        "shutil",
        "collections.abc",
        "pathlib",
        "typing",
        "compat",
        "schema",
    }
    attributes = {
        f"{node.value.id}.{node.attr}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
        if node.value.id in ("shutil", "os", "Path", "subprocess")
    }
    assert attributes == {"shutil.disk_usage"}
    code = _code_only(source)
    assert not re.search(r"open\(|write_|mkdir|unlink|rename|subprocess|logg(er|ing)", code)
