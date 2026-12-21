// A fake of the Scriptable API (https://scriptable.app/docs) that runs a widget script in Node.
//
//   node tests/scriptable_stub.mjs <script.js> <dir>
//
// <dir>/runs.json lists the runs. A run is a phone: a widget family (null: run in the app), the
// widget's parameter, the Keychain, the HTTP answers in order, the answers to alerts, and its
// clock (`now`, ISO 8601; the real time when the stub starts if not given), and its system
// (`system`, what `Device.systemName()` answers: "iOS" if not given; ScriptWidget, a
// Scriptable-compatible app for Android, answers "Android"). The script runs
// `times` times on that phone (files and Keychain kept, the clock moved `minutes_between` between
// runs), each time in a fresh vm context with recording fakes as its globals and a `Date` that
// stands still at the phone's clock (`Date.now()`, `new Date()`); a file's modification date is
// that clock when it was written. Instead of `times`, `steps` lists the invocations, each with its
// own `family`, `widget_parameter` and `feed_url` over the run's: several widgets of one phone,
// and the app, sharing its Keychain and its files. Out, on stdout: one JSON array, per run its
// errors, the requests, the Keychain writes, the Keychain and the files as the run leaves them, and
// per invocation the widget as a tree, its texts and dates, the alerts, what was presented, its own
// requests and Keychain writes.
//
// An HTTP answer is a status with a body file, `{ offline: true }`, or a redirect
// (`{ status: 302, redirect: "<url>" }`). A redirect goes as the docs of `Request.onRedirect`
// say: without the function it is followed, with the request's headers, and the next answer is
// the one to the request it leads to; with it, the function gets the request about to be made
// and returns it (or another) to follow it, or null to stop, and the request then completes
// with the redirect's own status and an empty body. Only the first request's function is asked,
// for every redirect in a row.
//
// The fakes have the members the docs list and no other: reading or setting any other member,
// setting a read-only one, or a value of a type the docs do not take is an error of the run.
// A member the docs list that a widget has no use for is left out, and is an error too.
// Node built-ins only.

import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const NODE = Symbol("node");
const RUN_LIMIT_MS = 2000;
const FEED_URL_LINE = /^const FEED_URL = "[^"\n]*";/m;
const HEX = /^#?([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i;
// Color's static colours, as UIKit defines them.
const NAMED_COLORS = {
  black: "000000", blue: "0000ff", brown: "996633", clear: "000000", cyan: "00ffff",
  darkGray: "555555", gray: "808080", green: "00ff00", lightGray: "aaaaaa", magenta: "ff00ff",
  orange: "ff8000", purple: "800080", red: "ff0000", white: "ffffff", yellow: "ffff00",
};
const WEIGHTS = ["black", "bold", "heavy", "light", "medium", "regular", "semibold", "thin", "ultraLight"];
const SIZED_FONTS = [
  ...WEIGHTS.flatMap((w) => [`${w}SystemFont`, `${w}MonospacedSystemFont`, `${w}RoundedSystemFont`]),
  "italicSystemFont",
  "systemFont",
];
const STYLED_FONTS = ["body", "callout", "caption1", "caption2", "footnote", "headline",
  "largeTitle", "subheadline", "title1", "title2", "title3"];
const PRESENTS = ["presentSmall", "presentMedium", "presentLarge", "presentExtraLarge",
  "presentExtraLargePortrait", "presentAccessoryCircular", "presentAccessoryInline",
  "presentAccessoryRectangular"];

const isObject = (v) => v !== null && typeof v === "object";
const isKind = (v, kind) => isObject(v) && isObject(v[NODE]) && v[NODE].kind === kind;
const isDate = (v) => Object.prototype.toString.call(v) === "[object Date]" && !Number.isNaN(v.getTime());
const isNumber = (v) => typeof v === "number" && Number.isFinite(v);

// What a property or an argument takes: true, or the words for what it wants.
const want = {
  string: (v) => typeof v === "string" || "a string",
  number: (v) => isNumber(v) || "a finite number",
  bool: (v) => typeof v === "boolean" || "a boolean",
  fn: (v) => typeof v === "function" || "a function",
  any: () => true,
  date: (v) => isDate(v) || "a valid Date",
  unit: (v) => (isNumber(v) && v >= 0 && v <= 1) || "a number from 0 to 1",
  spacer: (v) => v === null || isNumber(v) || "a number, or null for a flexible spacer",
  headers: (v) => (isObject(v) && Object.values(v).every((s) => typeof s === "string"))
    || "a dictionary of strings",
  colors: (v) => (Array.isArray(v) && v.length > 0 && v.every((c) => isKind(c, "Color")))
    || "an array of Color",
  locations: (v) => (Array.isArray(v) && v.every((n) => isNumber(n) && n >= 0 && n <= 1))
    || "an array of numbers from 0 to 1",
  kind: (kind) => (v) => isKind(v, kind) || `a ${kind}`,
};

function shown(v) {
  if (isObject(v) && isObject(v[NODE])) return v[NODE].kind;
  return v === null ? "null" : `${typeof v} ${JSON.stringify(v)}`;
}

function check(run, where, test, value) {
  const verdict = test(value);
  if (verdict !== true) run.fail(`${where}: wants ${verdict}, got ${shown(value)}`);
}

function unknown(run, kind, key) {
  run.fail(`${kind}.${String(key)}: not a member of the fake, which has only what the Scriptable docs list`);
}

// An instance: documented settable props (checked), read-only props, methods; nothing else.
function make(run, kind, spec, node = {}) {
  node.kind = kind;
  node.props = node.props || {};
  const props = spec.props || {};
  const readonly = spec.readonly || {};
  const methods = spec.methods || {};
  const target = { [NODE]: node };
  return new Proxy(target, {
    get(_, key) {
      if (typeof key === "symbol") return target[key];
      if (Object.hasOwn(props, key)) return node.props[key];
      if (Object.hasOwn(readonly, key)) return readonly[key](node);
      if (Object.hasOwn(methods, key)) return (...args) => methods[key](node, ...args);
      if (key === "then") return undefined; // asked by await, not by the script
      unknown(run, kind, key);
      return undefined;
    },
    set(_, key, value) {
      if (typeof key !== "symbol" && Object.hasOwn(props, key)) {
        check(run, `${kind}.${key}`, props[key], value);
        node.props[key] = value;
      } else if (Object.hasOwn(readonly, key)) {
        run.fail(`${kind}.${key} is read-only`);
      } else {
        unknown(run, kind, key);
      }
      return true;
    },
  });
}

// A global class: its documented constructor (or none) and statics; nothing else.
function klass(run, kind, construct, statics = {}) {
  function Fake(...args) {
    if (!new.target) run.fail(`${kind} called without new`);
    if (!construct) {
      run.fail(`${kind} has no constructor in the docs`);
      return {};
    }
    return construct(...args);
  }
  return new Proxy(Fake, {
    get(target, key) {
      if (typeof key === "symbol" || key === "prototype") return target[key];
      if (Object.hasOwn(statics, key)) return statics[key];
      unknown(run, kind, key);
      return undefined;
    },
    set(_, key) {
      run.fail(`${kind}.${String(key)} cannot be set`);
      return true;
    },
  });
}

const TEXT_PROPS = {
  font: want.kind("Font"), textColor: want.kind("Color"), textOpacity: want.unit,
  lineLimit: want.number, minimumScaleFactor: want.unit, shadowColor: want.kind("Color"),
  shadowOffset: want.kind("Point"), shadowRadius: want.number, url: want.string,
};
const ALIGN_TEXT = {
  leftAlignText: (n) => { n.align = "left"; },
  centerAlignText: (n) => { n.align = "center"; },
  rightAlignText: (n) => { n.align = "right"; },
};
const BACKGROUND_PROPS = {
  backgroundColor: want.kind("Color"), backgroundGradient: want.kind("LinearGradient"),
  spacing: want.number, url: want.string,
};

function elements(run) {
  const text = (value) => make(run, "WidgetText", {
    props: { text: want.string, ...TEXT_PROPS }, methods: ALIGN_TEXT,
  }, { type: "text", props: { text: value } });
  const date = (value) => make(run, "WidgetDate", {
    props: { date: want.date, ...TEXT_PROPS },
    methods: {
      ...ALIGN_TEXT,
      applyDateStyle: (n) => { n.style = "date"; },
      applyOffsetStyle: (n) => { n.style = "offset"; },
      applyRelativeStyle: (n) => { n.style = "relative"; },
      applyTimerStyle: (n) => { n.style = "timer"; },
      applyTimeStyle: (n) => { n.style = "time"; },
    },
  }, { type: "date", props: { date: value } });
  const spacer = (length) => make(run, "WidgetSpacer", { props: { length: want.spacer } },
    { type: "spacer", props: { length } });
  const container = (kind) => ({
    addText: (n, value) => add(n, `${kind}.addText(text)`, want.string, value, text),
    addDate: (n, value) => add(n, `${kind}.addDate(date)`, want.date, value, date),
    addSpacer: (n, length) => add(n, `${kind}.addSpacer(length)`, want.spacer, length, spacer),
    addStack: (n) => add(n, "", want.any, undefined, stack),
    setPadding: (n, ...edges) => {
      if (edges.length !== 4 || !edges.every(isNumber)) run.fail(`${kind}.setPadding: wants four numbers`);
      n.padding = edges;
    },
    useDefaultPadding: (n) => { n.padding = null; },
  });
  const add = (n, where, test, value, build) => {
    check(run, where, test, value);
    const element = build(value);
    n.children.push(element);
    return element;
  };
  const stack = () => make(run, "WidgetStack", {
    props: { ...BACKGROUND_PROPS, borderColor: want.kind("Color"), borderWidth: want.number,
      cornerRadius: want.number, size: want.kind("Size") },
    methods: {
      ...container("WidgetStack"),
      layoutHorizontally: (n) => { n.layout = "h"; },
      layoutVertically: (n) => { n.layout = "v"; },
      topAlignContent: (n) => { n.align = "top"; },
      centerAlignContent: (n) => { n.align = "center"; },
      bottomAlignContent: (n) => { n.align = "bottom"; },
    },
  }, { type: "stack", layout: "h", children: [] });
  return { container };
}

function device(spec, dir) {
  const files = new Map();
  const clock = spec.now == null ? Date.now() : Date.parse(spec.now);
  const errors = Number.isNaN(clock) ? [`now: not a time: ${spec.now}`] : [];
  return {
    spec, dir, files, errors, requests: [], keychainSets: [], clock,
    keychain: { ...(spec.keychain || {}) },
    answers: [...(spec.answers || [])],
    alertAnswers: [...(spec.alert_answers || [])],
  };
}

// The phone's clock as the script's `Date`: it stands still at `ms` for one invocation.
function frozenDate(ms) {
  return class extends Date {
    constructor(...args) {
      if (args.length === 0) super(ms);
      else super(...args);
    }

    static now() {
      return ms;
    }
  };
}

function fakes(phone, inv) {
  const run = { fail: (message) => phone.errors.push(message) };
  const inApp = inv.view.family === null;
  const { container } = elements(run);
  const color = (hex, alpha) => {
    check(run, "new Color(hex)", (v) => (typeof v === "string" && HEX.test(v)) || "a hex colour", hex);
    if (alpha !== undefined) check(run, "new Color(hex, alpha)", want.unit, alpha);
    let digits = String(hex).replace("#", "").toLowerCase();
    if (digits.length === 3) digits = [...digits].map((d) => d + d).join("");
    const own = digits.length === 8 ? parseInt(digits.slice(6), 16) / 255 : 1;
    return colorOf({ hex: digits.slice(0, 6), alpha: alpha === undefined ? own : alpha });
  };
  const colorOf = (node) => make(run, "Color", {
    readonly: {
      hex: (n) => n.hex, red: (n) => parseInt(n.hex.slice(0, 2), 16) / 255,
      green: (n) => parseInt(n.hex.slice(2, 4), 16) / 255, blue: (n) => parseInt(n.hex.slice(4, 6), 16) / 255,
      alpha: (n) => n.alpha,
    },
  }, { ...node });
  const colorStatics = Object.fromEntries(Object.entries(NAMED_COLORS).map(([name, hex]) =>
    [name, () => colorOf({ hex, alpha: name === "clear" ? 0 : 1 })]));
  colorStatics.dynamic = (light, dark) => {
    check(run, "Color.dynamic(lightColor)", want.kind("Color"), light);
    check(run, "Color.dynamic(darkColor)", want.kind("Color"), dark);
    return colorOf({ hex: "000000", alpha: 1, dynamic: true, light, dark });
  };
  const font = (name, size) => make(run, "Font", {}, { name, size });
  const fontStatics = {
    ...Object.fromEntries(SIZED_FONTS.map((name) => [name, (size) => {
      check(run, `Font.${name}(size)`, (v) => (isNumber(v) && v > 0) || "a size above 0", size);
      return font(name, size);
    }])),
    ...Object.fromEntries(STYLED_FONTS.map((name) => [name, () => font(name, null)])),
  };
  const pair = (kind, a, b) => (x, y) => {
    check(run, `new ${kind}(${a})`, want.number, x);
    check(run, `new ${kind}(${b})`, want.number, y);
    return make(run, kind, { props: { [a]: want.number, [b]: want.number } }, { props: { [a]: x, [b]: y } });
  };
  const ListWidget = klass(run, "ListWidget", () => {
    const widget = make(run, "ListWidget", {
      props: { ...BACKGROUND_PROPS, addAccessoryWidgetBackground: want.bool,
        backgroundStyle: want.string, refreshAfterDate: want.date },
      methods: {
        ...container("ListWidget"),
        ...Object.fromEntries(PRESENTS.map((name) => [name, (n) => {
          if (!inApp) run.fail(`ListWidget.${name} in a widget: the widget is set with Script.setWidget`);
          inv.presented.push(name);
          inv.widget = widget;
          return Promise.resolve();
        }])),
      },
    }, { type: "widget", children: [] });
    return widget;
  });
  const LinearGradient = klass(run, "LinearGradient", () => make(run, "LinearGradient", {
    props: { colors: want.colors, locations: want.locations, startPoint: want.kind("Point"),
      endPoint: want.kind("Point") },
  }));
  return {
    Date: frozenDate(phone.clock),
    ListWidget,
    LinearGradient,
    WidgetStack: klass(run, "WidgetStack", null),
    WidgetText: klass(run, "WidgetText", null),
    WidgetDate: klass(run, "WidgetDate", null),
    Color: klass(run, "Color", color, colorStatics),
    Font: klass(run, "Font", (name, size) => {
      check(run, "new Font(name)", want.string, name);
      check(run, "new Font(size)", want.number, size);
      return font(name, size);
    }, fontStatics),
    Size: klass(run, "Size", pair("Size", "width", "height")),
    Point: klass(run, "Point", pair("Point", "x", "y")),
    Request: klass(run, "Request", (url) => request(run, phone, url)),
    Keychain: klass(run, "Keychain", null, keychain(run, phone)),
    FileManager: klass(run, "FileManager", null, { local: () => fileManager(run, phone) }),
    Alert: klass(run, "Alert", () => alert(run, phone, inv, inApp)),
    Device: klass(run, "Device", null, { systemName: () => phone.spec.system ?? "iOS" }),
    Script: klass(run, "Script", null, {
      setWidget: (widget) => {
        check(run, "Script.setWidget(widget)", want.kind("ListWidget"), widget);
        inv.setWidget += 1;
        inv.widget = widget;
      },
      complete: () => { inv.completed += 1; },
      name: () => "hermes-dashboard",
    }),
    config: make(run, "config", {
      readonly: {
        runsInApp: () => inApp, runsInWidget: () => !inApp, runsInAccessoryWidget: () => false,
        runsInActionExtension: () => false, runsWithSiri: () => false,
        runsInNotification: () => false, runsFromHomeScreen: () => false,
        widgetFamily: () => inv.view.family,
      },
    }),
    args: make(run, "args", {
      readonly: {
        widgetParameter: () => (inApp ? null : inv.view.widget_parameter ?? null),
        all: () => [], fileURLs: () => [], images: () => [], length: () => 0,
        notification: () => null, plainTexts: () => [], queryParameters: () => ({}),
        shortcutParameter: () => null, siriShortcutArguments: () => ({}), urls: () => [],
        widgetAction: () => null,
      },
    }),
  };
}

function request(run, phone, url) {
  check(run, "new Request(url)", want.string, url);
  // `to`: where this send goes, the request's own URL and headers or a redirect's.
  const answer = (n, parse, to) => {
    const p = n.props;
    phone.requests.push({ url: to.url, method: p.method ?? null, headers: { ...(to.headers || {}) },
      timeout: p.timeoutInterval ?? null });
    const next = phone.answers.shift();
    if (!next) {
      run.fail("Request: a request the run did not plan");
      return Promise.reject(new Error("no answer planned"));
    }
    if (next.offline) {
      // The message names the URL, as the system's does: the script must not show it.
      return Promise.reject(new Error(`The Internet connection appears to be offline. (${to.url})`));
    }
    if (next.redirect) {
      const target = redirected(run, phone, n, { url: next.redirect, headers: to.headers });
      if (target) return answer(n, parse, target);
    }
    const body = next.body ? fs.readFileSync(path.join(phone.dir, next.body), "utf8") : "";
    n.response = { url: to.url, statusCode: next.status, mimeType: "application/json",
      textEncodingName: "utf-8", headers: {}, cookies: [] };
    if (!parse) return Promise.resolve(body);
    try {
      return Promise.resolve(JSON.parse(body));
    } catch (error) {
      return Promise.reject(error);
    }
  };
  const own = (n) => ({ url: n.props.url, headers: n.props.headers });
  return make(run, "Request", {
    props: { url: want.string, method: want.string, headers: want.headers, body: want.any,
      timeoutInterval: want.number, allowInsecureRequest: want.bool, onRedirect: want.fn },
    readonly: { response: (n) => n.response ?? null },
    methods: {
      loadString: (n) => answer(n, false, own(n)),
      loadJSON: (n) => answer(n, true, own(n)),
    },
  }, { props: { url } });
}

// Where a redirect leads, as the docs of `onRedirect` say: followed with the same headers when
// the first request has no function; else the request the function returns, or null (stopped).
function redirected(run, phone, n, target) {
  const hook = n.props.onRedirect;
  if (typeof hook !== "function") return target;
  const next = request(run, phone, target.url);
  if (target.headers) next.headers = { ...target.headers };
  const chosen = hook(next);
  if (chosen === null) return null;
  if (!isKind(chosen, "Request")) {
    run.fail(`Request.onRedirect: wants a Request or null back, got ${shown(chosen)}`);
    return null;
  }
  return { url: chosen.url, headers: chosen.headers };
}

function keychain(run, phone) {
  const name = (where, key) => check(run, where, want.string, key);
  return {
    contains: (key) => { name("Keychain.contains(key)", key); return Object.hasOwn(phone.keychain, key); },
    get: (key) => {
      name("Keychain.get(key)", key);
      if (!Object.hasOwn(phone.keychain, key)) throw new Error(`Keychain has no ${key}`);
      return phone.keychain[key];
    },
    set: (key, value) => {
      name("Keychain.set(key)", key);
      check(run, "Keychain.set(value)", want.string, value);
      phone.keychain[key] = value;
      phone.keychainSets.push([key, value]);
    },
    remove: (key) => { name("Keychain.remove(key)", key); delete phone.keychain[key]; },
  };
}

function fileManager(run, phone) {
  const where = (name, value) => check(run, `FileManager.${name}`, want.string, value);
  return make(run, "FileManager", {
    methods: {
      documentsDirectory: () => "/local/Documents",
      libraryDirectory: () => "/local/Library",
      cacheDirectory: () => "/local/Library/Caches",
      temporaryDirectory: () => "/local/tmp",
      joinPath: (_, a, b) => {
        where("joinPath(lhsPath)", a);
        where("joinPath(rhsPath)", b);
        return `${a.replace(/\/$/, "")}/${b}`;
      },
      fileExists: (_, p) => { where("fileExists(filePath)", p); return phone.files.has(p); },
      readString: (_, p) => {
        where("readString(filePath)", p);
        if (!phone.files.has(p)) throw new Error(`no file at ${p}`);
        return phone.files.get(p).content;
      },
      writeString: (_, p, content) => {
        where("writeString(filePath)", p);
        where("writeString(content)", content);
        phone.files.set(p, { content, modified: new Date(phone.clock) });
      },
      modificationDate: (_, p) => {
        where("modificationDate(filePath)", p);
        return phone.files.get(p)?.modified ?? null;
      },
      remove: (_, p) => { where("remove(filePath)", p); phone.files.delete(p); },
    },
  });
}

function alert(run, phone, inv, inApp) {
  const field = (secure) => (n, placeholder, text) => {
    check(run, "Alert.addTextField(placeholder)", want.string, placeholder);
    check(run, "Alert.addTextField(text)", want.string, text);
    n.fields.push({ secure, placeholder, text });
    return make(run, "TextField", {});
  };
  const action = (n, name, title) => {
    check(run, `Alert.${name}(title)`, want.string, title);
    n.actions.push(title);
  };
  const present = (via) => (n) => {
    if (!inApp) run.fail("Alert presented in a widget: nobody can answer it there");
    const answer = phone.alertAnswers.shift();
    if (!answer) run.fail("Alert: an alert the run did not plan");
    n.values = answer ? answer.fields : [];
    inv.alerts.push({ title: n.props.title ?? null, message: n.props.message ?? null, via,
      fields: n.fields.map(({ secure, placeholder }) => ({ secure, placeholder })),
      actions: n.actions, cancel: n.cancel ?? null });
    return Promise.resolve(answer ? answer.action : -1);
  };
  return make(run, "Alert", {
    props: { title: want.string, message: want.string },
    methods: {
      addAction: (n, title) => action(n, "addAction", title),
      addDestructiveAction: (n, title) => action(n, "addDestructiveAction", title),
      addCancelAction: (n, title) => {
        check(run, "Alert.addCancelAction(title)", want.string, title);
        n.cancel = title;
      },
      addTextField: field(false),
      addSecureTextField: field(true),
      textFieldValue: (n, index) => {
        check(run, "Alert.textFieldValue(index)", want.number, index);
        return n.values?.[index] ?? n.fields[index]?.text ?? "";
      },
      present: present("present"),
      presentAlert: present("presentAlert"),
      presentSheet: present("presentSheet"),
    },
  }, { fields: [], actions: [] });
}

// The widget as plain data.
function colorOut(c) {
  if (!isKind(c, "Color")) return null;
  const n = c[NODE];
  if (n.dynamic) return `dynamic(${colorOut(n.light)},${colorOut(n.dark)})`;
  const alpha = n.alpha === 1 ? "" : Math.round(n.alpha * 255).toString(16).padStart(2, "0");
  return `#${n.hex}${alpha}`;
}

function pairOut(v, a, b) {
  return isObject(v) && isObject(v[NODE]) ? [v[NODE].props[a], v[NODE].props[b]] : null;
}

function fontOut(f) {
  if (!isKind(f, "Font")) return null;
  return f[NODE].size === null ? f[NODE].name : `${f[NODE].name}(${f[NODE].size})`;
}

function gradientOut(phone, g) {
  if (!isKind(g, "LinearGradient")) return null;
  const p = g[NODE].props;
  if (!p.colors || !p.locations || p.colors.length !== p.locations.length) {
    phone.errors.push("LinearGradient: colors and locations must both be set, as many of each");
  }
  return { colors: (p.colors || []).map(colorOut), locations: p.locations ?? null,
    start: pairOut(p.startPoint, "x", "y"), end: pairOut(p.endPoint, "x", "y") };
}

function out(phone, element) {
  const n = element[NODE];
  const p = n.props;
  const text = {
    color: colorOut(p.textColor), font: fontOut(p.font), lines: p.lineLimit ?? null,
    scale: p.minimumScaleFactor ?? null,
  };
  if (n.type === "text") return { type: "text", text: p.text, ...text };
  if (n.type === "date") return { type: "date", date_ms: p.date.getTime(), style: n.style ?? "date", ...text };
  if (n.type === "spacer") return { type: "spacer", length: p.length };
  const box = {
    type: n.type, background: colorOut(p.backgroundColor), spacing: p.spacing ?? null,
    gradient: gradientOut(phone, p.backgroundGradient), padding: n.padding ?? null,
    children: n.children.map((child) => out(phone, child)),
  };
  if (n.type === "widget") {
    return { ...box, url: p.url ?? null,
      refresh_after_ms: isDate(p.refreshAfterDate) ? p.refreshAfterDate.getTime() : null };
  }
  const border = p.borderColor ? [colorOut(p.borderColor), p.borderWidth ?? null] : null;
  return { ...box, layout: n.layout, size: pairOut(p.size, "width", "height"),
    radius: p.cornerRadius ?? null, border };
}

function walk(node, type, into = []) {
  if (node.type === type) into.push(node);
  for (const child of node.children || []) walk(child, type, into);
  return into;
}

function within(promise, ms) {
  let timer;
  const limit = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`still running after ${ms} ms`)), ms);
  });
  return Promise.race([promise, limit]).finally(() => clearTimeout(timer));
}

async function invoke(phone, code, view) {
  const inv = { view, setWidget: 0, completed: 0, presented: [], alerts: [], widget: null };
  const started = phone.clock;
  const [requested, written] = [phone.requests.length, phone.keychainSets.length];
  try {
    await within(code.runInContext(vm.createContext(fakes(phone, inv))), RUN_LIMIT_MS);
  } catch (error) {
    phone.errors.push(`uncaught: ${error && error.message ? error.message : String(error)}`);
  }
  const widget = inv.widget ? out(phone, inv.widget) : null;
  return {
    started_ms: started, set_widget: inv.setWidget, completed: inv.completed,
    presented: inv.presented, alerts: inv.alerts, widget,
    requests: phone.requests.slice(requested), keychain_sets: phone.keychainSets.slice(written),
    texts: widget ? walk(widget, "text").map((t) => t.text) : [],
    dates: widget ? walk(widget, "date") : [],
  };
}

// The script in an async function, as Scriptable runs it: its top level may await.
const compiled = new Map();
function compile(source, scriptPath) {
  if (!compiled.has(source)) {
    compiled.set(source, new vm.Script(`(async () => {\n${source}\n})()`, { filename: path.basename(scriptPath) }));
  }
  return compiled.get(source);
}

// The invocations of a run: its `steps` over the run's own family, parameter and FEED_URL, else
// the run's own `times` times.
function stepsOf(spec) {
  const own = { family: spec.family, widget_parameter: spec.widget_parameter, feed_url: spec.feed_url };
  if (!Array.isArray(spec.steps)) return Array.from({ length: spec.times ?? 1 }, () => own);
  return spec.steps.map((step) => ({ ...own, ...step }));
}

// The script as one invocation runs it: with the step's FEED_URL when it gives one.
function scriptOf(phone, view, source, scriptPath) {
  let text = source;
  if (view.feed_url != null) {
    if (!FEED_URL_LINE.test(source)) phone.errors.push('the script has no line `const FEED_URL = "…";`');
    text = source.replace(FEED_URL_LINE, `const FEED_URL = ${JSON.stringify(view.feed_url)};`);
  }
  return compile(text, scriptPath);
}

async function runPhone(spec, dir, source, scriptPath) {
  const phone = device(spec, dir);
  const invocations = [];
  for (const [i, view] of stepsOf(spec).entries()) {
    if (i > 0) phone.clock += (spec.minutes_between ?? 0) * 60000;
    invocations.push(await invoke(phone, scriptOf(phone, view, source, scriptPath), view));
  }
  if (phone.answers.length) phone.errors.push(`${phone.answers.length} planned answer(s) never asked for`);
  if (phone.alertAnswers.length) phone.errors.push(`${phone.alertAnswers.length} planned alert answer(s) never used`);
  return {
    name: spec.name, errors: phone.errors, requests: phone.requests,
    keychain_sets: phone.keychainSets, keychain: phone.keychain,
    files: Object.fromEntries([...phone.files].map(([p, f]) => [p, f.content])),
    invocations,
  };
}

async function main() {
  const [scriptPath, dir] = process.argv.slice(2);
  if (!scriptPath || !dir) {
    process.stderr.write("usage: node scriptable_stub.mjs <script.js> <dir with runs.json>\n");
    process.exitCode = 2;
    return;
  }
  const source = fs.readFileSync(scriptPath, "utf8");
  const plan = JSON.parse(fs.readFileSync(path.join(dir, "runs.json"), "utf8"));
  const reports = [];
  for (const spec of plan) reports.push(await runPhone(spec, dir, source, scriptPath));
  process.stdout.write(JSON.stringify(reports));
}

main().catch((error) => {
  process.stderr.write(`${error && error.stack ? error.stack : String(error)}\n`);
  process.exitCode = 1;
});
