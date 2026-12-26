/* Only the public application shell can enter this cache. Never store API/auth responses or media. */
'use strict';
const CACHE='voice-assistant-shell-v4.3';
const SHELL=['/index.html','/style.css','/platform.css','/platform-core.js','/platform.js','/auth.js','/google-auth.js','/app.js','/audio-player.js','/audio-streamer.js','/manifest.webmanifest','/icons/voice-192.png','/icons/voice-512.png'];
const EXTRAS=['/personal-panel.js','/knowledge.js','/knowledge.css','/actions.js','/favicon.ico','/pcm-capture.mjs'];
const allowed=new Set([...SHELL,...EXTRAS]);
function acceptable(path,r){
 if(!r||!r.ok||r.type==='opaque'||r.headers.get('Cache-Control')?.includes('private'))return false;
 const mime=(r.headers.get('Content-Type')||'').toLowerCase();
 if(path.endsWith('.js')||path.endsWith('.mjs'))return /javascript|ecmascript/.test(mime);if(path.endsWith('.css'))return mime.includes('text/css');if(path.endsWith('html'))return mime.includes('text/html');return (path.includes('/icons/')||path.endsWith('.ico'))?mime.startsWith('image/'):mime.includes('json');
}
self.addEventListener('install',e=>e.waitUntil((async()=>{
 const c=await caches.open(CACHE);
 await Promise.all(SHELL.map(async p=>{const r=await fetch(new Request(p,{credentials:'omit',cache:'reload'}));
 if(!acceptable(p,r))throw Error('Missing public shell asset');await c.put(p,r)}));
 await self.skipWaiting();
})()));
self.addEventListener('activate',e=>e.waitUntil((async()=>{for(const k of await caches.keys())if(k.startsWith('voice-assistant-shell-')&&k!==CACHE)await caches.delete(k);await self.clients.claim()})()));
self.addEventListener('fetch',e=>{
 const req=e.request,url=new URL(req.url);
 if(req.method!=='GET'||url.origin!==self.location.origin||req.headers.has('Authorization')||url.pathname.startsWith('/api/'))return;
 const navigate=req.mode==='navigate'&&['/','/index','/index.html'].includes(url.pathname);
 if(!navigate&&!allowed.has(url.pathname))return;
 e.respondWith((async()=>{const c=await caches.open(CACHE);const path=navigate?'/index.html':url.pathname;
 try{const result=await fetch(req);if(acceptable(path,result))await c.put(path,result.clone());if(result.ok||!navigate)return result;}catch{}
 return (await c.match(path))||new Response('Not available offline',{status:503,headers:{'Content-Type':'text/plain'}});
 })());
});
self.addEventListener('push',e=>{let id='inbox';try{id=String(e.data?.json()?.id||'inbox').slice(0,128)}catch{}
 e.waitUntil(self.registration.showNotification('Voice Assistant',{body:'A new update is available. Open your workspace to view it.',tag:'va:'+id,icon:'/icons/voice-192.png'}))});
self.addEventListener('notificationclick',e=>{e.notification.close();e.waitUntil((async()=>{const wins=await self.clients.matchAll({type:'window',includeUncontrolled:true});
 for(const w of wins)if(new URL(w.url).origin===location.origin){await w.focus();return}await self.clients.openWindow('/index.html')})())});
self.addEventListener('pushsubscriptionchange',e=>{e.waitUntil((async()=>{const wins=await self.clients.matchAll({type:'window'});for(const w of wins)w.postMessage({type:'PUSH_RENEW_REQUIRED'})})())});
