/* App shell only. Never cache API responses, documents, auth, answers or review data. */
"use strict";
const CACHE = "recallforge-shell-v11";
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

// A push only contains a generic alarm event; no answers or account data.
self.addEventListener("push",event=>{
  let data;try{data=event.data?.json()}catch{return}
  if(data?.type!=="quiz-alarm")return;
  event.waitUntil((async()=>{
    await self.registration.showNotification("RecallForge 문제 알람",{
      body:"객관식 문제를 풀고 알람을 종료하세요.",tag:"recallforge-quiz-alarm",
      renotify:true,requireInteraction:true,icon:"/icons/icon-192.png",
      data:{type:"quiz-alarm"}
    });
    for(const client of await self.clients.matchAll({type:"window",includeUncontrolled:true})){
      client.postMessage({type:"quiz-alarm"});
    }
  })());
});
self.addEventListener("notificationclick",event=>{
  if(event.notification.data?.type!=="quiz-alarm")return;
  event.notification.close();
  event.waitUntil((async()=>{
    const clients=await self.clients.matchAll({type:"window",includeUncontrolled:true});
    for(const client of clients){
      if(new URL(client.url).origin===self.location.origin){
        await client.focus();client.postMessage({type:"quiz-alarm"});return;
      }
    }
    await self.clients.openWindow("/#alarm");
  })());
});
