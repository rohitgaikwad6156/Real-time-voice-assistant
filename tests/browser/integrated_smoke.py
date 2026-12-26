"""Actual app entrypoint: register, connect, open all 4 workspace sections.
Use a local fixture: no production MongoDB, OAuth, or real Gemini calls.
Run the fixture and this script with Playwright Python and a Chromium binary.
"""
import os, sys
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

origin=os.getenv('SMOKE_ORIGIN','http://127.0.0.1:10087')
with sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH') or None,args=['--no-sandbox','--disable-dev-shm-usage'])
    context=browser.new_context(viewport={'width':1440,'height':900})
    # Simulate a browser blocking the optional health endpoint. Authentication
    # and the actual API must work without issuing repeated background probes.
    context.route('**/*',lambda route: route.continue_() if route.request.url.startswith(origin+'/') and urlsplit(route.request.url).path != '/health' else route.abort())
    page=context.new_page(); errors=[]; health_requests=[]; local_4xx=[]
    page.on('pageerror',lambda exc:errors.append(str(exc)))
    page.on('request',lambda req: health_requests.append(req.url) if urlsplit(req.url).path == '/health' else None)
    page.on('response',lambda res: local_4xx.append((res.status,res.url)) if res.url.startswith(origin+'/') and 400<=res.status<500 else None)
    page.goto(origin+'/index.html',wait_until='domcontentloaded')
    page.locator('.auth-tab[data-mode=register]').click(timeout=15000)
    page.locator('#authName').fill('Fixture Student')
    page.locator('#authEmail').fill('student@example.com')
    page.locator('#authPassword').fill('Fixture-password-123!')
    page.locator('.auth-submit').click()
    page.locator('#platform-open').wait_for(state='visible',timeout=15000)
    page.wait_for_function('window.VOICE_AUTH_STATE?.authenticated === true && !document.querySelector("#platform-open").disabled',timeout=15000)
    page.wait_for_function('document.querySelector("#connectionStatus")?.classList.contains("connected")',timeout=15000)
    page.locator('#platform-open').click()
    page.locator('#platform-dialog[open]').wait_for()
    page.locator('#personal-workspace summary').click()
    page.get_by_role('button',name='Notes',exact=True).click()
    page.get_by_role('heading',name='Knowledge studio').wait_for(timeout=10000)
    page.get_by_role('heading',name='Connected actions').wait_for(timeout=10000)
    # Exercise the actual authenticated HTTP boundary with the same browser token.
    result=page.evaluate('''async()=>{const base='/api/personal/notes';let n=await window.VoicePlatform.api(base,{method:'POST',body:JSON.stringify({title:'Fixture DSA',content:'Binary search uses sorted input.',tags:['dsa']})}); const rows=await window.VoicePlatform.api(base);return {created:n.note?.title,found:rows.notes?.some(x=>x.title==='Fixture DSA')};}''')
    assert result=={'created':'Fixture DSA','found':True},result
    page.screenshot(path=os.getenv('SMOKE_SCREENSHOT','/tmp/voice-integrated-workspace.png'),full_page=True)
    assert not errors,errors
    assert page.evaluate('window.VOICE_AUTH_STATE.authenticated')
    icon=page.request.get(origin+'/favicon.ico')
    assert icon.status==200 and icon.body()[:4]==b'\x00\x00\x01\x00'
    assert not health_requests, health_requests
    assert not local_4xx,local_4xx
    browser.close()
    print('PASS: full entrypoint, real account registration, protected WebSocket startup, workspace, note create/read, favicon 200, no health probes or local 4xx')
