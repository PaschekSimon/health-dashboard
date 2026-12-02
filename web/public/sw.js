// Service worker: only for the morning check-in push (no offline cache).
// The backend (push.py) sends {title, body, url, tag}; a tap opens the app.
// Android already shows the app icon on the left. Chrome always fills the big
// icon on the right: with the app icon it's a second logo, with no `icon` at
// all it draws a grey letter tile, so `icon` is a fully transparent image.
// `badge` is the status-bar icon: a white alpha mask (a full-colour icon there
// shows up as a white square).

// Take over right away, so a changed worker doesn't wait for every tab to close.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));

self.addEventListener("push", e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch { d = { body: e.data && e.data.text() }; }
  e.waitUntil(self.registration.showNotification(d.title || "Health", {
    body: d.body || "", tag: d.tag || "checkin", data: { url: d.url || "/app/#/dashboard" },
    icon: "/app/icons/blank-96.png", badge: "/app/icons/badge-96.png",
  }));
});

self.addEventListener("notificationclick", e => {
  e.notification.close();
  const url = new URL(e.notification.data?.url || "/app/#/dashboard", self.location.origin).href;
  e.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const w = wins.find(c => c.url.startsWith(self.location.origin + "/app/"));
    if (w) { await w.focus(); return w.navigate(url).catch(() => {}); }
    return self.clients.openWindow(url);
  })());
});
