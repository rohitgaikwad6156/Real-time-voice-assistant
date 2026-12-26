/* npm install --no-save playwright; CHROMIUM_BIN=/path/to/chromium node tests/browser/knowledge-smoke.cjs
   Offline synthetic browser test. No microphone, actual screen, tokens or API calls. */
const { chromium }=require('playwright');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const assert=require('node:assert/strict');
(async()=>{
  const browser=await chromium.launch({headless:true,...(process.env.CHROMIUM_BIN?{executablePath:process.env.CHROMIUM_BIN}:{})});
  try{
    const page=await browser.newPage({viewport:{width:390,height:844}});const errors=[],requests=[];
    page.on('pageerror',e=>errors.push(e.message));
    const js=readFileSync(join(__dirname,'../../public/knowledge.js'),'utf8');
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url());assert.equal(url.origin,'https://assistant.test');
      if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<div id="knowledge-mount"></div><script src="/knowledge.js"></script>'});
      if(url.pathname==='/knowledge.js')return route.fulfill({contentType:'text/javascript',body:js});
      requests.push(url.pathname);
      assert.match(route.request().headers().authorization,/^Bearer synthetic-session$/);
      if(url.pathname.endsWith('/vision'))return route.fulfill({json:{answer:'Visible: synthetic teal card.',source:'selected_screen',inspected_at:new Date().toISOString()}});
      return route.fulfill({json:{documents:[]}});
    });
    await page.addInitScript(()=>{
      window.APP_CONFIG={AUTH_TOKEN:'synthetic-session',API_URL:'https://assistant.test',CONVERSATION_ID:'demo'};
      const c=document.createElement('canvas');c.width=160;c.height=100;
      const x=c.getContext('2d');x.fillStyle='teal';x.fillRect(0,0,160,100);
      window.__demoCanvas=c;
      Object.defineProperty(navigator.mediaDevices,'getDisplayMedia',{value:async()=>{
        const s=c.captureStream(5);window.__testTrack=s.getVideoTracks()[0];setTimeout(()=>x.fillRect(1,1,15,15),80);return s;
      }});
    });
    await page.goto('https://assistant.test');await page.getByText('02 / Visual questions').click();
    await page.getByRole('button',{name:'Choose a tab or window'}).click();
    await page.waitForFunction(()=>document.querySelector('video').videoWidth>0);
    assert.equal(requests.filter(x=>x.endsWith('/vision')).length,0,'preview must never transmit frames');
    await page.getByLabel('Question about the image or shared frame').fill('What is visible?');
    await page.getByRole('button',{name:'Ask about this frame',exact:true}).click();
    await page.getByText('Visible: synthetic teal card.',{exact:true}).waitFor();
    assert.equal(requests.filter(x=>x.endsWith('/vision')).length,1);
    await page.locator('.knowledge-banner').getByRole('button',{name:'Stop sharing'}).click();
    assert.equal(await page.evaluate(()=>window.__testTrack.readyState),'ended');
    await page.getByRole('button',{name:'Ask about this frame',exact:true}).click();
    await page.getByText('Choose a screen and wait for its preview.').waitFor();
    assert.equal(requests.filter(x=>x.endsWith('/vision')).length,1,'no frame after stop');
    await page.evaluate(()=>window.APP_CONFIG.CONVERSATION_ID='new-chat');
    await page.waitForFunction(()=>!document.body.innerText.includes('Visible: synthetic teal card.'));
    assert.deepEqual(errors,[]);console.log('PASS: local preview, one consented frame, immediate stop, no post-stop upload, scope-change reset.');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
