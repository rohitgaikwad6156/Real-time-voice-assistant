/* Knowledge Studio: only sends explicitly submitted content. No implicit screen capture or model calls. */
(() => {
  'use strict';
  function mount(){
    const host=document.getElementById('knowledge-mount'); if(!host||host.dataset.mounted) return;
    host.dataset.mounted='yes';
    const el=(tag,txt,cls)=>{const n=document.createElement(tag);if(txt!=null)n.textContent=txt;if(cls)n.className=cls;return n};
    const config=()=>window.APP_CONFIG||{};
    const scope=()=>String(config().AUTH_TOKEN||'')+'\n'+String(config().CONVERSATION_ID||'');
    const api=async (path,opts={})=>{
      const initial=scope(),c=config();if(!c.AUTH_TOKEN||!c.API_URL)throw Error('Sign in first.');
      const headers={Authorization:'Bearer '+c.AUTH_TOKEN};let body=opts.body;
      if(body&&!(body instanceof FormData)){headers['Content-Type']='application/json';body=JSON.stringify(body)}
      const r=await fetch(c.API_URL.replace(/\/$/,'')+'/api/knowledge'+path,{method:opts.method||(body?'POST':'GET'),headers,body,
        cache:'no-store',credentials:'omit',signal:opts.signal});
      if(initial!==scope())throw Error('The active conversation changed.');
      if(!r.ok){let d={};try{d=await r.json()}catch{}throw Error(typeof d.detail==='string'?d.detail:'Request failed ('+r.status+'). Check the selected inputs.')}
      const payload=await (opts.blob?r.blob():r.json());if(initial!==scope())throw Error('The active conversation changed.');return payload;
    };
    const shell=el('section',null,'knowledge-studio');host.append(shell);
    const head=el('header');head.append(el('small','ASSISTANT WORKSPACE'),el('h2','Knowledge studio'),el('p','Ask questions with sources, work through a lesson, or rehearse an interview.'));
    const banner=el('div',null,'knowledge-banner');banner.hidden=true;banner.setAttribute('role','status');head.append(banner);shell.append(head);
    const status=el('p',null,'knowledge-status');status.setAttribute('role','status');shell.append(status);
    const panels=el('div',null,'knowledge-panels');shell.append(panels);
    const say=s=>{status.textContent=s};
    const out=(box,s)=>{box.replaceChildren();if(s)box.append(el('p',s));};
    const panel=(title,hint)=>{const d=el('details'),sum=el('summary',title);d.append(sum,el('p',hint));panels.append(d);return d};
    const input=(p,label,kind='text',preset='',hint='')=>{let n=el(kind==='area'?'textarea':'input'),l=el('label',label);
      if(kind!=='area')n.type=kind;if(hint)n.placeholder=hint;if(kind!=='file')n.value=preset;if(kind==='password')n.autocomplete='off';l.append(n);p.append(l);return n};
    const select=(p,label,options)=>{const l=el('label',label),s=el('select');for(const [v,t] of options)s.add(new Option(t,v));l.append(s);p.append(l);return s};
    const check=(p,label)=>{const l=el('label',null,'knowledge-check'),n=el('input');n.type='checkbox';l.append(n,document.createTextNode(label));p.append(l);return n};
    const btn=(p,t,fn)=>{const b=el('button',t);b.type='button';p.append(b);b.addEventListener('click',async()=>{
      if(b.disabled)return;b.disabled=true;const s=scope();try{say('');await fn(b)}catch(e){if(s===scope()&&e.name!=='AbortError')say(e.message||'Could not complete request.')}finally{b.disabled=false}
    });return b};
    const results=p=>{const n=el('div',null,'knowledge-results');n.setAttribute('aria-live','polite');p.append(n);return n};
    const req=(s,msg)=>{s=(s||'').trim();if(!s)throw Error(msg);return s};
    const cite=(box,rows)=>{for(const s of rows||[]){const d=el('details');d.append(el('summary','['+s.source+'] '+s.title+(s.page?' · p. '+s.page:'')),el('blockquote',s.text));box.append(d);
      if(s.kind==='document')btn(d,'Inspect source page',async()=>{const data=await api('/documents/'+encodeURIComponent(s.id)+'/pages/'+s.page);
        const prev=d.querySelector('pre');if(prev)prev.remove();d.append(el('pre',data.text||'No extractable text on this page.'))});
      if(s.kind==='document'&&/\.pdf$/i.test(s.title)){btn(d,'Get original PDF page',async()=>{const b=await api('/documents/'+encodeURIComponent(s.id)+'/pdf',{blob:true});const objectURL=URL.createObjectURL(b);const a=el('a','Open original · page '+s.page);a.href=objectURL+'#page='+s.page;a.target='_blank';a.rel='noopener noreferrer';d.append(a);setTimeout(()=>{URL.revokeObjectURL(objectURL);a.remove()},60000)})}
      if(s.kind==='web'){try{const u=new URL(s.url);if(u.protocol==='https:'){const a=el('a','Open publisher source');a.href=u.href;a.target='_blank';a.rel='noopener noreferrer';d.append(a)}}catch{}}
    }};
    const discuss=(box,txt)=>btn(box,'Discuss in voice chat',async()=>{if(typeof window.VOICE_KNOWLEDGE_SEND_TEXT!=='function'||!await window.VOICE_KNOWLEDGE_SEND_TEXT(txt.slice(0,3200)))throw Error('Start your voice or text chat first.');say('Sent to the current chat.')});
    const docs=panel('01 / Sources & research','Files stay in your signed-in library. Model answers use only the selected excerpts; web search is a separate opt-in action.');
    const uploader=input(docs,'Upload a PDF, UTF-8 document or source file','file');uploader.accept='.pdf,.txt,.md,.csv,.py,.js,.ts,.cpp,.c,.h,.java,.json,.sql,.log,.html,.css,.rs,.go';
    const docsel=select(docs,'Search scope',[['','All my documents and notes']]);const cardout=results(docs);
    async function refresh(){const current=docsel.value,d=await api('/documents');docsel.replaceChildren(new Option('All my documents and notes',''));for(const s of d.documents)docsel.add(new Option(s.title,s.id));if([...docsel.options].some(o=>o.value===current))docsel.value=current}
    btn(docs,'Upload and index',async()=>{const f=uploader.files[0];if(!f||f.size>4194304)throw Error('Choose a PDF or text file up to 4 MiB.');
      const fd=new FormData();fd.append('file',f);const r=await api('/documents',{body:fd});await refresh();docsel.value=r.id;
      const skipped=r.pages.filter(x=>x.method==='unreadable').map(x=>x.page);say('Indexed '+r.page_count+' page(s).'+(skipped.length?' Unreadable pages: '+skipped.join(', '):''));uploader.value=''});
    btn(docs,'Refresh sources',refresh);
    btn(docs,'Delete selected document',async()=>{const id=req(docsel.value,'Select a single document.');if(!confirm('Permanently remove this document, its source pages and linked saved lessons?'))return;
      await api('/documents/'+encodeURIComponent(id),{method:'DELETE'});await refresh();out(cardout,'Document removed.')});
    const q=input(docs,'Question','area','','Explain how binary search works.'),pg=input(docs,'Specific PDF page (optional)','number');pg.min=1;pg.max=40;
    function researchAnswer(r){out(cardout,r.answer);for(const c of r.claims||[])cardout.append(el('blockquote','['+c.source+'] '+c.quote));if(r.retrieved_at)cardout.append(el('small','Searched '+new Date(r.retrieved_at).toLocaleString()+'. '+r.evidence_type));
      cite(cardout,r.sources);if(r.answer&&r.claims?.length)discuss(cardout,r.answer)}
    btn(docs,'Ask my sources',async()=>{const query=req(q.value,'Enter a question.');researchAnswer(await api('/ask',{body:{query,document_id:docsel.value||null,page:pg.value?Number(pg.value):null}}))});
    btn(docs,'Search the public web',async()=>{researchAnswer(await api('/web',{body:{query:req(q.value,'Enter a web research question.')}}))});

    const visuals=panel('02 / Visual questions','Select one image or share a tab/window. Preview stays on this device until you click Ask about frame. A submitted image goes to the configured vision provider and is not stored by this app.');
    const image=input(visuals,'Image','file');image.accept='image/jpeg,image/png,image/webp';
    const vq=input(visuals,'Question about the image or shared frame','text','','What does the visible error message mean?');
    const video=el('video');video.muted=true;video.autoplay=true;video.playsInline=true;video.hidden=true;video.setAttribute('aria-label','Local preview of selected screen');visuals.append(video);
    const vo=results(visuals);let stream=null,generation=0,controller=null,lastFrame=0,timeout=null;
    function stop(){generation++;if(controller)controller.abort();controller=null;clearTimeout(timeout);if(stream)stream.getTracks().forEach(t=>t.stop());stream=null;video.srcObject=null;video.hidden=true;banner.hidden=true;banner.replaceChildren()}
    function showVision(r){out(vo,r.answer);if(r.visible_text)vo.append(el('blockquote',r.visible_text));if(r.uncertainty)vo.append(el('p',r.uncertainty));vo.append(el('small','One '+r.source+' frame. Inspected '+new Date(r.inspected_at).toLocaleTimeString()+'. Not a live view.'));discuss(vo,'From a previously submitted '+r.source+' still image: '+r.answer)}
    async function askImage(blob,kind,signal){const f=new FormData();f.append('file',blob,'evidence.'+(blob.type==='image/png'?'png':'jpg'));f.append('question',req(vq.value,'Enter a visual question.'));
      f.append('conversation_id',req(config().CONVERSATION_ID,'Open a conversation first.'));f.append('kind',kind);return api('/vision',{body:f,signal})}
    btn(visuals,'Ask about uploaded image',async()=>{const f=image.files[0];if(!f||f.size>3145728)throw Error('Choose one image up to 3 MiB.');showVision(await askImage(f,'upload'));image.value=''});
    btn(visuals,'Choose a tab or window',async()=>{if(!navigator.mediaDevices?.getDisplayMedia)throw Error('Screen selection is unavailable in this browser.');
      stop();const mark=generation;const s=await navigator.mediaDevices.getDisplayMedia({video:true,audio:false});if(mark!==generation){s.getTracks().forEach(t=>t.stop());return}
      stream=s;stream.getVideoTracks()[0].addEventListener('ended',stop,{once:true});video.srcObject=stream;video.hidden=false;
      banner.hidden=false;banner.append(document.createTextNode('Sharing selected screen · local preview only. '));btn(banner,'Stop sharing',stop);timeout=setTimeout(stop,300000);await video.play()});
    btn(visuals,'Ask about this frame',async()=>{if(!stream||!video.videoWidth)throw Error('Choose a screen and wait for its preview.');if(Date.now()-lastFrame<8000)throw Error('Wait eight seconds before sending another frame.');
      req(vq.value,'Enter a visual question.');lastFrame=Date.now();const mark=generation;controller=new AbortController();const signal=controller.signal,canvas=el('canvas'),s=Math.min(1,1400/video.videoWidth);
      canvas.width=Math.max(1,Math.round(video.videoWidth*s));canvas.height=Math.max(1,Math.round(video.videoHeight*s));canvas.getContext('2d').drawImage(video,0,0,canvas.width,canvas.height);
      const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/jpeg',.78));if(!blob||mark!==generation||!stream||signal.aborted)return;
      const r=await askImage(blob,'selected_screen',signal);if(mark===generation&&!signal.aborted)showVision(r)});
    btn(visuals,'Stop sharing',stop);window.addEventListener('pagehide',stop);
    const study=panel('03 / Tutor & spaced review','Generate a short lesson, example and quiz. Select a document above to ground the lesson. Save a study session to grade attempts and schedule card reviews.');
    const topic=input(study,'Topic','text','','Binary search'),lang=input(study,'Teaching language','text','English'),goal=input(study,'Learning goal (optional)');const saveStudy=check(study,'Save lesson, quiz attempts and revision cards to my account');
    let lessonId=null;const so=results(study),answer=input(study,'My quiz answer','area');
    btn(study,'Start lesson',async()=>{const r=await api('/lessons',{body:{topic:req(topic.value,'Enter a topic.'),language:lang.value,goal:goal.value,document_id:docsel.value||null,conversation_id:config().CONVERSATION_ID||null,save:saveStudy.checked}});
      lessonId=r.lesson_id;out(so,r.explanation);so.append(el('pre',r.worked_example),el('strong','Quiz: '+r.quiz),el('p',r.evidence_type));cite(so,r.sources);
      if(lessonId)so.append(el('small','Saved; review cards are due now.'));discuss(so,r.explanation+'\nQuiz: '+r.quiz)});
    btn(study,'Grade my answer',async()=>{if(!lessonId)throw Error('Start a saved lesson to record an attempt.');const r=await api('/lessons/'+lessonId+'/attempt',{body:{answer:req(answer.value,'Enter your answer.') }});
      so.append(el('p',r.outcome+': '+r.feedback),el('p','Reason: '+r.why))});
    btn(study,'Show due cards',async()=>{const r=await api('/review');out(so,r.cards.length?'Due for review':'No cards due.');
      for(const c of r.cards){const d=el('details');d.append(el('summary',c.front),el('p',c.back));so.append(d);for(const rating of ['again','hard','good'])btn(d,rating,async()=>{const x=await api('/lessons/'+c.lesson_id+'/cards/'+c.id,{body:{rating}});d.replaceWith(el('p','Next review: '+new Date(x.due_at).toLocaleString()))})}});
    btn(study,'Open saved lessons',async()=>{const r=await api('/lessons');out(so,r.lessons.length?'Select a saved lesson.':'No saved lessons.');
      for(const item of r.lessons)btn(so,item.topic,async()=>{const d=await api('/lessons/'+item.id);lessonId=item.id;out(so,d.explanation);so.append(el('pre',d.worked_example),el('strong','Quiz: '+d.quiz));cite(so,d.sources);
        for(const a of d.attempts||[])so.append(el('p',a.outcome+': '+a.feedback));discuss(so,'Please help me save a revision note from this lesson: '+d.explanation);
        btn(so,'Delete saved lesson',async()=>{if(!confirm('Delete this lesson, attempts and revision cards?'))return;await api('/lessons/'+item.id,{method:'DELETE'});lessonId=null;out(so,'Lesson deleted.')})})});
    const coding=panel('04 / Coding helper','Review a snippet, a selected local file, or one GitHub source file. Code is sent for review only; nothing is run or applied.');
    const filename=input(coding,'Filename or repository-relative path','text','snippet.cpp'),repo=input(coding,'GitHub owner/repository (optional)'),ref=input(coding,'Branch or revision (optional)'),code=input(coding,'Paste code','area');
    const file=input(coding,'Or load local source file','file');file.addEventListener('change',async()=>{const f=file.files[0];if(!f)return;if(f.size>48000){say('Choose a source file smaller than 48 KB.');return}code.value=await f.text();filename.value=f.name;repo.value=''});
    const tok=input(coding,'Optional read-only GitHub token for this request (private repository only)','password');const err=input(coding,'Compiler error or question','area');const co=results(coding);
    btn(coding,'Review code',async()=>{const token=tok.value;tok.value='';const r=await api('/code',{body:{question:req(err.value,'Enter an error or question.'),filename:filename.value,code:code.value,repository:repo.value.trim(),ref:ref.value.trim(),token:token||null}});
      out(co,r.explanation);co.append(el('small',r.filename+(r.line_start?' · lines '+r.line_start+'–'+r.line_end:'')+' · reviewed, not executed or applied.'),el('pre',r.snippet),el('p',r.uncertainty));discuss(co,r.explanation)});
    const interview=panel('05 / Mock interview','Practice one answer at a time. You control which transcript is evaluated or saved; no audio recordings are stored here.');
    const role=input(interview,'Interview role','text','Junior software engineer'),level=select(interview,'Difficulty',[['beginner','Beginner'],['intermediate','Intermediate'],['advanced','Advanced']]);
    const io=results(interview),transcript=input(interview,'Review or edit my answer transcript','area'),reviewed=check(interview,'I reviewed this exact answer and want feedback'),saveInterview=check(interview,'Save my reviewed transcript and feedback');
    let question='',session=null,started=0,follow='';const resetQ=s=>{question=s;started=Date.now();out(io,s);io.append(el('small','Rubric: relevance, clarity and technical correctness. Timer started.'));transcript.value='';reviewed.checked=false};
    btn(interview,'New interview',async()=>{const r=await api('/interview/question',{body:{role:req(role.value,'Enter an interview role.'),level:level.value}});session=null;follow='';resetQ(r.question)});
    btn(interview,'Copy last chat answer for review',async()=>{const msgs=document.querySelectorAll('.user-turn .turn-bubble:not(.turn-interim)');if(!msgs.length)throw Error('No completed user turn. Type or dictate into the answer field instead.');transcript.value=msgs[msgs.length-1].textContent.slice(0,3500);reviewed.checked=false});
    transcript.addEventListener('input',()=>{reviewed.checked=false});
    btn(interview,'Evaluate reviewed answer',async()=>{if(!question||!reviewed.checked)throw Error('Get a question, then review and approve your answer.');
      const r=await api('/interview/feedback',{body:{question,answer:transcript.value,role:role.value,level:level.value,reviewed:true,elapsed_seconds:Math.min(14400,Math.round((Date.now()-started)/1000)),save:saveInterview.checked,session_id:saveInterview.checked?session:null}});
      if(r.session_id)session=r.session_id;follow=r.follow_up;out(io,r.summary);io.append(el('small','Answer time: '+r.elapsed_seconds+' seconds · '+(r.saved?'Saved':'Not saved')));
      for(const [key,s] of Object.entries(r.scores)){io.append(el('p',key.replaceAll('_',' ')+': '+(s.score??'unscored')+' · '+s.feedback));if(s.quote)io.append(el('blockquote',s.quote))}
      if(follow)btn(io,'Next follow-up',async()=>{resetQ(follow);follow=''})});
    btn(interview,'Delete this saved interview',async()=>{if(!session)throw Error('No saved interview in this session.');if(!confirm('Delete this saved interview and its transcript?'))return;
      await api('/interviews/'+session,{method:'DELETE'});session=null;out(io,'Saved interview deleted.')});
    btn(interview,'Open past interviews',async()=>{const r=await api('/interviews');out(io,r.interviews.length?'Select a saved interview.':'No saved interviews.');
      for(const it of r.interviews)btn(io,it.role+' · '+it.difficulty,async()=>{const d=await api('/interviews/'+it.id);session=it.id;role.value=d.role;level.value=d.level;follow='';question='';
        out(io,'Interview summary · '+(d.rounds||[]).length+' reviewed answer(s).');for(const round of d.rounds||[]){const det=el('details');det.append(el('summary',round.question),el('blockquote',round.answer),el('p',round.feedback.summary));io.append(det);
          for(const [key,score] of Object.entries(round.feedback.scores||{}))det.append(el('p',key.replaceAll('_',' ')+': '+(score.score??'unscored')+' · '+score.feedback))}
        const next=d.rounds?.at(-1)?.feedback?.follow_up;if(next)btn(io,'Continue with follow-up',async()=>resetQ(next))})});
    let lastScope=scope();setInterval(()=>{if(scope()!==lastScope){lastScope=scope();stop();lessonId=null;session=null;question='';follow='';for(const x of [so,co,io,vo,cardout])out(x,'');for(const x of [transcript,code,err,q,vq,answer,tok,image,uploader])x.value='';
      docsel.replaceChildren(new Option('All my documents and notes',''));reviewed.checked=false;saveInterview.checked=false;saveStudy.checked=false;say('')}},500);
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',mount,{once:true});else mount();
})();
