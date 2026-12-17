// Lets phones install the page as an app. It handles no requests: everything comes live from
// the container, so the page never shows an old queue.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
