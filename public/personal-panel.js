/* Personal workspace: text-only rendering, server-authenticated requests, never stores tokens/data. */
(() => {
  'use strict';
  const node=(tag,txt)=>{const e=document.createElement(tag);if(txt!==undefined)e.textContent=txt;return e;};
  const state=()=>window.VOICE_AUTH_STATE||{};
  const api=(path,verb='GET',body)=>window.VoicePlatform.api('/api/personal'+path,
    {method:verb,...(body?{headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
  const enc=encodeURIComponent;
  function mount(){
    const host=document.getElementById('personal-mount')||document.getElementById('platform-extensions');
    if(!host||document.getElementById('personal-workspace'))return false;
    const box=node('details');box.id='personal-workspace';
    const header=node('summary','Personal workspace');box.append(header);host.append(box);
    const status=node('p');status.setAttribute('role','status');
    const tabs=node('nav');tabs.setAttribute('aria-label','Personal workspace sections');
    const view=node('div');box.append(tabs,status,view);let current='Inbox',epoch=0;
    const boundary=()=>[state().user?.id,state().conversationId].join('|');
    const stale=(n,b)=>n!==epoch||b!==boundary()||!box.open;
    const form=(label,type='text',value='')=>{const wrap=node('label',label+' '),i=node(type==='textarea'?'textarea':'input');
      if(type!=='textarea')i.type=type;i.value=value;wrap.append(i);return [wrap,i];};
    const pick=(label,vals,value)=>{const wrap=node('label',label+' '),sel=node('select');
      for(const v of vals){const opt=node('option',v);opt.value=v;sel.append(opt);}sel.value=value;wrap.append(sel);return [wrap,sel];};
    function btn(text,run,parent=view){const el=node('button',text);el.type='button';el.addEventListener('click',async()=>{el.disabled=true;
      try{await run();}catch(e){status.textContent=e.message||'Could not complete this action.';}finally{el.disabled=false;}});
      parent.append(el);return el;}
    function card(title,body){const art=node('article');art.append(node('h4',title),node('p',body));view.append(art);return art;}
    async function refresh(){
      const n=++epoch,b=boundary();if(!box.open)return;status.textContent='Loading…';view.replaceChildren();
      try {
        if(current==='Inbox'){
          const [a,p]=await Promise.all([api('/notifications'),api('/proposals')]);if(stale(n,b))return;
          for(const x of p.proposals){const row=card('Confirm '+x.kind,x.label);
            for(const action of ['confirm','dismiss'])btn(action==='confirm'?'Confirm':'Dismiss',async()=>{await api('/proposals/'+enc(x.id)+'/'+action,'POST');await refresh();},row);}
          for(const x of a.notifications){const row=card(x.title,x.body);row.append(node('small',new Date(x.created_at).toLocaleString()));
            if(!x.read_at)btn('Mark read',async()=>{await api('/notifications/'+enc(x.id)+'/read','POST');await refresh();},row);}
          if(!a.notifications.length&&!p.proposals.length)view.append(node('p','No notifications or approvals.'));
        }else if(current==='Settings'){
          const {settings:s,available_modes:modes}=await api('/settings');if(stale(n,b))return;
          const [mode,m]=pick('Assistant mode',modes,s.mode),[zone,z]=form('Timezone','text',s.timezone),
            [time,t]=form('Daily briefing','time',s.briefing_time),[q1,qa]=form('Quiet from','time',s.quiet_start),
            [q2,qb]=form('Quiet until','time',s.quiet_end),[city,c]=form('Weather city','text',s.weather_city||''),
            [priv,p]=form('Private memory mode','checkbox'),[enable,e]=form('Enable daily briefing','checkbox');
          p.checked=s.private_session;e.checked=s.briefing_enabled;
          view.append(mode,zone,priv,enable,time,q1,q2,city);const boxes={};
          for(const k of ['tasks','weather','calendar']){const [wrap,input]=form('Include '+k,'checkbox');input.checked=(s.briefing_sources||[]).includes(k);boxes[k]=input;view.append(wrap);}
          btn('Save settings',async()=>{await api('/settings','PATCH',{mode:m.value,timezone:z.value,private_session:p.checked,
            briefing_enabled:e.checked,briefing_time:t.value,quiet_start:qa.value,quiet_end:qb.value,
            briefing_sources:Object.keys(boxes).filter(k=>boxes[k].checked),...(c.value?{weather_city:c.value}:{})});await refresh();});
          view.append(node('p','Private memory mode stops new personal memories. It does not turn off normal chat history.'));
          const {memories}=await api('/memories');if(stale(n,b))return;
          for(const x of memories){const row=card(x.key,x.value);btn('Forget',async()=>{if(confirm('Forget this preference?')){await api('/memories/'+enc(x.key),'DELETE');await refresh();}},row);}
          const [key,k]=form('Memory key'),[val,v]=form('Confirmed preference');view.append(key,val);
          btn('Save or correct preference',async()=>{await api('/memories','PUT',{key:k.value,value:v.value,confirmed:true});await refresh();});
        }else if(current==='Notes'){
          const {notes}=await api('/notes');if(stale(n,b))return;
          const [tl,t]=form('Note title'),[bd,d]=form('Note text','textarea'),[tg,g]=form('Tags (comma separated)');view.append(tl,bd,tg);
          let editing=null;btn('Save note',async()=>{const p={title:t.value,content:d.value,tags:g.value.split(',').map(x=>x.trim()).filter(Boolean)};
            if(!editing&&state().conversationId)p.source_conversation_id=state().conversationId;
            await api('/notes'+(editing?'/'+enc(editing):''),editing?'PATCH':'POST',p);await refresh();});
          for(const x of notes){const row=card(x.title,x.content);btn('Edit',()=>{editing=x.id;t.value=x.title;d.value=x.content;g.value=(x.tags||[]).join(', ');t.focus();},row);
            btn('Export Markdown',()=>{const data='# '+x.title+'\n\n'+x.content+'\n\nTags: '+(x.tags||[]).join(', ')+(x.source_conversation_id?'\n\nSource: '+x.source_conversation_id:'');
              const url=URL.createObjectURL(new Blob([data],{type:'text/markdown'})),a=node('a');a.href=url;a.download='note.md';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);},row);
            btn('Delete',async()=>{if(confirm('Delete this note?')){await api('/notes/'+enc(x.id),'DELETE');await refresh();}},row);}
        }else if(current==='Reminders'){
          const [{reminders},{settings}]=await Promise.all([api('/reminders'),api('/settings')]);if(stale(n,b))return;
          const [tl,t]=form('Reminder'),[date,d]=form('Local date/time','datetime-local'),[repeat,r]=pick('Repeat',['none','daily','weekly'],'none');
          view.append(tl,date,repeat,node('p','Timezone: '+settings.timezone));let editing=null;
          btn('Review and schedule',async()=>{const p={title:t.value,remind_at:d.value,timezone:settings.timezone,recurrence:r.value},
            prev=await api('/reminders/preview','POST',p);if(!confirm(t.value+' at '+prev.local_time+' ('+prev.timezone+'), '+r.value+'?'))return;
            p.remind_at=prev.local_time;if(editing){await api('/reminders/'+enc(editing),'PATCH',{...p,action:'edit'});}
            else{if(state().conversationId)p.source_conversation_id=state().conversationId;await api('/reminders','POST',p);}await refresh();});
          for(const x of reminders){const row=card(x.title,x.remind_at+' · '+x.status);
            if(['cancelled','completed'].includes(x.status))continue;
            btn('Edit',()=>{editing=x.id;t.value=x.title;r.value=x.recurrence||'none';d.value='';d.focus();},row);
            for(const [label,p] of [['Snooze 10 min',{action:'snooze',minutes:10}],['Complete',{action:'complete'}],['Cancel',{action:'cancel'}]]){
              btn(label,async()=>{if(p.action==='cancel'&&!confirm('Cancel this reminder?'))return;await api('/reminders/'+enc(x.id),'PATCH',p);await refresh();},row);}}
        }else if(current==='Projects'){
          const {projects}=await api('/projects');if(stale(n,b))return;
          const [tl,t]=form('Project title'),[gl,g]=form('Goal');view.append(tl,gl);
          btn('Create project',async()=>{await api('/projects','POST',{title:t.value,goal:g.value});await refresh();});
          for(const x of projects){const row=card(x.title,x.goal),[task,ti]=form('Next milestone');row.append(task);
            const patch=async(p)=>{await api('/projects/'+enc(x.id),'PATCH',p);await refresh();};
            btn('Add milestone',()=>patch({action:'add',task:ti.value}),row);
            for(const item of x.tasks||[])btn((item.status==='done'?'Reopen: ':'Complete: ')+item.title,()=>patch({action:item.status==='done'?'reopen':'finish',task_id:item.id}),row);
            const [log,l]=form('Progress update');row.append(log);btn('Record update',()=>patch({action:'progress',update:l.value}),row);
            btn('Weekly recap',async()=>{const recap=await api('/projects/'+enc(x.id)+'/weekly');if(stale(n,b))return;
              row.append(node('p','Recorded progress streak: '+recap.progress_streak_days+' day(s).'));
              for(const item of recap.last_seven_days)row.append(node('p',item.kind+': '+item.text));
              if(recap.next_open_task)row.append(node('p','Next open milestone: '+recap.next_open_task.title));},row);
            for(const u of (x.progress||[]).slice(-3))row.append(node('p',u.text));}
        }else if(current==='Search'){
          const [ql,q]=form('Search conversations');view.append(ql);
          const showSummary=async(cid)=>{
            const sum=await api('/chats/'+enc(cid)+'/summary');if(stale(n,b))return;
            const row=card(sum.title+' · extractive summary',sum.summary||'No saved messages.');
            for(const x of sum.sources){const source=node('details'),label=node('summary',x.role+': '+x.excerpt);source.append(label);row.append(source);
              source.addEventListener('toggle',async()=>{if(!source.open||source.dataset.loaded)return;try{
                const result=await api('/chats/'+enc(cid)+'/messages/'+enc(x.message_id));if(stale(n,b))return;source.append(node('p',result.message.text));source.dataset.loaded='yes';
              }catch{source.append(node('p','Source no longer available.'));}});}
            for(const x of sum.proposed_tasks)row.append(node('p','Suggested only: '+x.title));
            btn('Save summary as note',async()=>{await api('/notes','POST',{title:sum.title+' summary',content:sum.summary,tags:['summary'],
              source_conversation_id:cid,source_message_ids:sum.sources.slice(-5).map(x=>x.message_id)});status.textContent='Note saved.';},row);
            const nav=[...document.querySelectorAll('[data-conversation-id]')].find(el=>el.dataset.conversationId===cid&&!el.classList.contains('history-delete')&&el.tagName!=='BUTTON');
            if(nav)btn('Open original chat',()=>nav.click(),row);
          };
          if(state().conversationId)btn('Summarize the current chat',()=>showSummary(state().conversationId));
          btn('Find chats',async()=>{const res=await api('/chats?q='+enc(q.value));if(stale(n,b))return;
            if(!res.chats.length)status.textContent='No matching chats.';
            for(const c of res.chats)btn(c.title,()=>showSummary(c.conversation_id));});
        }
        if(!stale(n,b))status.textContent='';
      }catch(err){if(!stale(n,b))status.textContent=err.message||'Personal workspace unavailable.';}
    }
    for(const name of ['Inbox','Settings','Notes','Reminders','Projects','Search'])btn(name,async()=>{current=name;await refresh();},tabs);
    box.addEventListener('toggle',()=>{if(box.open)refresh();else{epoch++;view.replaceChildren();status.textContent='';}});
    window.addEventListener('voice:tool-result',()=>{if(box.open&&current==='Inbox')refresh();});
    const watch=async()=>{if(document.hidden||!state().authenticated)return;
      try{const b=boundary(),{count}=await api('/inbox-count');if(b!==boundary())return;
        header.textContent='Personal workspace'+(count?' ('+count+' new)':'');}catch{/* no offline claims */}};
    setInterval(watch,30000);watch();return true;
  }
  if(!mount()){
    const obs=new MutationObserver(()=>{if(mount())obs.disconnect();});
    obs.observe(document.documentElement,{childList:true,subtree:true});setTimeout(()=>obs.disconnect(),60000);
  }
})();
