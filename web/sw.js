/* App shell only. Never cache API responses, documents, auth, answers or review data. */
"use strict";
const CACHE = "recallforge-shell-v3";
const ASSETS = ["/offline.html", "/styles.css", "/icons/icon-180.png",
    "/icons/icon-192.png", "/icons/icon-512.png", "/manifest.webmanifest"];
const STATIC = new Set(ASSETS);
self.addEventListener("install",event=>{
  event.waitUntil(caches.open(CACHE).then(cache=>cache.addAll(ASSETS)));
});
self.addEventListener("activate",event=>{
  event.waitUntil((async()=>{
    for(const key of await caches.keys()){
      if(key.startsWith("recallforge-shell-")&&key!==CACHE)await caches.delete(key);
    }
    await self.clients.claim();
  })());
});
self.addEventListener("fetch",event=>{
  const request=event.request, url=new URL(request.url);
  if(request.method!=="GET"||url.origin!==self.location.origin||
     url.pathname.startsWith("/api/")||url.pathname==="/healthz")return;
  // Always load fresh HTML/JS when online; never intercept documents or arbitrary paths.
  if(request.mode==="navigate"&&["/","/index.html"].includes(url.pathname)){
    event.respondWith(fetch(request).catch(()=>caches.match("/offline.html")));
    return;
  }
  if(STATIC.has(url.pathname)&&!url.search){
    event.respondWith(fetch(request).catch(()=>caches.match(url.pathname)));
  }
});
