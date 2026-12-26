/* Pure, side-effect-free helpers shared with node:test. */
(function (root,factory) { const api=factory(); if(typeof module==='object'&&module.exports) module.exports=api; else root.VoicePlatformCore=api; })(this,()=>{
'use strict';
const allowed=['reply_latency_ms','barge_stop_ms','underrun','reconnect_ok','reconnect_failed','tool_ok','tool_failed'];
function metric(book,name,value=1) {
  if(!allowed.includes(name)||!Number.isFinite(value)||value<0||value>600000)return false;
  book.push({name,value:Math.round(value)});if(book.length>300)book.splice(0,book.length-300);return true;
}
function summary(book){const out={};for(const name of allowed){const vals=book.filter(x=>x.name===name).map(x=>x.value).sort((a,b)=>a-b);
if(vals.length)out[name]={n:vals.length,p50:vals[Math.ceil(vals.length*.5)-1],p95:vals[Math.ceil(vals.length*.95)-1]};}return out}
function normalize(s){return String(s||'').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}\s]+/gu,' ').trim().replace(/\s+/g,' ')}
function wakeMatch(phrase,heard){const p=normalize(phrase);return p.length>=3 && normalize(heard)===p}
function safeURL(url){try{const u=new URL(url);return ['https:','http:'].includes(u.protocol)&&!u.username&&!u.password?u.href:null}catch{return null}}
function userKey(id,field){return id?'va-platform:v1:'+encodeURIComponent(id)+':'+field:null}
return {metric,summary,wakeMatch,safeURL,userKey};
});