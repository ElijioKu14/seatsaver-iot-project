// Service worker: shows reminder notifications and opens the site when one is tapped.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "/#/session";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
      for (const c of list) { if ("focus" in c) { c.navigate(url); return c.focus(); } }
      return self.clients.openWindow(url);
    })
  );
});

// Web Push from the backend (works when the site is closed; needs HTTPS).
self.addEventListener("push", (event) => {
  let data = { title: "SeatSaver", body: "" };
  try { data = event.data ? event.data.json() : data; } catch {}
  event.waitUntil(self.registration.showNotification(data.title, {
    body: data.body, icon: "icon.svg", tag: data.tag || "seatsaver", data: { url: data.url || "/#/session" },
  }));
});
