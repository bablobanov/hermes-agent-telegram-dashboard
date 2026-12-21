// Hermes dashboard: a Scriptable (https://scriptable.app) home-screen widget that draws the main
// screen of the Hermes Telegram dashboard from its JSON feed (contract 1).
//
// Setup: turn the plugin's feed on (a port and a key) and put HTTPS in front of it (a reverse
// proxy or a tunnel). The address must be https: the key is never sent over plain http (with
// Tailscale, `tailscale serve` or Funnel gives an https address), and no redirect is followed,
// so the key never goes on to another address. Copy this file into Scriptable, put the feed URL
// in FEED_URL and run it once in the app: it asks for the feed key and keeps it in the iOS
// Keychain for that address, never in this file, the cache or the widget. Then add a Scriptable
// widget, choose this script and put the same URL in its Parameter (or leave it empty: FEED_URL
// serves).
//
// Each address has its own key and its own cache, named by the SHA-256 of its origin and path
// (without the query), 64 hex digits, so no other address can be made to share them: a key goes
// only to the address it was given for, and a widget draws only its own address's document. A
// new address (a quick tunnel's, which changes when the tunnel restarts) has no key yet: the
// widget says "no key"; put the URL in FEED_URL and run the script in the app, and it asks for
// the key of that address.
//
// The script asks for a refresh when the feed's next document is due (its moment, a period and
// FEED_LAG_MINUTES), or at the moment the data turns stale when that is sooner, and every 5
// minutes while that document is late; iOS decides when it comes, for a widget seen often every
// 15 to 60 minutes, and may run it later than asked. When the feed cannot be reached, the widget
// draws the last good document with "⚠ stale", why (an HTTP status, "offline") and when it came;
// with nothing cached it says "⚠ No data" and why ("no key" too), never the URL. Data older than
// two of the feed's periods is "⚠ stale" too, its mark muted: the feed stops advancing while the
// gateway's Telegram adapter is away. That is checked when the widget refreshes: between runs it
// keeps what it drew, a green mark too, and only the age moves. A wrong key gets a 404. To give
// the key again, put the URL in FEED_URL as well and run the script in the app: on the 404 it
// asks for the key.

const FEED_URL = ""; // e.g. "https://example.com/dashboard-feed"; the widget's Parameter wins
// What a tap on the widget opens, e.g. "https://t.me/<your_bot>" for the chat with the agent;
// empty: a tap runs the script (Scriptable opens it, ScriptWidget draws the widget again).
const OPEN_URL = "";
const KEY_PREFIX = "hermes-dashboard-feed-key"; // an address's Keychain entry: KEY_PREFIX-<digest>
const CACHE_PREFIX = "hermes-dashboard-feed"; // its last good document: CACHE_PREFIX-<digest>.json
const CONTRACT = 1; // the version of the feed this script reads
const REFRESH_MINUTES = 5; // a retry while the feed's next document is late, or with none
const FEED_LAG_MINUTES = 2; // how long after its moment and a period the next document is out
const OLD_PERIODS = 2; // data older than this many of the feed's periods is stale
const MUTED_MARK = "⚪"; // the feed's mark for "unknown": stale data shows no green
const VERSION_MARK = "🤖"; // the Telegram screen's mark of the Hermes line
// What each size has room for: lines of "Needs attention", rows of limits, the bar's width and
// height, the width of a row's name; and its type: the headline, a row, a note (attention, the
// age, the footer), the space between lines. Large is twice as tall as medium and draws more,
// as the Telegram screen does: what works, what was not checked, each limit's time to its reset
// (in columns of their own: `value`, `reset`) and the paused jobs; its eight rows, three notes
// and two lines of the screen and the stale line fit the large widget of a 6.1" phone (310 by
// 330 points inside; the test's budget counts a line as 1.2 of its type and a flexible spacer
// as 8). `roomy`: large with ROOMY_LINES lines or fewer, the blocks' titles and bigger type.
const LAYOUT = {
  small: { attention: 0, rows: 1, bar: 110, height: 6, name: 92, head: 15, row: 12, note: 11, gap: 2 },
  medium: { attention: 2, rows: 4, bar: 150, height: 6, name: 92, head: 15, row: 12, note: 11, gap: 2 },
  large: {
    attention: 3, rows: 8, bar: 84, height: 8, name: 96, value: 52, reset: 46,
    head: 18, row: 14, note: 13, gap: 3, roomy: { head: 19, row: 15, note: 14, height: 9, gap: 4 },
  },
};
const ROOMY_LINES = 9;
const TITLES = { attention: "🛠 Needs attention", limits: "🧠 Limits used" };
// The screen's lines the feed has no fields for, taken from its text as the screen words them
// (large only): what works ("✓ Gateway ✓ Telegram …") and what was not checked ("❔ …"),
// the first line that starts with each mark.
const SCREEN_LINES = ["✓", "❔"]; // the marks only: the screen puts a no-break space after ✓
const MINUTES_PER_DAY = 24 * 60;
// The widget's background: "theme" is the theme's (for "telegram", which has no colours of its
// own, the grey of iOS's own widgets, black on Android), opaque on iOS and at ANDROID_SHADE on
// Android; "clear" is none of ours, what shows is iOS's; a number from 0 to 1 is the theme's at
// that opacity.
const BACKGROUND = "theme";
// ScriptWidget, a Scriptable-compatible widget app for Android, says "Android" here. There the
// lines go in a card with rounded corners (an Android widget is drawn square) of black the
// wallpaper shows through, the widget itself has no colour, the colours are the dark ones
// whatever the phone's theme, and a text never shrinks (`style`). Its widget of three rows
// of a home screen is medium (large starts at 300 dp tall) and draws all of large, as the
// Telegram screen, in ANDROID_FULL: type and gaps that fit the 259 by 315 dp inside the card of
// a 283 by 343 widget (a Xiaomi's, 21.12; Android's line is about 1.37 of its type, iOS's 1.19).
// A card keeps one flexible spacer, above its foot (large's blocks fixed gaps, small's row under
// the headline): a column shares its free height between its flexible spacers and the inner
// column ScriptWidget moves lines past the tenth into (Glance's weights), so with more than one
// the limits and the footer were cut short (21.12); the one left takes it all.
const ANDROID = Device.systemName() === "Android";
const ANDROID_FULL = {
  attention: 3, rows: 7, bar: 84, height: 6, name: 96, value: 52, reset: 46,
  head: 15, row: 11, note: 10.5, gap: 0, roomy: { head: 16, row: 12, note: 11, height: 7, gap: 1 },
};
const ANDROID_BLOCK_GAP = 4;
const CARD_RADIUS = 20;
// The card's opacity on Android, picked by eye on a home screen (21.12): the wallpaper shows
// through, and white type over its lightest patch is at about 2.4:1 (0.55 kept 4.5:1). No rim:
// ScriptWidget draws a border as a plate of its colour under the whole card (it greyed the card,
// 21.12) or, under a card of no plain colour, as a picture of 128 px stretched over it (some
// 6 dp thick here); and it drew a bordered card's lines in no height.
const ANDROID_SHADE = 0.35;
// The screen's words for a cron state without counts.
const CRON_WORDS = {
  unknown: "no data", unsupported: "not observed",
  stalled: "ticker silent", ticks_failing: "ticks failing",
};

async function main() {
  const parameter = args.widgetParameter;
  const url = (typeof parameter === "string" && parameter.trim()) || FEED_URL.trim();
  const names = namesOf(url); // this address's own Keychain entry and cache file
  let key = Keychain.contains(names.key) ? Keychain.get(names.key) : null;
  // Without an address there is nothing to keep a key for: the run says "no feed URL".
  if (!key && url && config.runsInApp) {
    key = await askForKey("Paste the key of your dashboard feed.", names);
  }
  let result = await fetchFeed(url, key);
  if (config.runsInApp && result.reason === "HTTP 404") {
    const again = "The feed answered 404: a wrong key or URL. Paste the key.";
    const fresh = await askForKey(again, names);
    if (fresh) result = await fetchFeed(url, fresh);
  }
  if (result.doc) saveCache(result.doc, names);
  const cached = result.doc ? null : readCache(names); // { doc, since }: the last good document
  const doc = result.doc || (cached && cached.doc);
  const family = familyOf();
  const widget = doc
    ? drawFeed(doc, family, staleOf(doc, result.reason, cached))
    : drawNoData(result.reason, family);
  widget.refreshAfterDate = refreshAt(doc);
  if (config.runsInWidget) Script.setWidget(widget);
  else await widget.presentMedium();
  Script.complete();
}

// ---- The address, the key, the feed and the cache

// The Keychain entry and the cache file of an address: each address its own, so a key never
// goes to another address and a widget never draws another feed's document. The digest is
// SHA-256 (`digestOf`, at the end of the script).
function namesOf(url) {
  const digest = digestOf(addressOf(url));
  return { digest, key: `${KEY_PREFIX}-${digest}`, cache: `${CACHE_PREFIX}-${digest}.json` };
}

// What names an address: its origin (the scheme and the host lower-cased, as they compare) and
// its path, without the query or the fragment.
function addressOf(url) {
  const bare = url.split(/[?#]/)[0];
  const at = bare.indexOf("/", bare.indexOf("//") + 2);
  return at < 0 ? bare.toLowerCase() : bare.slice(0, at).toLowerCase() + bare.slice(at);
}

async function askForKey(message, names) {
  const alert = new Alert();
  alert.title = "Hermes dashboard";
  alert.message = message;
  alert.addSecureTextField("feed key", "");
  alert.addAction("Save");
  alert.addCancelAction("Cancel");
  if ((await alert.presentAlert()) !== 0) return null;
  const key = alert.textFieldValue(0).trim();
  if (key) Keychain.set(names.key, key);
  return key || null;
}

// { doc } or { reason }: a class of failure, never an error's text (that can carry the URL).
async function fetchFeed(url, key) {
  if (!url) return { reason: "no feed URL" };
  if (!/^https:\/\//i.test(url)) return { reason: "not https" };
  if (!key) return { reason: "no key" };
  const request = new Request(url);
  request.headers = { Authorization: `Bearer ${key}` };
  request.timeoutInterval = 20;
  // Never followed: the header would go with it, to plain http or another host (a login page).
  // Returning null stops a redirect, and its 3xx becomes the reason.
  request.onRedirect = () => null;
  let body;
  try {
    body = await request.loadString();
  } catch (error) {
    return { reason: "offline" };
  }
  const status = request.response ? request.response.statusCode : 0;
  if (status !== 200) return { reason: `HTTP ${status}` };
  const doc = parse(body);
  if (!doc) return { reason: "bad JSON" };
  return doc.contract === CONTRACT ? { doc } : { reason: `contract ${doc.contract}` };
}

function parse(text) {
  try {
    const value = JSON.parse(text);
    return value && typeof value === "object" ? value : null;
  } catch (error) {
    return null;
  }
}

function cacheFile(names) {
  const files = FileManager.local();
  return { files, path: files.joinPath(files.libraryDirectory(), names.cache) };
}

// The document with the digest of the address it came from, never the address itself.
function saveCache(doc, names) {
  const { files, path } = cacheFile(names);
  files.writeString(path, JSON.stringify({ address: names.digest, doc }));
}

// The address's last good document, only when the file says it came from that address.
function readCache(names) {
  const { files, path } = cacheFile(names);
  const kept = files.fileExists(path) ? parse(files.readString(path)) : null;
  const doc = kept && kept.address === names.digest ? kept.doc : null;
  return doc && doc.contract === CONTRACT ? { doc, since: files.modificationDate(path) } : null;
}

// ---- Freshness

// { old, reason, since } for a stale document, else null: the request failed and the cache is
// drawn (its reason, when it came), or the data is older than two periods (`old`, mark muted).
function staleOf(doc, reason, cached) {
  const old = isOld(doc);
  if (!cached && !old) return null;
  return { old, reason: cached ? reason : null, since: cached ? cached.since : null };
}

// Older than OLD_PERIODS periods: the loop stopped, or the gateway's Telegram adapter is away.
// A document with no moment ("No data yet") is never old: NaN compares false.
function isOld(doc) {
  return Date.now() > oldAfter(doc);
}

// The document's moment and the feed's period, in ms; null for a document with no moment or a
// period that is not a finite number above 0.
function timingOf(doc) {
  const at = doc.collected_at ? new Date(doc.collected_at).getTime() : NaN;
  const period = doc.period_seconds;
  if (Number.isNaN(at) || !Number.isFinite(period) || !(period > 0)) return null;
  return { at, period: period * 1000 };
}

// The moment after which the document is old, in ms; NaN for a document with no moment.
function oldAfter(doc) {
  const timing = timingOf(doc);
  return timing ? timing.at + OLD_PERIODS * timing.period : NaN;
}

// The next run asked of the phone: when the feed's next document is due (FEED_LAG_MINUTES after
// its moment and a period: a run before it would draw the same data and spend the battery), or
// sooner at the first millisecond the drawn document is old, since "⚠ stale" and the muted mark
// are drawn only at a run. With the next document late, or no moment, in REFRESH_MINUTES. The
// phone decides when the run comes and may run it later.
function refreshAt(doc) {
  const now = Date.now();
  const retry = now + REFRESH_MINUTES * 60 * 1000;
  const timing = doc ? timingOf(doc) : null;
  // A moment ahead of the phone's clock (the server's and the phone's disagree) counts as now: the
  // wait is never longer than a period and the lag.
  const lag = FEED_LAG_MINUTES * 60 * 1000;
  const due = timing ? Math.min(timing.at, now) + timing.period + lag : NaN;
  const next = due > now ? due : retry;
  const old = doc ? oldAfter(doc) + 1 : NaN;
  const at = new Date(old > now && old < next ? old : next);
  return Number.isNaN(at.getTime()) ? new Date(retry) : at; // a period too long for a date
}

// ---- Drawing

function familyOf() {
  const family = config.widgetFamily;
  if (LAYOUT[family]) return family;
  if (family === "extraLarge" || family === "extraLargePortrait") return "large";
  return config.runsInWidget ? "small" : "medium";
}

// Small: the headline, the loudest row (amid the free height; on Android under the headline, as
// a card keeps one flexible spacer, see ANDROID), the moment. Medium: the headline with the
// moment, what needs attention, the limits, the Hermes and cron line (on Android: drawLarge).
// Large: drawLarge.
function drawFeed(doc, family, stale) {
  const colors = paletteOf(doc.theme);
  if (family === "large" || (ANDROID && family === "medium")) return drawLarge(doc, colors, stale);
  const small = family === "small";
  const size = LAYOUT[family];
  const { widget, body } = newWidget(colors);
  body.spacing = size.gap;
  addHead(body, doc, colors, stale, small, size);
  for (const line of doc.attention.slice(0, size.attention)) {
    addLine(body, line, colors.warn, size.note);
  }
  body.addSpacer(small && !ANDROID ? null : 4);
  addRows(body, rowsOf(doc), colors, family, size);
  body.addSpacer(null);
  if (small) addAge(body, doc.collected_at, colors.mut, size.note);
  else addFooter(body, doc, colors, family);
  return widget;
}

// Large, as the Telegram screen: the headline; "Needs attention"; what works and what was not
// checked; "Limits used", each with its time to the reset; Hermes and cron. Roomy (ROOMY_LINES
// lines or fewer of notes, screen, rows and the stale line): titles, bigger type, the blocks
// spread over the height. Else no titles, smaller type and gaps, one flexible spacer (above the
// footer): eight rows, three notes, two screen lines and the stale line fit a 6.1" phone. On
// Android in ANDROID_FULL, the roomy blocks apart by ANDROID_BLOCK_GAP (see ANDROID).
function drawLarge(doc, colors, stale) {
  const large = ANDROID ? ANDROID_FULL : LAYOUT.large;
  const rows = rowsOf(doc);
  const notes = doc.attention.slice(0, large.attention);
  const screen = screenLines(doc);
  const shown = Math.min(rows.length, large.rows);
  const roomy = notes.length + screen.length + shown + (stale ? 1 : 0) <= ROOMY_LINES;
  const size = roomy ? { ...large, ...large.roomy } : large;
  const spread = ANDROID ? ANDROID_BLOCK_GAP : null; // the gap between roomy blocks
  const { widget, body } = newWidget(colors);
  body.spacing = size.gap;
  addHead(body, doc, colors, stale, false, size);
  const block = (title, texts, color) => {
    if (!texts.length) return;
    if (roomy) body.addSpacer(spread);
    if (roomy && title) addLine(body, title, colors.ink, size.note, true);
    for (const text of texts) addLine(body, text, color, size.note);
  };
  block(TITLES.attention, notes, colors.warn);
  block(null, screen, colors.mut);
  body.addSpacer(roomy ? spread : 4);
  if (roomy) addLine(body, TITLES.limits, colors.ink, size.note, true);
  addRows(body, rows, colors, "large", size);
  body.addSpacer(null);
  addFooter(body, doc, colors, "large", size);
  return widget;
}

// The headline with its mark (muted for old data) and, but in small, the moment beside it;
// under it the line of "⚠ stale" when the data is.
function addHead(widget, doc, colors, stale, small, size) {
  const head = widget.addStack();
  head.centerAlignContent();
  const mark = stale && stale.old ? MUTED_MARK : doc.mark;
  addLine(head, `${mark} ${doc.headline}`, colors.ink, size.head, true);
  head.addSpacer(null);
  if (!small) addAge(head, doc.collected_at, colors.mut, size.note);
  if (stale) addStale(widget, stale, colors);
}

// The rows that fit the size; when not all do, the last line says how many more (not in small).
function addRows(widget, rows, colors, family, size) {
  const cut = family !== "small" && rows.length > size.rows;
  const shown = pickRows(rows, cut ? size.rows - 1 : size.rows);
  for (const row of shown) addRow(widget, row, colors, family, size);
  if (cut) addLine(widget, `+${rows.length - shown.length} more`, colors.mut, size.note);
}

// The first line of the screen's text that starts as each of SCREEN_LINES does, in that order.
function screenLines(doc) {
  const lines = typeof doc.text === "string" ? doc.text.split("\n") : [];
  return SCREEN_LINES.map((start) => lines.find((line) => line.startsWith(start))).filter(Boolean);
}

// "⚠ stale", the failure's class (a 404 is a rotated key, not an outage; never the URL) and
// when the cached document came; old data alone has the line only, its age is drawn already.
function addStale(widget, stale, colors) {
  const line = widget.addStack();
  line.spacing = 4;
  addLine(line, "⚠ stale", colors.warn, 11);
  if (stale.reason) addLine(line, stale.reason, colors.warn, 11);
  addAge(line, stale.since, colors.warn);
  line.addSpacer(null);
}

function drawNoData(reason, family) {
  const colors = systemColors();
  const { widget, body } = newWidget(colors);
  addLine(body, "⚠ No data", colors.warn, family === "small" ? 14 : 15, true);
  addLine(body, reason, colors.mut, 12);
  if (ANDROID) fillCard(body);
  return widget;
}

// The widget and what holds its lines: in Scriptable the widget itself; on Android a card with
// rounded corners and the background, over a widget of no colour and no padding.
function newWidget(colors) {
  const widget = new ListWidget();
  const fill = BACKGROUND === "clear" ? Color.clear() : colors.bg;
  const open = OPEN_URL.trim();
  if (open) widget.url = open;
  widget.spacing = 2;
  if (!ANDROID) {
    widget.backgroundColor = fill;
    widget.setPadding(12, 14, 12, 14);
    return { widget, body: widget };
  }
  widget.backgroundColor = Color.clear();
  widget.setPadding(0, 0, 0, 0);
  const card = widget.addStack();
  card.layoutVertically();
  card.backgroundColor = fill;
  card.cornerRadius = CARD_RADIUS;
  card.setPadding(12, 14, 12, 14);
  card.spacing = 2;
  return { widget, body: card };
}

// ScriptWidget sizes a stack to what it holds unless a flexible spacer stretches it: a row with
// one takes the card across the widget, one under the lines takes it down to the widget's foot.
// The feed's drawing has both (its rows, the spacer above the footer); "No data" gets them here.
function fillCard(card) {
  card.addStack().addSpacer(null);
  card.addSpacer(null);
}

// The opacity BACKGROUND gives the theme's background: the number, held to 0 to 1; else 1, on
// Android ANDROID_SHADE.
function backgroundAlpha() {
  if (Number.isFinite(BACKGROUND)) return Math.min(Math.max(BACKGROUND, 0), 1);
  return ANDROID ? ANDROID_SHADE : 1;
}

// The theme's colours from the feed, or the system's for "telegram" (no colours of its own).
function paletteOf(theme) {
  if (!theme || !theme.colors) return systemColors();
  const colors = {};
  for (const [token, hex] of Object.entries(theme.colors)) colors[token] = new Color(hex);
  if (theme.colors.bg) colors.bg = new Color(theme.colors.bg, backgroundAlpha());
  return colors;
}

// iOS's own widgets' colours, light or dark as the phone's theme; on Android the dark ones, on
// black.
function systemColors() {
  const pair = (light, dark, a) =>
    ANDROID ? new Color(dark, a) : Color.dynamic(new Color(light, a), new Color(dark, a));
  const ink = ANDROID ? Color.white() : Color.dynamic(Color.black(), Color.white());
  const bar = pair("#007aff", "#0a84ff", 1);
  const bg = pair("#ffffff", ANDROID ? "#000000" : "#1c1c1e", backgroundAlpha());
  const [mut, trk] = [pair("#000000", "#ffffff", 0.65), pair("#000000", "#ffffff", 0.12)];
  const [warn, crit] = [pair("#996c0f", "#ecbf62", 1), pair("#973033", "#ea8386", 1)];
  return { bg, ink, val: ink, mut, trk, warn, crit, bar, bar2: bar };
}

function style(element, color, size, bold) {
  element.font = bold ? Font.boldSystemFont(size) : Font.systemFont(size);
  element.textColor = color;
  element.lineLimit = 1;
  // ScriptWidget draws a text that may shrink as a picture of its own width, and the flexible
  // spacer beside it then gets no room (the age stuck to the headline): there it never shrinks.
  if (!ANDROID) element.minimumScaleFactor = 0.75;
  return element;
}

function addLine(parent, text, color, size, bold) {
  return style(parent.addText(text), color, size, bold);
}

// A moment relative to now ("12 minutes"), which iOS keeps current; on Android its time
// ("21:02"): ScriptWidget writes an age down when it draws, and the widget draws once a period.
// Nothing without a moment.
function addAge(parent, moment, color, size = 11) {
  const at = moment ? new Date(moment) : null;
  if (!at || Number.isNaN(at.getTime())) return;
  const date = style(parent.addDate(at), color, size);
  if (ANDROID) date.applyTimeStyle();
  else date.applyRelativeStyle();
}

// A row per window with its share, or per provider with its words ("login expired"). A window
// without a number says its words, or "?" as the main screen does: never a blank.
function rowsOf(doc) {
  return doc.limits.flatMap((limit) => {
    if (!limit.windows.length) {
      const words = limit.state || "";
      const level = words.startsWith("⚠") ? 1 : 0;
      return [{ name: limit.provider, percent: null, words, level }];
    }
    return limit.windows.map((window) => ({
      name: `${limit.provider} ${window.scope || window.label}`,
      percent: window.used_percent,
      words: window.note || "?",
      level: window.level,
      reset: resetWords(window.resets_at),
    }));
  });
}

// The time to a reset as the screen words it ("3h34m", "4d3h"), counted from the phone's clock:
// never earlier than the real one, to the minute under a day and to the hour from a day on, both
// rounded up; a reset already past is "0m". "" without a reset or with one that cannot be read.
function resetWords(moment) {
  const at = moment ? new Date(moment).getTime() : NaN;
  if (Number.isNaN(at)) return "";
  const minutes = Math.max(0, Math.ceil((at - Date.now()) / 60000));
  if (minutes >= MINUTES_PER_DAY) {
    const hours = Math.ceil(minutes / 60);
    const [days, rest] = [Math.floor(hours / 24), hours % 24];
    return rest ? `${days}d${rest}h` : `${days}d`;
  }
  const [hours, mins] = [Math.floor(minutes / 60), minutes % 60];
  if (hours) return mins ? `${hours}h${mins}m` : `${hours}h`;
  return `${mins}m`;
}

// The rows that fit: when not all do, the loudest (level, then share, then order) are kept, so a
// warning is never the one left out, and drawn in the document's order, so rows never jump.
function pickRows(rows, room) {
  if (rows.length <= room) return rows;
  const share = (row) => (row.percent === null ? -1 : row.percent);
  const loudest = rows
    .map((row, index) => ({ row, index }))
    .sort((a, b) => b.row.level - a.row.level || share(b.row) - share(a.row) || a.index - b.index);
  return loudest.slice(0, room).sort((a, b) => a.index - b.index).map((item) => item.row);
}

// The name, the bar, the share (or the words) at the right edge; small puts the bar under them.
// Every row holds a flexible spacer, so it is as wide as the widget and starts at its left.
function addRow(parent, row, colors, family, size = LAYOUT[family]) {
  const small = family === "small";
  const numbered = row.percent !== null;
  const line = parent.addStack();
  line.centerAlignContent();
  line.spacing = 6;
  const name = line.addStack();
  if (!small) name.size = new Size(size.name, 0);
  addLine(name, row.name, colors.ink, size.row);
  name.addSpacer(null);
  if (numbered && !small) addBar(line, row, colors, size);
  line.addSpacer(null);
  const value = numbered ? `${row.level > 0 ? "⚠ " : ""}${row.percent}%` : row.words;
  // Large's columns are for a share and its reset; words ("⚠ login expired") take the row's
  // width, as in medium, with no column held empty for a reset.
  if (family === "large" && numbered) {
    addCell(line, value, levelColor(row, colors), size.row, numbered, size.value);
    addCell(line, row.reset, colors.mut, size.note, false, size.reset);
    return;
  }
  addLine(line, value, levelColor(row, colors), size.row, numbered);
  if (!numbered || !small) return;
  const under = parent.addStack();
  addBar(under, row, colors, size);
  under.addSpacer(null);
}

// A column of a fixed width, its text at the right edge, so the rows' values line up; an empty
// text leaves the column empty.
function addCell(parent, text, color, size, bold, width) {
  const cell = parent.addStack();
  cell.size = new Size(width, 0);
  cell.addSpacer(null);
  if (text) addLine(cell, text, color, size, bold);
}

// A bar: a track of the size's width and height holding a fill whose width is the share.
function addBar(parent, row, colors, size) {
  const { bar: width, height } = size;
  const track = parent.addStack();
  track.size = new Size(width, height);
  track.cornerRadius = height / 2;
  track.backgroundColor = colors.trk;
  const fill = Math.round((width * Math.min(Math.max(row.percent, 0), 100)) / 100);
  if (fill < 1) return; // a width of 0 would let the stack choose its own
  const bar = track.addStack();
  bar.size = new Size(fill, height);
  bar.cornerRadius = height / 2;
  const gradient = new LinearGradient();
  const level = levelColor(row, colors); // one colour for a problem, the theme's bar else
  gradient.colors = row.level > 0 ? [level, level] : [colors.bar, colors.bar2];
  gradient.locations = [0, 1];
  gradient.startPoint = new Point(0, 0.5);
  gradient.endPoint = new Point(1, 0.5);
  bar.backgroundGradient = gradient;
  if (fill < width) track.addSpacer(null); // a full bar leaves no room for one
}

// Crit for level 2, warn for level 1, else the value's colour (the words' for a row of words).
function levelColor(row, colors) {
  if (row.level >= 2) return colors.crit;
  if (row.level === 1) return colors.warn;
  return row.percent === null ? colors.mut : colors.val;
}

// "🤖 Hermes 0.21.3 → 0.21.5" on the left, "Cron 27 active · 1 failing" on the right.
function addFooter(widget, doc, colors, family, size = LAYOUT[family]) {
  const { hermes, cron } = doc;
  const known = hermes && (hermes.running || hermes.latest);
  if (!known && !cron) return;
  const line = widget.addStack();
  line.spacing = 6; // a long Hermes line is cut short of the cron's, never runs into it
  if (known) addLine(line, hermesText(hermes), colors.mut, size.note);
  line.addSpacer(null);
  if (!cron) return;
  const color = cron.state === "ok" ? colors.mut : colors.warn;
  addLine(line, cronText(cron, family === "large"), color, size.note);
}

// The version as the Telegram screen words it: "🤖 Hermes 0.21.3 → 0.21.5" behind Latest,
// "🤖 Hermes 0.21.5 ✓" on it, the running version alone else.
function hermesText(hermes) {
  const head = `${VERSION_MARK} Hermes${hermes.running ? ` ${hermes.running}` : ""}`;
  if (hermes.behind > 0 && hermes.latest) return `${head} → ${hermes.latest}`;
  return hermes.behind === 0 && hermes.running ? `${head} ✓` : head;
}

// "Cron 27 active · 1 failing"; with `paused` (large) the paused jobs too, as the screen counts
// them: "Cron 36 active · 9 paused".
function cronText(cron, paused) {
  if (CRON_WORDS[cron.state]) return `Cron ${CRON_WORDS[cron.state]}`;
  const parts = [`Cron ${cron.active || 0} active`];
  if (paused && cron.paused > 0) parts.push(`${cron.paused} paused`);
  if (cron.failing > 0) parts.push(`${cron.failing} failing`);
  return parts.join(" · ");
}

// ---- SHA-256 (FIPS 180-4), the name of an address: Scriptable's API has no hash of its own, and
// a short one can be made to collide (a second address picked to share the first one's key).

// The round constants and the initial hash value (FIPS 180-4, 4.2.2 and 5.3.3).
const SHA256_K = [
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];
const SHA256_INIT = [
  0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
];

// SHA-256 of the text's UTF-8 bytes, as 64 hex digits.
function digestOf(text) {
  const words = paddedWords(utf8Bytes(text));
  const hash = SHA256_INIT.slice();
  for (let at = 0; at < words.length; at += 16) compress(hash, words.slice(at, at + 16));
  return hash.map((word) => (word >>> 0).toString(16).padStart(8, "0")).join("");
}

// The UTF-8 bytes of a string of UTF-16 code units, by hand: encodeURIComponent throws on a lone
// surrogate, which here is U+FFFD, as TextEncoder writes it.
function utf8Bytes(text) {
  const bytes = [];
  for (let i = 0; i < text.length; i += 1) {
    let code = text.codePointAt(i);
    if (code > 0xffff) i += 1; // a surrogate pair: one code point, two units
    else if (code >= 0xd800 && code <= 0xdfff) code = 0xfffd; // a lone surrogate
    if (code < 0x80) bytes.push(code);
    else if (code < 0x800) bytes.push(0xc0 | (code >> 6), 0x80 | (code & 0x3f));
    else if (code < 0x10000) bytes.push(0xe0 | (code >> 12), ...tail(code, 2));
    else bytes.push(0xf0 | (code >> 18), ...tail(code, 3));
  }
  return bytes;
}

// The last `count` bytes of a code point's UTF-8: six bits each, high bits first.
function tail(code, count) {
  const out = [];
  for (let shift = (count - 1) * 6; shift >= 0; shift -= 6) {
    out.push(0x80 | ((code >> shift) & 0x3f));
  }
  return out;
}

// The bytes as 32-bit big-endian words, padded (FIPS 180-4, 5.1.1): a 1 bit, zeros to 448 bits
// of the last block, then the length in bits as 64 bits.
function paddedWords(bytes) {
  const length = bytes.length;
  const words = new Array((((length + 8) >> 6) + 1) * 16).fill(0);
  bytes.forEach((byte, i) => {
    words[i >> 2] |= byte << (24 - (i % 4) * 8);
  });
  words[length >> 2] |= 0x80 << (24 - (length % 4) * 8);
  words[words.length - 2] = Math.floor(length / 0x20000000); // the bit length's high word
  words[words.length - 1] = (length * 8) | 0;
  return words;
}

// One 16-word block into the running hash (FIPS 180-4, 6.2.2); all sums modulo 2^32.
function compress(hash, block) {
  const w = schedule(block);
  let [a, b, c, d, e, f, g, h] = hash;
  for (let t = 0; t < 64; t += 1) {
    const s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
    const t1 = (h + s1 + ((e & f) ^ (~e & g)) + SHA256_K[t] + w[t]) | 0;
    const s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
    const t2 = (s0 + ((a & b) ^ (a & c) ^ (b & c))) | 0;
    [h, g, f, e, d, c, b, a] = [g, f, e, (d + t1) | 0, c, b, a, (t1 + t2) | 0];
  }
  [a, b, c, d, e, f, g, h].forEach((word, i) => {
    hash[i] = (hash[i] + word) | 0;
  });
}

// The block's 64-word message schedule (FIPS 180-4, 6.2.2 step 1).
function schedule(block) {
  const w = block.slice();
  for (let t = 16; t < 64; t += 1) {
    const s0 = rotr(w[t - 15], 7) ^ rotr(w[t - 15], 18) ^ (w[t - 15] >>> 3);
    const s1 = rotr(w[t - 2], 17) ^ rotr(w[t - 2], 19) ^ (w[t - 2] >>> 10);
    w[t] = (w[t - 16] + s0 + w[t - 7] + s1) | 0;
  }
  return w;
}

function rotr(x, n) {
  return (x >>> n) | (x << (32 - n));
}

await main();
