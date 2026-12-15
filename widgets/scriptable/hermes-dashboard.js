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
// Each address has its own key and its own cache, named by a digest of its origin and path
// (without the query): a key goes only to the address it was given for, and a widget draws only
// its own address's document. A new address (a quick tunnel's, which changes when the tunnel
// restarts) has no key yet: the widget says "no key"; put the URL in FEED_URL and run the script
// in the app, and it asks for the key of that address.
//
// The script asks iOS for a refresh 5 minutes after each run, or at the moment the data turns
// stale when that is sooner; iOS decides when it comes, for a widget seen often every 15 to 60
// minutes, and may run it later than asked. When the feed cannot be reached, the widget draws the
// last good document with "⚠ stale", why (an HTTP status, "offline") and how long ago it came;
// with nothing cached it says "⚠ No data" and why ("no key" too), never the URL. Data older than
// two of the feed's periods is "⚠ stale" too, its mark muted: the feed stops advancing while the
// gateway's Telegram adapter is away. That is checked when the widget refreshes: between runs it
// keeps what it drew, a green mark too, and only the age moves. A wrong key gets a 404. To give
// the key again, put the URL in FEED_URL as well and run the script in the app: on the 404 it
// asks for the key.

const FEED_URL = ""; // e.g. "https://example.com/dashboard-feed"; the widget's Parameter wins
const KEY_PREFIX = "hermes-dashboard-feed-key"; // an address's Keychain entry: KEY_PREFIX-<digest>
const CACHE_PREFIX = "hermes-dashboard-feed"; // its last good document: CACHE_PREFIX-<digest>.json
const CONTRACT = 1; // the version of the feed this script reads
const REFRESH_MINUTES = 5;
const OLD_PERIODS = 2; // data older than this many of the feed's periods is stale
const MUTED_MARK = "⚪"; // the feed's mark for "unknown": stale data shows no green
// What each size has room for: lines of "Needs attention", rows of limits, the bar's width.
const LAYOUT = {
  small: { attention: 0, rows: 1, bar: 110 },
  medium: { attention: 2, rows: 4, bar: 150 },
  large: { attention: 3, rows: 10, bar: 150 },
};
const BAR_HEIGHT = 6;
const NAME_WIDTH = 92;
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
// goes to another address and a widget never draws another feed's document.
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

// FNV-1a (32 bits) over the text's UTF-16 code units, as 8 hex digits: a stable name, not a
// secret. Scriptable's API has no hash of its own.
function digestOf(text) {
  let hash = 0x811c9dc5;
  for (let i = 0; i < text.length; i += 1) {
    hash = Math.imul(hash ^ text.charCodeAt(i), 0x01000193) >>> 0;
  }
  return hash.toString(16).padStart(8, "0");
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

// The moment after which the document is old, in ms; NaN for a document with no moment.
function oldAfter(doc) {
  const at = doc.collected_at ? new Date(doc.collected_at).getTime() : NaN;
  const period = doc.period_seconds;
  if (Number.isNaN(at) || typeof period !== "number" || !(period > 0)) return NaN;
  return at + OLD_PERIODS * period * 1000;
}

// The next run asked of iOS: in REFRESH_MINUTES, or sooner at the first millisecond the drawn
// document is old, since "⚠ stale" and the muted mark are drawn only at a run. iOS decides when
// the run comes and may run it later.
function refreshAt(doc) {
  const soon = Date.now() + REFRESH_MINUTES * 60 * 1000;
  const old = doc ? oldAfter(doc) + 1 : NaN;
  return new Date(old > Date.now() && old < soon ? old : soon);
}

// ---- Drawing

function familyOf() {
  const family = config.widgetFamily;
  if (LAYOUT[family]) return family;
  if (family === "extraLarge" || family === "extraLargePortrait") return "large";
  return config.runsInWidget ? "small" : "medium";
}

// Small: the headline, the loudest row, the moment. Medium and large: the headline with the
// moment, what needs attention, the limits, the Hermes and cron line.
function drawFeed(doc, family, stale) {
  const colors = paletteOf(doc.theme);
  const small = family === "small";
  const widget = newWidget(colors);
  const head = widget.addStack();
  head.centerAlignContent();
  const mark = stale && stale.old ? MUTED_MARK : doc.mark;
  addLine(head, `${mark} ${doc.headline}`, colors.ink, 15, true);
  head.addSpacer(null);
  if (!small) addAge(head, doc.collected_at, colors.mut);
  if (stale) addStale(widget, stale, colors);
  for (const line of doc.attention.slice(0, LAYOUT[family].attention)) {
    addLine(widget, line, colors.warn, 11);
  }
  widget.addSpacer(small ? null : 4);
  const rows = rowsOf(doc);
  const room = LAYOUT[family].rows;
  const cut = !small && rows.length > room; // the last row then says how many more
  const shown = pickRows(rows, cut ? room - 1 : room);
  for (const row of shown) addRow(widget, row, colors, family);
  if (cut) addLine(widget, `+${rows.length - shown.length} more`, colors.mut, 11);
  widget.addSpacer(null);
  if (small) addAge(widget, doc.collected_at, colors.mut);
  else addFooter(widget, doc, colors);
  return widget;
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
  const widget = newWidget(colors);
  addLine(widget, "⚠ No data", colors.warn, family === "small" ? 14 : 15, true);
  addLine(widget, reason, colors.mut, 12);
  return widget;
}

function newWidget(colors) {
  const widget = new ListWidget();
  widget.backgroundColor = colors.bg;
  widget.setPadding(12, 14, 12, 14);
  widget.spacing = 2;
  return widget;
}

// The theme's colours from the feed, or the system's for "telegram" (no colours of its own).
function paletteOf(theme) {
  if (!theme || !theme.colors) return systemColors();
  const colors = {};
  for (const [token, hex] of Object.entries(theme.colors)) colors[token] = new Color(hex);
  return colors;
}

function systemColors() {
  const pair = (light, dark, a) => Color.dynamic(new Color(light, a), new Color(dark, a));
  const ink = Color.dynamic(Color.black(), Color.white());
  const bar = pair("#007aff", "#0a84ff", 1);
  const bg = Color.dynamic(Color.white(), Color.black());
  const [mut, trk] = [pair("#000000", "#ffffff", 0.65), pair("#000000", "#ffffff", 0.12)];
  const [warn, crit] = [pair("#996c0f", "#ecbf62", 1), pair("#973033", "#ea8386", 1)];
  return { bg, ink, val: ink, mut, trk, warn, crit, bar, bar2: bar };
}

function style(element, color, size, bold) {
  element.font = bold ? Font.boldSystemFont(size) : Font.systemFont(size);
  element.textColor = color;
  element.lineLimit = 1;
  element.minimumScaleFactor = 0.75;
  return element;
}

function addLine(parent, text, color, size, bold) {
  return style(parent.addText(text), color, size, bold);
}

// A moment relative to now ("12 minutes"), which iOS keeps current; nothing without a moment.
function addAge(parent, moment, color) {
  const at = moment ? new Date(moment) : null;
  if (!at || Number.isNaN(at.getTime())) return;
  style(parent.addDate(at), color, 11).applyRelativeStyle();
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
    }));
  });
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
function addRow(parent, row, colors, family) {
  const small = family === "small";
  const numbered = row.percent !== null;
  const line = parent.addStack();
  line.centerAlignContent();
  line.spacing = 6;
  const name = line.addStack();
  if (!small) name.size = new Size(NAME_WIDTH, 0);
  addLine(name, row.name, colors.ink, 12);
  name.addSpacer(null);
  if (numbered && !small) addBar(line, row, colors, LAYOUT[family].bar);
  line.addSpacer(null);
  const value = numbered ? `${row.level > 0 ? "⚠ " : ""}${row.percent}%` : row.words;
  addLine(line, value, levelColor(row, colors), 12, numbered);
  if (!numbered || !small) return;
  const under = parent.addStack();
  addBar(under, row, colors, LAYOUT.small.bar);
  under.addSpacer(null);
}

// A bar: a track of a fixed width holding a fill whose width is the share.
function addBar(parent, row, colors, width) {
  const track = parent.addStack();
  track.size = new Size(width, BAR_HEIGHT);
  track.cornerRadius = BAR_HEIGHT / 2;
  track.backgroundColor = colors.trk;
  const fill = Math.round((width * Math.min(Math.max(row.percent, 0), 100)) / 100);
  if (fill < 1) return; // a width of 0 would let the stack choose its own
  const bar = track.addStack();
  bar.size = new Size(fill, BAR_HEIGHT);
  bar.cornerRadius = BAR_HEIGHT / 2;
  const gradient = new LinearGradient();
  const level = levelColor(row, colors); // one colour for a problem, the theme's bar else
  gradient.colors = row.level > 0 ? [level, level] : [colors.bar, colors.bar2];
  gradient.locations = [0, 1];
  gradient.startPoint = new Point(0, 0.5);
  gradient.endPoint = new Point(1, 0.5);
  bar.backgroundGradient = gradient;
  track.addSpacer(null);
}

// Crit for level 2, warn for level 1, else the value's colour (the words' for a row of words).
function levelColor(row, colors) {
  if (row.level >= 2) return colors.crit;
  if (row.level === 1) return colors.warn;
  return row.percent === null ? colors.mut : colors.val;
}

// "Hermes 0.21.3 · 0.21.5 available" on the left, "Cron 27 active · 1 failing" on the right.
function addFooter(widget, doc, colors) {
  const { hermes, cron } = doc;
  const known = hermes && (hermes.running || hermes.latest);
  if (!known && !cron) return;
  const line = widget.addStack();
  if (known) {
    const running = hermes.running ? `Hermes ${hermes.running}` : "Hermes";
    const update = hermes.behind > 0 && hermes.latest ? ` · ${hermes.latest} available` : "";
    addLine(line, running + update, colors.mut, 11);
  }
  line.addSpacer(null);
  if (cron) addLine(line, cronText(cron), cron.state === "ok" ? colors.mut : colors.warn, 11);
}

function cronText(cron) {
  if (CRON_WORDS[cron.state]) return `Cron ${CRON_WORDS[cron.state]}`;
  const active = `Cron ${cron.active || 0} active`;
  return cron.failing > 0 ? `${active} · ${cron.failing} failing` : active;
}

await main();
