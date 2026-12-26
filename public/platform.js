/* The workspace never initiates microphone capture, push registration or a cloud write on page load. */
(() => {
'use strict';
const core=window.VoicePlatformCore,$=id=>document.getElementById(id);
const prefs0={turnMode:'hands-free',pauseMs:900,voice:'Puck',spokenLanguage:'auto',responseLanguage:'auto',transcriptScript:'auto',brevity:'normal',playbackRate:1};
let user=null,prefs={...prefs0},mic='',muted=false,readyResolve,rec=null,wakeOn=false,wakeRun=0,held=false,holdSeq=0;
let speechEnd=null,interrupt=null,reg=null,lastID=null,loadedRemote=false;
const samples=[],seen=new Set(),readyP=new Promise(r=>readyResolve=r);
const dataKey=f=>core.userKey(user?.id,f);
const read=(f,d)=>{try {const key=dataKey(f);return key?JSON.parse(localStorage.getItem(key))??d:d}catch{return d}};
const write=(f,v)=>{const k=dataKey(f);if(!k)throw Error('Sign in first.');localStorage.setItem(k,JSON.stringify(v))};
const drop=f=>{const k=dataKey(f);if(k)localStorage.removeItem(k)};
function msg(s){$('pf-status').textContent=s}
function el(tag,txt='',cls){const e=document.createElement(tag);if(txt)e.textContent=String(txt);if(cls)e.className=cls;return e}
function run(fn){return async ev=>{try{await fn(ev)}catch(err){msg(err.message||'Unable to perform this action.')}}}
function btn(label,fn,id){const b=el('button',label);b.type='button';if(id)b.id=id;b.addEventListener('click',run(fn));return b}
function field(title,input){const l=el('label',title);input.setAttribute('aria-label',title);if(input.id)l.htmlFor=input.id;l.append(input);return l}
function select(id,pairs){const s=el('select');s.id=id;for(const [v,label] of pairs){const op=el('option',label);op.value=v;s.append(op)}return s}
function input(id,max=300){const s=el('input');s.id=id;s.maxLength=max;return s}
function section(id,name,desc){const s=el('section');s.id=id;s.append(el('h3',name),el('p',desc));$('platform-controls').append(s);return s}
function row(...es){const r=el('div','','pf-row');r.append(...es);return r}
async function api(path,options={}) {
  const cfg=window.APP_CONFIG;if(!cfg?.AUTH_TOKEN)throw Error('Sign in first.');
  if(typeof path!=='string'||!path.startsWith('/api/')||path.includes('\\'))throw Error('Invalid API path.');
  const base=new URL(cfg.API_URL,location.origin),url=new URL(path,base);if(url.origin!==base.origin)throw Error('Invalid origin.');
  const {raw, ...init}=options;const headers=new Headers(options.headers||{});headers.set('Authorization','Bearer '+cfg.AUTH_TOKEN);
  let body=options.body;
  if(body!=null&&!(body instanceof FormData)&&!(body instanceof Blob)){headers.set('Content-Type','application/json');if(typeof body!=='string')body=JSON.stringify(body)}
  const r=await fetch(url,{...init,headers,body,cache:'no-store',credentials:'omit',redirect:'error'});
  if(!r.ok){let info={};try{info=await r.json()}catch{}throw Error(typeof info.detail==='string'?info.detail:'Request failed ('+r.status+').')}
  if(raw)return r;if(r.status===204)return {};return r.json();
}
function readPrefs(){return {...prefs};}
function showPrefs(){for(const [k,v] of Object.entries(prefs)){const e=$('pf-pref-'+k);if(e)e.value=v} const r=$('recordButton');if(r)r.setAttribute('aria-label',prefs.turnMode==='push-to-talk'?'Hold to speak; release to stop':'Toggle microphone capture')}
const langs=[['auto','Automatic'],['en','English'],['hi','Hindi'],['mr','Marathi'],['mixed','Marathi / Hindi + English']];
function buildVoice(){
 const s=section('pf-voice','Conversation & accessibility','Apply changes when you finish a turn. Changing a voice or turn setting can reconnect the session.');
 const g=el('div','','pf-grid');s.append(g);
 const specs=[['voice','Assistant voice',['Puck','Charon','Kore','Fenrir','Aoede'].map(x=>[x,x])],['turnMode','Speaking control',[['hands-free','Hands-free'],['push-to-talk','Hold to talk']]],
 ['pauseMs','Pause tolerance (ms)',[400,700,900,1300,1800,2500,3000].map(x=>[x,String(x)])],['spokenLanguage','Spoken language',langs],['responseLanguage','Answer language',langs],
 ['transcriptScript','Preferred transcript script',[['auto','Automatic'],['latin','Roman / Latin'],['devanagari','Devanagari']]],
 ['brevity','Reply length',[['short','Short'],['normal','Standard'],['detailed','Detailed']]],['playbackRate','Playback speed',[.75,.85,1,1.15,1.3].map(x=>[x,x+'×'])]];
 for(const [k,label,v] of specs)g.append(field(label,select('pf-pref-'+k,v)));
 s.append(btn('Apply voice settings',async()=>{const v={};for(const [k] of specs){const a=$('pf-pref-'+k).value;v[k]=['pauseMs','playbackRate'].includes(k)?Number(a):a}
   const result=await api('/api/platform/voice',{method:'PUT',body:v});prefs={...prefs0,...result.settings};write('voice',prefs);showPrefs(); if(typeof window.VOICE_APPLY_REALTIME_SETTINGS==='function')await window.VOICE_APPLY_REALTIME_SETTINGS();msg('Voice settings saved.');},'pf-apply'));
 const contrast=select('pf-contrast',[['normal','Standard'],['high','High contrast']]),size=select('pf-captions',[['1','100%'],['1.25','125%'],['1.5','150%'],['2','200%']]),motion=select('pf-motion',[['system','System preference'],['reduce','Reduce motion']]);
 s.append(field('Contrast',contrast),field('Caption size',size),field('Animation',motion));
 for(const n of [contrast,size,motion])n.onchange=run(()=>{write('display',{contrast:contrast.value,size:size.value,motion:motion.value});display()});
 const microphone=select('pf-mic',[['','System default']]);s.append(field('Microphone (used on next capture)',microphone));
 microphone.onchange=run(()=>{mic=microphone.value;write('mic',mic)});
 s.append(row(btn('List microphones',listMics),btn('Test speaker',speakerTest),btn('Focus message input',focusInput)));
 s.append(el('p','Keyboard: Alt+M mutes or unmutes; Alt+T focuses text; Escape closes workspace. In hold-to-talk, hold Space or Enter on the microphone button.'));
}
function display(){const p=read('display',{});document.documentElement.classList.toggle('pf-contrast',p.contrast==='high');document.documentElement.classList.toggle('pf-still',p.motion==='reduce');
 const size=['1','1.25','1.5','2'].includes(p.size)?p.size:'1';document.documentElement.style.setProperty('--pf-caption-scale',size);$('pf-contrast').value=p.contrast||'normal';$('pf-captions').value=size;$('pf-motion').value=p.motion||'system'}
async function listMics(){if(!navigator.mediaDevices?.enumerateDevices)throw Error('This browser cannot list microphones.');const devices=await navigator.mediaDevices.enumerateDevices(),s=$('pf-mic');s.replaceChildren(new Option('System default',''));let n=0;for(const d of devices)if(d.kind==='audioinput'&&d.deviceId){s.add(new Option(d.label||'Microphone '+(++n),d.deviceId))}s.value=mic;msg('Device names may stay hidden until you grant microphone access.')}
async function speakerTest(){const C=window.AudioContext||window.webkitAudioContext;if(!C)throw Error('Speaker test unavailable.');const a=new C();try{await a.resume();const o=a.createOscillator(),g=a.createGain();o.connect(g);g.connect(a.destination);o.frequency.value=440;g.gain.value=.035;o.start();o.stop(a.currentTime+.18);await new Promise(r=>{o.onended=r});msg('Played a short test tone through the default output.')}finally{await a.close()}}
function focusInput(){if($('platform-dialog').open)$('platform-dialog').close();$('textInput')?.focus()}
function micOff(){if(typeof window.stopStreaming==='function')window.stopStreaming()}
function stopWake(){wakeRun++;wakeOn=false;if(rec){rec.onend=null;rec.onresult=null;try{rec.abort()}catch{}rec=null}const x=$('pf-wake-status');if(x)x.textContent='Wake phrase off'}
function toggleMute(){if(!user)return;muted=!muted;$('platform-mute').setAttribute('aria-pressed',String(muted));$('platform-mute').textContent=muted?'Unmute mic':'Mute mic';if(muted){holdSeq++;held=false;stopWake();micOff()}msg(muted?'Microphone and wake listening muted. Screen sharing is separate.':'Microphone unmuted. Capture stays off until started.')}
function startHold(ev){if(prefs.turnMode!=='push-to-talk'||!user)return;ev.preventDefault();ev.stopImmediatePropagation();if(held||muted||$('recordButton').disabled)return;held=true;const seq=++holdSeq;
 if(ev.pointerId!==undefined)try{ev.currentTarget.setPointerCapture(ev.pointerId)}catch{}
 Promise.resolve(window.startStreaming?.()).then(()=>{if(!held||seq!==holdSeq||muted||document.hidden)micOff()}).catch(()=>{held=false;msg('Microphone capture failed.')})}
function release(){if(!held)return;held=false;holdSeq++;micOff()}
function buildWake(){const s=section('pf-wake','Wake phrase','Optional, foreground only. Speech matching runs on this device only. It stops when you hide the tab, mute, or trigger the phrase. Not a lock-screen assistant or identity check.');
 const phrase=input('pf-phrase',60);phrase.value='hello assistant';const status=el('output','Wake phrase off');status.id='pf-wake-status';s.append(field('Exact wake phrase (English)',phrase),row(btn('Enable local wake phrase',async()=>{
   stopWake();if(!user||muted||document.hidden||!navigator.onLine)throw Error('Sign in, unmute and keep the app online and visible.');
   if($('recordButton').disabled||$('recordButton').classList.contains('streaming')||prefs.turnMode==='push-to-talk')throw Error('Use hands-free mode and stop active capture before enabling wake listening.');
   const C=window.SpeechRecognition||window.webkitSpeechRecognition;if(!C||typeof C.available!=='function'||!('processLocally' in C.prototype))throw Error('No verified on-device speech recognition in this browser. Use the microphone button.');
   const phraseValue=phrase.value.trim();if(phraseValue.length<3)throw Error('Choose a phrase of at least three characters.');
   const generation=wakeRun;const available=await C.available({langs:['en-US'],processLocally:true});
   if(available!=='available')throw Error('Local English recognition pack unavailable. No cloud fallback is used.');
   if(generation!==wakeRun||muted||document.hidden)return;
   const r=new C();r.lang='en-US';r.processLocally=true;r.continuous=true;r.interimResults=false;
   r.onresult=e=>{for(let i=e.resultIndex;i<e.results.length;i++)if(e.results[i].isFinal&&core.wakeMatch(phraseValue,e.results[i][0].transcript)&&!document.hidden&&!muted&&wakeOn){
      stopWake();if(!$('recordButton').disabled&&!$('recordButton').classList.contains('streaming'))window.startStreaming?.();break;}};
   r.onerror=()=>{stopWake();msg('Local recognition stopped. You can still use the microphone button.')};r.onend=()=>{if(wakeOn)stopWake()};rec=r;wakeOn=true;try{r.start()}catch(err){stopWake();throw err}status.textContent='Microphone listening locally for “'+phraseValue+'”';
 }),btn('Stop wake listening',stopWake)),status);}
function metric(name,v=1){const aliases={playback_underrun:'underrun',reconnect_success:'reconnect_ok',reconnect_failure:'reconnect_failed'};if(core.metric(samples,aliases[name]||name,v))drawStats()}
function drawStats(){const p=$('pf-stat-values');if(!p)return;const s=core.summary(samples);p.textContent=Object.entries(s).map(([k,d])=>k+': '+(k.endsWith('_ms')?'median '+d.p50+' ms · p95 '+d.p95+' ms · ':'')+d.n+' samples').join('\n')||'No measurements yet. Use the assistant to collect local timings.'}
function onServerMessage(m){
 if(!m||m.type!=='tool_result')return;const cid=window.APP_CONFIG?.CONVERSATION_ID||'',id=m.id||m.call_id||m.tool_call_id;
 if(id&&seen.has(cid+':'+id))return;if(id){seen.add(cid+':'+id);if(seen.size>250)seen.delete(seen.values().next().value)}
 const r=m.result&&typeof m.result==='object'?m.result:{},failed=!!(r.error||r.ok===false||r.status==='failed');metric(failed?'tool_failed':'tool_ok');
 const c=el('article','','pf-card');c.dataset.pfCard='1';c.append(el('small',failed?'ACTION NEEDS ATTENTION':'TOOL RESULT'),el('h4',String(m.name||'Assistant action').replace(/_/g,' ').slice(0,100)));
 const values=[r.title,r.summary,r.message,typeof r.error==='string'?r.error:null,r.city,typeof r.temperature==='number'?r.temperature+'° '+(r.unit||''):null,r.due_at,r.body,r.status].filter(v=>typeof v==='string'&&v.trim());
 for(const v of [...new Set(values)].slice(0,5))c.append(el('p',v.slice(0,650)));
 for(const item of (Array.isArray(r.citations)?r.citations:[]).slice(0,4)){const a=el('p',String(item.title||item.label||'Source')+(item.page?' · page '+Number(item.page):''));const url=core.safeURL(item.url);if(url){const link=el('a','Open source');link.href=url;link.rel='noopener noreferrer';link.target='_blank';a.append(' ',link)}c.append(a)}
 if(!values.length)c.append(el('p',failed?'Review the action before retrying.':'The result is available in the conversation.'));
 if(failed)c.append(btn('Prepare retry',()=>putDraft('Please review and retry '+String(m.name||'this action').replace(/_/g,' ')+'.')));
 const list=$('conversationList');if(list){list.append(c);while(list.querySelectorAll('[data-pf-card]').length>40)list.querySelector('[data-pf-card]')?.remove()}
}
function putDraft(text){if(!text)return;const t=$('textInput');if(t?.value?.trim()&&!window.confirm('Replace the unsent text in the input box?'))return;t.value=String(text).slice(0,4000);focusInput();msg('Prepared in the message box. Review it, then press Send.')}
function buildOffline(){const s=section('pf-offline','Offline notebook','Save an unsent draft or a snapshot of your notes on this device. Nothing here sends or schedules automatically. Offline voice and live answers are unavailable.');
 const t=el('textarea');t.id='pf-draft';t.maxLength=4000;t.rows=3;const nl=el('div');nl.id='pf-cached-notes';
 s.append(field('Local draft',t),row(btn('Save draft on device',()=>{write('draft',t.value);msg('Draft saved on this device only.')}),btn('Review in message box',()=>{if(!navigator.onLine)throw Error('Reconnect before reviewing for send.');putDraft(t.value)}),btn('Discard draft',()=>{drop('draft');t.value='';msg('Draft removed.')})),
 row(btn('Cache current notes',async()=>{const d=await api('/api/personal/notes');const entries=(d.notes||d.items||[]).slice(0,30).map(x=>({title:String(x.title||'Note').slice(0,120),text:String(x.body||x.content||x.text||'').slice(0,1000)}));
 write('notes',{at:new Date().toISOString(),entries});drawCache();msg('Note snapshot saved on this device.')}),btn('Forget cached notes',()=>{drop('notes');drawCache();msg('Local note snapshot removed.')})),nl);
 const corr=el('textarea');corr.id='pf-correction';corr.maxLength=1500;corr.rows=2;
 s.append(field('Transcript correction (sent as a new message, original preserved)',corr),row(btn('Load last user transcript',()=>{const bubbles=[...document.querySelectorAll('#conversationList .user-turn .turn-bubble')];corr.value=bubbles.at(-1)?.textContent||'';if(!corr.value)msg('There is no user transcript to correct.')}),btn('Review correction',()=>{if(corr.value.trim())putDraft('Correction to my previous message: '+corr.value.trim())})));
}
function drawCache(){const n=$('pf-cached-notes');if(!n)return;n.replaceChildren();const val=read('notes',null);if(!val)return;n.append(el('small','OFFLINE SNAPSHOT · '+new Date(val.at).toLocaleString()));for(const x of (val.entries||[]).slice(0,30)){const d=el('details');d.append(el('summary',x.title),el('p',x.text));n.append(d)}}
function net(){const n=$('platform-net');if(n){n.hidden=navigator.onLine;n.textContent=navigator.onLine?'':'Offline: no live voice. Use Workspace for saved notes and drafts.'}if(!navigator.onLine){release();stopWake();micOff()} }
function download(blob,name){const u=URL.createObjectURL(blob),a=el('a','Download');a.href=u;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),2000)}
async function service(){if(!window.isSecureContext||!('serviceWorker' in navigator))throw Error('This browser requires HTTPS and service worker support.');if(reg)return reg;await navigator.serviceWorker.register('/sw.js',{scope:'/'});reg=await Promise.race([navigator.serviceWorker.ready,new Promise((_,reject)=>setTimeout(()=>reject(Error('Offline shell is not ready. Reload online before enabling push.')),12000))]);return reg}
function applicationKey(s){const v=s.replace(/-/g,'+').replace(/_/g,'/');return Uint8Array.from(atob(v+'='.repeat((4-v.length%4)%4)),x=>x.charCodeAt(0))}
async function enablePush(){if(!('Notification' in window)||!('PushManager' in window))throw Error('Web Push is unavailable on this device. Use the in-app notification history.');
 const permission=await Notification.requestPermission();if(permission!=='granted')throw Error('Notifications not allowed. The in-app inbox remains available.');
 const c=await api('/api/platform/push/config');if(!c.public_key)throw Error('This server has not enabled Web Push. Use the in-app inbox.');
 const sw=await service();let sub=await sw.pushManager.getSubscription(),fresh=false;
 if(!sub){sub=await sw.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:applicationKey(c.public_key)});fresh=true}
 const d=sub.toJSON();try{await api('/api/platform/push/subscriptions',{method:'POST',body:{endpoint:d.endpoint,keys:d.keys}})}catch(err){if(fresh)await sub.unsubscribe();throw err}msg('Push enabled on this device. Delivery may be delayed by the browser.');}
async function disablePush(){const sw=await service();const sub=await sw.pushManager?.getSubscription();if(sub){await sub.unsubscribe();try{await api('/api/platform/push/subscriptions',{method:'DELETE',body:{endpoint:sub.endpoint}})}catch{msg('Browser subscription removed; server will expire the stale subscription.');return}}msg('Browser notifications disabled.');}
function buildDevices(){const s=section('pf-devices','Notifications & privacy','Push is optional. A notification only says there is an update; open the app to see it. Browser delivery is not an exact-time alarm.');
 s.append(row(btn('Enable push on this device',enablePush),btn('Disable push',disablePush)));
 const list=el('div');list.id='pf-device-list';const label=input('pf-device-name',70);
 async function devices(){const {devices=[]}=await api('/api/platform/devices');list.replaceChildren();for(const d of devices){const p=el('p',d.label+(d.current?' (this session)':'')+' · '+new Date(d.created_at).toLocaleDateString());if(!d.current)p.append(' ',btn('Sign out device',async()=>{if(!window.confirm('Revoke this device session?'))return;await api('/api/platform/devices/'+encodeURIComponent(d.id),{method:'DELETE'});await devices()}));list.append(p)}}
 s.append(field('Name this login session',label),row(btn('Save device name',async()=>{if(!label.value.trim())return;await api('/api/platform/devices/current',{method:'PUT',body:{label:label.value.trim()}});await devices()}),btn('List signed-in sessions',devices)),list);
 const ret=select('pf-retention',[[0,'No automatic deletion'],[7,'7 days'],[30,'30 days'],[90,'90 days']]);
 s.append(field('Delete inactive conversations after',ret),row(btn('Save retention policy',async()=>{const days=+ret.value;if(days&&!window.confirm('Permanently delete conversations inactive for more than '+days+' days, including existing chats? Personal notes and documents stay separate.'))return;await api('/api/platform/retention',{method:'PUT',body:{days}});msg(days?'Worker will remove inactive chats under this policy.':'Automatic chat deletion disabled.')}),btn('Export this transcript',async()=>{const id=window.APP_CONFIG?.CONVERSATION_ID;if(!id)throw Error('Open a conversation first.');const res=await api('/api/platform/export/'+encodeURIComponent(id),{raw:true});download(await res.blob(),'voice-conversation.ndjson')})));
}
function buildErase(){const s=section('pf-erase','Delete my account','Permanently remove this assistant account and its saved chats, documents, settings, notes and connected-service tokens. This cannot recall previously delivered emails, alerts or calendar events. Backups follow the hosting provider’s retention policy. Sign in within the last ten minutes first.');
 const confirmText=input('pf-erase-confirm',28);s.append(field('Type DELETE MY ACCOUNT',confirmText),btn('Request permanent account deletion',async()=>{
  if(confirmText.value!=='DELETE MY ACCOUNT')throw Error('Type DELETE MY ACCOUNT exactly to continue.');
  if(!window.confirm('Permanently delete your assistant account and all its saved data?'))return;
  await api('/api/platform/account-erasure',{method:'POST',body:{confirmation:confirmText.value}});
  window.dispatchEvent(new Event('voice-assistant:logout'));window.VOICE_HANDLE_AUTH_FAILURE?.('Account deletion requested. Your account has been locked.');
  msg('Account locked. A background worker will finish erasing your data.');}));}
function buildMetrics(){const s=section('pf-metrics','Session quality','Timings are local unless you share a batch. No text, audio, user names or content are sent. Timing samples are browser estimates, not an acoustic measurement.');
 const pre=el('pre');pre.id='pf-stat-values';s.append(pre,row(btn('Save latest metrics to my dashboard',async()=>{if(!samples.length)throw Error('No samples to share.');await api('/api/platform/metrics',{method:'POST',body:{samples:samples.slice(-60)}});msg('Saved up to 60 timing samples. They expire in seven days.')}),btn('Load seven-day dashboard',async()=>{const d=await api('/api/platform/metrics');$('pf-dashboard').textContent=JSON.stringify(d.summary,null,2)}),btn('Clear measurements',async()=>{await api('/api/platform/metrics',{method:'DELETE'});samples.length=0;$('pf-dashboard').textContent='';drawStats()})));
 const dash=el('pre');dash.id='pf-dashboard';s.append(dash);drawStats()}
function init(au){if(!au?.authenticated||!au.user?.id)return;if(lastID===au.user.id)return;lastID=au.user.id;user=au.user;prefs={...prefs0,...read('voice',{})};mic=read('mic','');
 showPrefs();display();drawCache();$('pf-draft').value=read('draft','');$('platform-open').disabled=false;$('platform-mute').disabled=false;readyResolve(au);
 if('serviceWorker' in navigator)service().catch(()=>{});
 api('/api/platform/voice').then(r=>{if(!loadedRemote){prefs={...prefs0,...r.settings};write('voice',prefs);showPrefs();loadedRemote=true}}).catch(()=>{});
 api('/api/platform/retention').then(r=>{$('pf-retention').value=String(r.days)}).catch(()=>{});
}
function clearLocal(){for(const k of ['notes','draft','mic','voice','display'])drop(k);stopWake();release();micOff();samples.length=0;seen.clear();
 if(reg?.pushManager)reg.pushManager.getSubscription().then(s=>s?.unsubscribe()).catch(()=>{});}
window.VoicePlatform={ready:()=>readyP,hydrate:init,api,getVoiceSettings:readPrefs,getMicDeviceId:()=>mic,isMuted:()=>muted,onServerMessage,metric,
 speechEnded:()=>{speechEnd=performance.now()},firstPlayback:()=>{if(speechEnd!=null){metric('reply_latency_ms',performance.now()-speechEnd);speechEnd=null}},
 interruptionDetected:()=>{interrupt=performance.now()},playbackStopped:()=>{if(interrupt!=null){metric('barge_stop_ms',performance.now()-interrupt);interrupt=null}}};
buildVoice();buildWake();buildOffline();buildDevices();buildMetrics();buildErase();net();
$('platform-open').onclick=()=>{$('platform-dialog').showModal();$('pf-close').focus()};
$('pf-close').onclick=()=>$('platform-dialog').close();$('platform-mute').onclick=toggleMute;
document.addEventListener('keydown',e=>{if(!user||e.repeat||!e.altKey||e.ctrlKey||e.metaKey)return;if(e.key.toLowerCase()==='m'){e.preventDefault();toggleMute()}if(e.key.toLowerCase()==='t'){e.preventDefault();focusInput()}});
const rb=$('recordButton');rb.addEventListener('pointerdown',startHold,true);rb.addEventListener('pointerup',release,true);rb.addEventListener('pointercancel',release,true);rb.addEventListener('lostpointercapture',release);
rb.addEventListener('keydown',e=>{if((e.key===' '||e.key==='Enter')&&!e.repeat)startHold(e)},true);rb.addEventListener('keyup',e=>{if(e.key===' '||e.key==='Enter')release()},true);rb.addEventListener('blur',release);
for(const n of [rb,$('voiceOrb')])n.addEventListener('click',e=>{if(prefs.turnMode==='push-to-talk'||muted){e.preventDefault();e.stopImmediatePropagation()}else if(wakeOn)stopWake()},true);
document.addEventListener('visibilitychange',()=>{if(document.hidden){stopWake();release()}});window.addEventListener('pagehide',()=>{stopWake();release()});window.addEventListener('blur',release);
window.addEventListener('online',net);window.addEventListener('offline',net);window.addEventListener('voice-assistant:logout',clearLocal);
navigator.serviceWorker?.addEventListener('message',e=>{if(e.data?.type==='PUSH_RENEW_REQUIRED')msg('Your browser notification subscription has changed. Enable push again in Notifications & privacy.')});
window.addEventListener('storage',e=>{if(e.key==='voiceAssistantToken'&&e.newValue!==e.oldValue){clearLocal();location.reload()}});
})();