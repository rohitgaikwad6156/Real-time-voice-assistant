const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const core=require('../public/platform-core');
test('wake phrase requires the complete normalized phrase; similar/background phrases do not trigger',()=>{
 for(const text of ['Hello assistant!','HELLO assistant',' hello  assistant  '])assert.ok(core.wakeMatch('hello assistant',text));
 for(const text of ['hello','yellow assistant','say hello assistant','assistant','hello assistant play music',''])assert.ok(!core.wakeMatch('hello assistant',text));
 assert.ok(!core.wakeMatch('I','I'));});
test('metrics bounded, percentiles nearest rank, unknown / non-finite data rejected',()=>{
 const a=[];for(let i=0;i<401;i++)core.metric(a,'reply_latency_ms',i);assert.equal(a.length,300);
 assert.deepEqual(core.summary(a).reply_latency_ms,{n:300,p50:250,p95:385});
 for(const v of [-1,Infinity,'transcript',NaN])assert.equal(core.metric(a,'reply_latency_ms',v),false);
 assert.equal(core.metric(a,'secret title',1),false)});
test('local keys scoped to owner; citation links restrict protocols',()=>{
 assert.notEqual(core.userKey('alice','draft'),core.userKey('bob','draft'));assert.equal(core.userKey('','draft'),null);
 for(const u of ['javascript:void(0)','data:text/plain,hi','https://joe:pass@example.org'])assert.equal(core.safeURL(u),null);
 assert.equal(core.safeURL('https://example.org/a'),'https://example.org/a')});
test('service worker does not intercept auth, API, offsite or arbitrary requests',()=>{
 const handlers={},origin='https://local.test';let intercepted=0;
 const self={location:{origin},addEventListener:(k,fn)=>handlers[k]=fn};
 const ctx={self,URL,Response,caches:{open:async()=>({match:async()=>new Response('public offline shell')})},fetch:async()=>{throw Error('offline')}};
 vm.runInNewContext(fs.readFileSync(require.resolve('../public/sw.js'),'utf8'),ctx);
 for(const [path,method,auth] of [['/api/knowledge/doc','GET',false],['/auth-file','GET',false],['/app.js','GET',true],['https://other.test/x','GET',false],['/style.css','POST',false]]){
 handlers.fetch({request:{url:new URL(path,origin).href,method,mode:'cors',headers:new Headers(auth?{Authorization:'Bearer dummy'}:{})},respondWith(){intercepted++}})}
 assert.equal(intercepted,0);handlers.fetch({request:{url:origin+'/index.html',method:'GET',mode:'navigate',headers:new Headers()},respondWith(){intercepted++}});assert.equal(intercepted,1)});
