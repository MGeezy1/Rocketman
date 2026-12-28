/* Shows the alerts that arrive while the page is closed. It keeps no pages, so the site is always the current one. */
addEventListener("install", () => skipWaiting());
addEventListener("push", e => {
  let n = {};
  try { n = e.data.json().notification } catch {}
  e.waitUntil(registration.showNotification(n.title || "Seismograph", {body: n.body || "", tag: n.tag, icon: "/icon.png"}));
});
addEventListener("notificationclick", e => {
  e.notification.close();
  e.waitUntil(clients.matchAll({type: "window"}).then(all => all.length ? all[0].focus() : clients.openWindow("/live")));
});
