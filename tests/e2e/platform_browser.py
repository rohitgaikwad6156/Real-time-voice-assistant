"""Deterministic Chromium smoke through the real public/index.html (isolated fixtures only).
Run: python tests/e2e/platform_browser.py ; optional --chromium /path/to/chromium
"""
from __future__ import annotations
import argparse, contextlib, functools, json, os, threading
from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

PUBLIC=Path(__file__).resolve().parents[2]/"public"

AUTH="""window.APP_CONFIG={API_URL:location.origin,WS_URL:'ws://'+location.host+'/ws/voice',AUTH_TOKEN:'fixture',CONVERSATION_ID:'chat-A'};
window.VOICE_AUTH_STATE={authenticated:true,user:{id:'fixture-owner'},conversationId:'chat-A'};
window.VOICE_AUTH_READY=Promise.resolve(window.VOICE_AUTH_STATE);"""
SOCKET="""window.fixtureWrites=[];class WS{
static CONNECTING=0;static OPEN=1;static CLOSING=2;static CLOSED=3;
constructor(){this.readyState=0;this.bufferedAmount=0;window.fixtureWS=this;setTimeout(()=>{this.readyState=1;this.onopen?.();this.emit({type:'status',status:'connected'})},50)}
emit(m){this.onmessage?.({data:JSON.stringify(m)})}
send(w){if(typeof w!=='string')return;const d=JSON.parse(w);window.fixtureWrites.push(d);if(d.type==='auth')setTimeout(()=>this.emit({type:'status',status:'authenticated'}),5);if(d.type==='ping')this.emit({type:'pong'});}
close(){this.readyState=3;this.onclose?.({code:1000})}};window.WebSocket=WS;"""

class Fixture(SimpleHTTPRequestHandler):
    def __init__(self,*args,**kwargs):super().__init__(*args,directory=str(PUBLIC),**kwargs)
    def log_message(self,*args):pass
    def send(self,body,ctype='application/json',code=200):
        b=body.encode();self.send_response(code);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
    def do_GET(self):
        p=urlsplit(self.path).path
        if p=='/auth.js':return self.send(AUTH,'application/javascript')
        if p in ['/google-auth.js','/personal-panel.js','/knowledge.js','/actions.js']:return self.send('// extension omitted in isolated platform checks','application/javascript')
        if p=='/knowledge.css':return self.send('','text/css')
        if p=='/health':return self.send('{}')
        if p=='/api/platform/voice':return self.send('{"settings":{"voice":"Puck"}}')
        if p=='/api/platform/retention':return self.send('{"days":0}')
        if p=='/api/personal/notes':return self.send('{"notes":[{"title":"DSA","body":"Binary search needs ordered input."}]}')
        if p.startswith('/api/'):return self.send('{}')
        return super().do_GET()

def main():
    arg=argparse.ArgumentParser();arg.add_argument('--chromium',default=None);arg.add_argument('--screenshot',default=None);args=arg.parse_args()
    server=ThreadingHTTPServer(('127.0.0.1',0),Fixture);threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as pl:
            browser=pl.chromium.launch(headless=True,executable_path=args.chromium)
            ctx=browser.new_context(viewport={'width':390,'height':844},permissions=[])
            ctx.add_init_script(SOCKET)
            ctx.route('https://**/*',lambda r:r.abort()) # no live services
            page=ctx.new_page();page.set_default_timeout(10000)
            page.goto(f'http://127.0.0.1:{server.server_port}/index.html',wait_until='domcontentloaded')
            page.wait_for_function("window.VoicePlatform && !document.getElementById('recordButton').disabled")
            page.get_by_role('button',name='Workspace',exact=True).focus();page.keyboard.press('Enter')
            assert page.get_by_role('dialog').is_visible()
            page.get_by_label('Caption size').select_option('1.5');page.get_by_label('Contrast',exact=True).select_option('high')
            assert page.locator('html').evaluate("n=>n.classList.contains('pf-contrast')")
            page.get_by_label('Local draft',exact=True).fill('Revise binary search tomorrow');page.get_by_role('button',name='Save draft on device').click()
            page.get_by_role('button',name='Cache current notes').click();page.get_by_text('DSA',exact=True).wait_for()
            page.keyboard.press('Escape');assert not page.get_by_role('dialog').is_visible()
            page.keyboard.press('Alt+m');assert page.locator('#platform-mute').get_attribute('aria-pressed')=='true'
            # A harmless markup-looking title stays literal and cannot create DOM.
            page.evaluate("""VoicePlatform.onServerMessage({type:'tool_result',name:'save_note',id:'x',result:{title:'<b>Revision</b>'}})""")
            assert page.locator('.pf-card b').count()==0 and page.get_by_text('<b>Revision</b>',exact=True).is_visible()
            page.evaluate("""VoicePlatform.onServerMessage({type:'tool_result',name:'save_note',id:'x',result:{title:'duplicate'}})""")
            assert page.locator('.pf-card').count()==1
            page.get_by_role('button',name='Workspace',exact=True).click()
            page.get_by_label('Transcript correction',exact=False).fill('I meant binary search.')
            page.get_by_role('button',name='Review correction').click();assert page.locator('#textInput').input_value().endswith('I meant binary search.')
            assert page.evaluate("fixtureWrites.filter(x=>x.type==='text').length")==0
            page.get_by_role('button',name='Workspace',exact=True).click();page.locator('#pf-close').focus()
            if args.screenshot: page.screenshot(path=args.screenshot)
            # Offline drafts survive the network transition, are never automatically sent.
            ctx.set_offline(True);page.locator('#platform-net').wait_for(state='visible')
            page.get_by_role('button',name='Review in message box').click();assert 'Reconnect' in page.locator('#pf-status').inner_text()
            assert page.get_by_label('Local draft',exact=True).input_value()=='Revise binary search tomorrow'
            ctx.set_offline(False);page.wait_for_function("navigator.onLine")
            assert page.evaluate("fixtureWrites.filter(x=>x.type==='text').length")==0
            page.evaluate("window.dispatchEvent(new Event('voice-assistant:logout'))")
            assert page.evaluate("localStorage.getItem('va-platform:v1:fixture-owner:draft')===null")
            assert page.evaluate("localStorage.getItem('va-platform:v1:fixture-owner:notes')===null")
            print('PASS Chromium: keyboard dialogue/focus, large captions, contrast, mute, literal result cards/dedup, correction preview, offline draft & note snapshot, no replay, logout cleanup.')
            browser.close()
    finally:server.shutdown();server.server_close()

if __name__=='__main__':main()
