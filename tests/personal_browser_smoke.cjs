// Optional live-browser smoke: npm Playwright, a Chromium executable, Python dev requirements.
const {chromium}=require('playwright'),{spawn}=require('node:child_process'),path=require('node:path'),net=require('node:net');
(async()=>{
 const probe=net.createServer();await new Promise((ok,no)=>probe.listen(0,'127.0.0.1',ok).on('error',no));const port=probe.address().port;await new Promise(ok=>probe.close(ok));
 const server=spawn(process.env.PYTHON||'python',[path.join(__dirname,'personal_browser_fixture.py'),String(port)],{stdio:'inherit'});
 let browser;
 try{
  const url='http://127.0.0.1:'+port;
  let up=false;for(let i=0;i<150;i++){if(server.exitCode!==null)throw Error('Fixture exited');
   try{if((await fetch(url)).ok){up=true;break;}}catch{}await new Promise(ok=>setTimeout(ok,300));}
  if(!up)throw Error('Fixture did not start');browser=await chromium.launch({headless:true,...(process.env.CHROMIUM_PATH?{executablePath:process.env.CHROMIUM_PATH}:{})});
  const p=await browser.newPage();const faults=[];p.on('pageerror',e=>faults.push(e.message));p.on('dialog',d=>d.accept());
  await p.goto(url);await p.locator('#personal-workspace summary').click();
  const button=n=>p.getByRole('button',{name:n,exact:true});
  await button('Confirm').click();await button('Settings').click();await p.getByRole('heading',{name:'style',exact:true}).waitFor();
  await button('Notes').click();await p.getByLabel('Note title').fill('HTML stays text');await p.getByLabel('Note text').fill('<b>DSA</b>');
  await button('Save note').click();await p.getByRole('heading',{name:'HTML stays text'}).waitFor();await p.getByText('<b>DSA</b>',{exact:true}).waitFor();
  await button('Edit').click();await p.getByLabel('Note text').fill('Revised content');await button('Save note').click();await p.getByText('Revised content',{exact:true}).waitFor();
  await button('Search').click();await button('Summarize the current chat').click();await p.getByText('Suggested only: I should practise Java tomorrow.').waitFor();
  await button('Projects').click();await p.getByLabel('Project title').fill('College demo');await p.getByLabel('Goal',{exact:true}).fill('Show voice notes');
  await button('Create project').click();await p.getByLabel('Next milestone').fill('Check mic');await button('Add milestone').click();await button('Complete: Check mic').click();await button('Reopen: Check mic').waitFor();
  await button('Reminders').click();await p.getByLabel('Reminder',{exact:true}).fill('Rehearse');const tomorrow=new Date(Date.now()+86400000).toISOString().slice(0,16);
  await p.getByLabel('Local date/time').fill(tomorrow);await button('Review and schedule').click();await p.getByRole('heading',{name:'Rehearse'}).waitFor();
  await button('Cancel').click();await p.getByText(/· cancelled/).waitFor();
  if(faults.length)throw Error(faults.join('; '));console.log('PASS: approve memory; create/edit safe note; cited summary; project lifecycle; review, create and cancel reminder; zero page errors.');
 }finally{if(browser)await browser.close();server.kill('SIGTERM');}
})().catch(e=>{console.error(e);process.exitCode=1});
