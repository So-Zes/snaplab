/* SnapLab service worker.
   - Keeps only the app shell (authenticated HTML shell, versioned scripts/styles, icons, offline page) on the device.
   - Serves cached authenticated `/` and versioned immutable assets instantly, revalidating `/` in the background and
     wiping all caches immediately if authentication is revoked (401/403).
   - Shows Web Push notifications and opens the right screen when one is tapped.
   The version is written in by the server, so a new build replaces the cached shell. */
"use strict";
const VERSION = "__SNAPLAB_VERSION__";
const CACHE = "snaplab-shell-" + VERSION;
// Content-hashed immutable assets (/assets/<hash>/*) and static bundled avatars live in a persistent cache so an
// update never wipes unchanged files from the phone's PWA storage. Still wiped immediately on 401/403.
const ASSET_CACHE = "snaplab-assets-v1";
const ASSET_MAX = 80;
// Keep install pre-cache minimal: avoid double-downloading versioned scripts (which cache on first fetch or from HTTP
// cache) and large installer-only icons like icon-512.png on a slow home uplink.
const PUBLIC_SHELL = ["/offline.html", "/offline.js", "/manifest.webmanifest", "/logo.png",
  "/icons/icon-192.png", "/icons/badge-96.png"];
const PRIVATE_SHELL = ["/app.js", "/auto.js", "/update.js", "/updates.js", "/spaces.js", "/teamwork.js"];
const SHELL = new Set(PUBLIC_SHELL.concat(PRIVATE_SHELL, ["/app.css", "/i18n.js"]));
const ASSET_RE = /^\/assets\/([a-zA-Z0-9_-]+)\/(app\.js|auto\.js|app\.css|i18n\.js|update\.js|updates\.js|spaces\.js|teamwork\.js|avatars\.json|i18n-[a-z]{2,3}(?:_[a-z0-9]{2,8})?\.js|lang-[a-z]{2,3}(?:_[a-z0-9]{2,8})?\.js)$/;
const AVATAR_RE = /^\/avatars\/(avatars\.json|[a-z]\/[a-z0-9_-]+\.png)$/;
const NETWORK_ONLY = ["/api/", "/pair/", "/healthz", "/sw.js"];

// A new version must not wait for these over a slow line: a page opening while this worker installs waits for it
// (2026-12-15: about 1 s on the home line after every update). Copies the old version kept are carried over, and
// downloaded again in the background once the new version is running.
let shellRefreshed = false;
const fetchShell = (cache, u, mode) => fetch(u, { credentials: "same-origin", ...(mode ? { cache: mode } : {}) })
  .then((r) => (r.ok ? cache.put(u, r) : null)).catch(() => null);

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    let carried = false;
    await Promise.all(PUBLIC_SHELL.map(async (u) => {
      const old = await caches.match(u);
      if (old) { carried = true; return cache.put(u, old); }
      // Reuse the browser's HTTP cache on cold install so logo.png / icon-192.png are not downloaded twice.
      return fetchShell(cache, u);
    }));
    // Carry over the cached authenticated `/` shell so the next open after an update does not stall on a blank screen.
    const oldRoot = await caches.match("/");
    if (oldRoot && oldRoot.headers.get("X-SnapLab-App") === "1") {
      await cache.put("/", oldRoot);
    }
    shellRefreshed = !carried;
    await self.skipWaiting();
  })());
});

function refreshShellLater(event) {
  if (shellRefreshed) return;
  shellRefreshed = true;
  event.waitUntil(new Promise((r) => setTimeout(r, 15000))
    .then(() => caches.open(CACHE)).then((cache) => Promise.all(PUBLIC_SHELL.map((u) => fetchShell(cache, u, "no-cache")))).catch(() => null));
}

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const k of await caches.keys()) if (k.startsWith("snaplab-shell-") && k !== CACHE) await caches.delete(k);
    try {
      const ac = await caches.open(ASSET_CACHE);
      const keys = await ac.keys();
      if (keys.length > ASSET_MAX) {
        await Promise.all(keys.slice(0, keys.length - ASSET_MAX).map((k) => ac.delete(k)));
      }
    } catch {}
    await self.clients.claim();
  })());
});

async function clearAllCaches() {
  for (const k of await caches.keys()) {
    if (k.startsWith("snaplab-shell-") || k.startsWith("snaplab-assets-")) await caches.delete(k);
  }
}

async function notifyAuthRevoked() {
  await clearAllCaches();
  const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  for (const c of all) {
    try { c.postMessage({ type: "auth-revoked" }); } catch (e) { /* ignore */ }
  }
}

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "clear-cache") {
    event.waitUntil(clearAllCaches());
  }
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (NETWORK_ONLY.some((p) => url.pathname.startsWith(p))) return;
  if (url.pathname === "/" && req.headers.get("X-SnapLab-Prepare") === "1") {
    event.respondWith(prepareRoot(url, req.headers.get("X-SnapLab-Want-Version") || ""));
    return;
  }
  if (req.mode === "navigate") { event.respondWith(navigate(event, req, url)); return; }
  if (ASSET_RE.test(url.pathname) || AVATAR_RE.test(url.pathname) || SHELL.has(url.pathname))
    event.respondWith(shell(req, url.pathname));
});

let rootRevalidating = null;

async function prepareRoot(url, wantVer) {
  if (rootRevalidating) {
    try { await rootRevalidating; } catch {}
  }
  const cache = await caches.open(CACHE);
  if (wantVer) {
    const cached = await cache.match("/");
    if (cached && cached.headers.get("X-SnapLab-Version") === wantVer) return cached;
  }
  const r = await fetch(url.pathname + url.search, { cache: "no-store", credentials: "same-origin" });
  if (r.status === 401 || r.status === 403) {
    await notifyAuthRevoked();
    return r;
  }
  if (r.ok && r.headers.get("X-SnapLab-App") === "1") {
    await cache.put("/", r.clone());
  }
  return r;
}

async function navigate(event, req, url) {
  const isAppRoot = url.pathname === "/";
  const cache = await caches.open(CACHE);
  const cached = isAppRoot ? await cache.match("/") : null;
  const revalidate = async () => {
    const etag = cached ? cached.headers.get("ETag") : null;
    const headers = etag ? { "If-None-Match": etag } : undefined;
    // Never pass custom headers onto a mode="navigate" Request (Chromium throws TypeError, silently breaking
    // background revalidation and early connection warm-up). Fetch the URL string when sending If-None-Match.
    const r = await Promise.race([
      headers
        ? fetch(url.pathname + url.search, { cache: "no-store", credentials: "same-origin", headers })
        : fetch(req, { cache: "no-store", credentials: "same-origin" }),
      new Promise((_, rej) => setTimeout(() => rej(new Error("timeout")), 10000)),
    ]);
    if (r.status === 401 || r.status === 403) {
      await notifyAuthRevoked();
      return r;
    }
    if (r.status === 304 && cached) return cached;
    if (isAppRoot && r.ok && r.headers.get("X-SnapLab-App") === "1") {
      await cache.put("/", r.clone());
    }
    return r;
  };
  refreshShellLater(event);
  if (cached) {
    // Serve authenticated shell HTML immediately on warm start; revalidate auth and version in the background
    // (this also starts the TCP+TLS handshake to the PC immediately while scripts parse).
    const p = revalidate().catch(() => null).finally(() => { if (rootRevalidating === p) rootRevalidating = null; });
    rootRevalidating = p;
    event.waitUntil(p);
    return cached;
  }
  try {
    const res = await revalidate();
    if (res.status >= 502 && res.status <= 504) return offline();
    return res;
  } catch (e) {
    return offline();
  }
}

async function offline() {
  const cached = await caches.match("/offline.html");
  const html = cached ? await cached.text() : `<!doctype html><meta charset=utf-8><title>SnapLab</title><p>Cannot reach your PC.</p><script>
    let lang='en';try{lang=localStorage.getItem('snaplab-lang')||lang}catch{}
    if(String(lang).toLowerCase().startsWith('ru')){document.documentElement.lang='ru';document.querySelector('p').textContent='Не удалось подключиться к вашему компьютеру.'}
  </script>`;
  return new Response(html, { status: 200, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } });
}

async function shell(req, path) {
  const versioned = ASSET_RE.test(path);
  const avatar = AVATAR_RE.test(path);
  const cache = await caches.open(versioned || avatar ? ASSET_CACHE : CACHE);
  const cached = await cache.match(path);
  // A versioned address (/assets/<content hash or version>/app.js) never changes what it names when the PC said so
  // (immutable): it is kept in the persistent asset cache across updates, so unchanged files are never downloaded
  // again even if the browser evicted its HTTP cache.
  const kept = !!cached && /immutable/.test(cached.headers.get("Cache-Control") || "");
  const immutable = path.startsWith("/assets/" + VERSION + "/") || kept || avatar || PUBLIC_SHELL.includes(path);
  if (cached && immutable) return cached;
  try {
    const r = await fetch(req, immutable || versioned ? { credentials: "same-origin" } : { cache: "no-store", credentials: "same-origin" });
    if (r.ok) { await cache.put(path, r.clone()); return r; }
    if (r.status === 401 || r.status === 403) { await notifyAuthRevoked(); return r; }
    if (r.status < 500) return r; // Never replace an authentication refusal with private cached code.
  } catch {}
  return cached || new Response("", { status: 504 });
}

self.addEventListener("push", (event) => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; } catch (e) { d = { title: "SnapLab", body: event.data ? event.data.text() : "" }; }
  event.waitUntil(self.registration.showNotification(d.title || "SnapLab", {
    body: d.body || "", tag: d.tag || undefined, renotify: !!d.tag, icon: "/icons/icon-192.png", badge: "/icons/badge-96.png",
    data: { url: d.url || "/" }, timestamp: Date.now(),
    actions: Array.isArray(d.actions) ? d.actions.filter((a) => a && a.action === "update").map((a) => ({ action: a.action, title: String(a.title || "") })) : [],
  }));
});

// "Update" on a "new version is ready" notification (SnapLab 1.3, snaplab/updater.py): start the update with this
// device's pairing, as the Update now button does, then open Settings > Updates to show how it goes.
function startUpdate() {
  return fetch("/api/updates", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-SnapLab": "1" },
    body: JSON.stringify({ action: "apply", from: "push" }) }).catch(() => null);
}

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL((event.notification.data && event.notification.data.url) || "/", self.location.origin).href;
  event.waitUntil((async () => {
    if (event.action === "update") await startUpdate();
    const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const c of all) {
      if (new URL(c.url).origin === self.location.origin) {
        await c.focus();
        try { c.postMessage({ type: "open", url: target }); } catch (e) { /* ignore */ }
        return;
      }
    }
    await self.clients.openWindow(target);
  })());
});
