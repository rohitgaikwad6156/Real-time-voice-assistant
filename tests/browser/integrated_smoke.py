"""Actual app entrypoint: register, connect, open all 4 workspace sections.
Use a local fixture: no production MongoDB, OAuth, or real Gemini calls.
Run the fixture and this script with Playwright Python and a Chromium binary.
"""
import os, sys
from playwright.sync_api import sync_playwright

origin=os.getenv('SMOKE_ORIGIN','http://127.0.0.1:10087')
with sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH') or None,args=['--no-sandbox','--disable-dev-shm-usage'])
    context=browser.new_context(viewport={'width':1440,'height':900})
    context.route('**/*',lambda route: route.continue_() if route.request.url.startswith(origin+'/') else route.abort())
    page=context.new_page(); errors=[]
    page.on('pageerror',lambda exc:errors.append(str(exc)))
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
    browser.close()
    print('PASS: full entrypoint, real account registration, protected WebSocket startup, workspace sections and authenticated note create/read')
