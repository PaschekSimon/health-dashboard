// Service worker: only for the morning check-in push (no offline cache).
// The backend (push.py) sends {title, body, url, tag}; a tap opens the app.

self.addEventListener("push", e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch { d = { body: e.data && e.data.text() }; }
  e.waitUntil(self.registration.showNotification(d.title || "Health", {
    body: d.body || "", tag: d.tag || "checkin", data: { url: d.url || "/app/#/dashboard" },
    icon: "/app/icons/icon-192.png", badge: "/app/icons/icon-192.png",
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
