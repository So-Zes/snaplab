// SnapLab widget for Scriptable (https://scriptable.app). Made by SnapLab for one widget link.
// One script can serve several widgets: put another widget link (https://…/widget/….json) in the widget's
// Parameter field. Your phone must be connected to Tailscale for the widget to refresh.
// The link only shows this card and cannot change anything. Revoke it in SnapLab when you no longer need it.
const LINK = "__SNAPLAB_WIDGET_URL__";
const NAME = "__SNAPLAB_WIDGET_TITLE__";
const LANG = "__SNAPLAB_LANG__";
const TEXT = {
  en: { offline: "Not connected. Is Tailscale on?", gone: "This card was removed or the link was revoked.", updated: "Updated", never: "No data yet" },
  ja: { offline: "つながっていません。Tailscale はオンですか？", gone: "このカードは消されたか、リンクが取り消されました。", updated: "更新", never: "まだデータがありません" },
  ru: { offline: "Нет связи. Tailscale включён?", gone: "Карточка удалена или ссылка отозвана.", updated: "Обновлено", never: "Данных пока нет" },
}[LANG] || {};

const param = (args.widgetParameter || "").trim();
const url = /^https:\/\//.test(param) ? param : LINK;
const fm = FileManager.local();
const cacheFile = fm.joinPath(fm.documentsDirectory(), "snaplab-widget-" + url.replace(/[^A-Za-z0-9]/g, "").slice(-24) + ".json");
const family = config.widgetFamily || "medium";

const ink = Color.dynamic(new Color("#16171B"), new Color("#F3F3F5"));
const muted = Color.dynamic(new Color("#5B5F68"), new Color("#A3A6B0"));
const bg = Color.dynamic(new Color("#FFFFFF"), new Color("#17181E"));
const track = Color.dynamic(new Color("#ECE5E0"), new Color("#2A2C35"));
const TONES = { good: ["#0C7C5D", "#2BC596"], warn: ["#A66500", "#F4B23B"], bad: ["#B4235A", "#FF6FA0"], accent: ["#E0182D", "#FF3B4E"] };
const tone = (t, fallback) => (TONES[t] ? Color.dynamic(new Color(TONES[t][0]), new Color(TONES[t][1])) : fallback);

async function load() {
  let data = null, stale = false, gone = false;
  try {
    const req = new Request(url + (url.includes("?") ? "&" : "?") + "t=" + Date.now());
    req.timeoutInterval = 15;
    req.headers = { Accept: "application/json" };
    const j = await req.loadJSON();
    if (req.response && req.response.statusCode === 404) gone = true;
    else if (j && j.v) { data = j; fm.writeString(cacheFile, JSON.stringify(j)); }
    else stale = true;
  } catch (e) { stale = true; }
  if (!data && fm.fileExists(cacheFile)) { try { data = JSON.parse(fm.readString(cacheFile)); } catch (e) { data = null; } }
  return { data, stale, gone };
}

function bar(width, height, pct, color) {
  const dc = new DrawContext();
  dc.size = new Size(width, height); dc.opaque = false; dc.respectScreenScale = true;
  const r = height / 2;
  const back = new Path(); back.addRoundedRect(new Rect(0, 0, width, height), r, r);
  dc.addPath(back); dc.setFillColor(track); dc.fillPath();
  const w = Math.max(height, width * Math.max(0, Math.min(100, pct)) / 100);
  if (pct > 0) { const p = new Path(); p.addRoundedRect(new Rect(0, 0, w, height), r, r); dc.addPath(p); dc.setFillColor(color); dc.fillPath(); }
  return dc.getImage();
}

function text(stack, value, font, color, lines) {
  const t = stack.addText(String(value == null ? "" : value));
  t.font = font; t.textColor = color || ink;
  if (lines) t.lineLimit = lines;
  t.minimumScaleFactor = 0.6;
  return t;
}

function header(w, d, accent) {
  const row = w.addStack(); row.centerAlignContent(); row.spacing = 6;
  if (d.icon) text(row, d.icon, Font.systemFont(13));
  text(row, (d.card && d.card.title) || d.title || NAME, Font.semiboldSystemFont(13), accent, 1);
}

function body(w, d, accent) {
  const c = d.card || {}, big = family === "large" || family === "extraLarge" || family === "extraLargePortrait";
  const max = family === "small" ? 3 : big ? 9 : 4;
  if (c.type === "stat") {
    const row = w.addStack(); row.bottomAlignContent(); row.spacing = 4;
    text(row, c.value, Font.boldRoundedSystemFont(family === "small" ? 30 : 36), tone(c.tone, ink), 1);
    if (c.unit) text(row, c.unit, Font.mediumSystemFont(14), muted, 1);
    if (c.note) text(w, c.note, Font.systemFont(12), muted, 2);
  } else if (c.type === "progress") {
    text(w, Math.round(c.value || 0) + "%", Font.boldRoundedSystemFont(family === "small" ? 30 : 34), ink, 1);
    w.addSpacer(4);
    const img = w.addImage(bar(family === "small" ? 120 : 280, 8, c.value || 0, tone(c.tone, accent)));
    img.imageSize = new Size(family === "small" ? 120 : 280, 8);
    if (c.note) { w.addSpacer(4); text(w, c.note, Font.systemFont(12), muted, 2); }
  } else if (c.type === "list") {
    (c.items || []).slice(0, max).forEach((it) => {
      const row = w.addStack(); row.spacing = 6; row.centerAlignContent();
      const mark = typeof it.done === "boolean" ? (it.done ? "✓" : "○") : "•";
      text(row, mark, Font.systemFont(12), it.done ? muted : tone(it.tone, accent));
      text(row, it.text, Font.systemFont(13), it.done ? muted : ink, 1);
      if (it.meta && family !== "small") { row.addSpacer(); text(row, it.meta, Font.systemFont(11), muted, 1); }
    });
    if (!(c.items || []).length) text(w, TEXT.never || "—", Font.systemFont(12), muted);
  } else if (c.type === "note") {
    text(w, c.text, Font.systemFont(13), ink, big ? 12 : family === "small" ? 5 : 4);
  } else if (c.type === "table") {
    (c.rows || []).slice(0, max).forEach((r) => text(w, r.join("  ·  "), Font.systemFont(12), ink, 1));
  } else if (c.type === "bars") {
    const items = (c.items || []).slice(0, max), top = Math.max(1, ...items.map((i) => i.value || 0));
    items.forEach((i) => {
      const row = w.addStack(); row.centerAlignContent(); row.spacing = 6;
      text(row, i.label, Font.systemFont(11), muted, 1).minimumScaleFactor = 0.5;
      row.addSpacer();
      const img = row.addImage(bar(family === "small" ? 50 : 120, 6, (i.value || 0) / top * 100, accent));
      img.imageSize = new Size(family === "small" ? 50 : 120, 6);
      text(row, i.value + (c.unit ? " " + c.unit : ""), Font.mediumSystemFont(11), ink, 1);
    });
  }
}

function accessory(w, d) {
  const f = d.flat || {};
  if (family === "accessoryInline") { text(w, (d.icon ? d.icon + " " : "") + (f.value ? f.value + " · " : "") + (f.title || NAME), Font.systemFont(12)); return; }
  if (family === "accessoryCircular") { text(w, f.percent != null ? Math.round(f.percent) + "%" : f.value || "•", Font.boldRoundedSystemFont(16)); return; }
  text(w, f.title || NAME, Font.semiboldSystemFont(13), null, 1);
  text(w, f.value || "", Font.boldRoundedSystemFont(18), null, 1);
  if (f.note || f.lines) text(w, f.note || f.lines.split("\n")[0], Font.systemFont(12), null, 1);
}

async function build() {
  const { data, stale, gone } = await load();
  const w = new ListWidget();
  w.refreshAfterDate = new Date(Date.now() + 15 * 60 * 1000);
  if (!family.startsWith("accessory")) { w.backgroundColor = bg; w.setPadding(14, 14, 12, 14); }
  if (!data) {
    text(w, NAME, Font.semiboldSystemFont(13), null, 1);
    w.addSpacer(6);
    text(w, gone ? TEXT.gone : TEXT.offline, Font.systemFont(12), muted, 4);
    return w;
  }
  if (data.open_url) w.url = data.open_url;
  if (family.startsWith("accessory")) { accessory(w, data); return w; }
  const accent = Color.dynamic(new Color(data.color || "#E0182D"), new Color(data.color || "#FF3B4E"));
  header(w, data, accent);
  w.addSpacer(6);
  body(w, data, accent);
  w.addSpacer();
  const foot = w.addStack();
  const when = data.flat && data.flat.updated_hm ? (TEXT.updated || "") + " " + data.flat.updated_hm : "";
  text(foot, gone ? TEXT.gone : stale ? "⚠︎ " + (TEXT.offline || "") : when, Font.systemFont(10), muted, 1);
  return w;
}

const widget = await build();
if (config.runsInWidget) Script.setWidget(widget);
else if (family === "small") await widget.presentSmall();
else if (family === "large") await widget.presentLarge();
else await widget.presentMedium();
Script.complete();
