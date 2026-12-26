/* Connected actions: text-only previews and a separate, explicit human commit. */
(() => {
  "use strict";
  let mount;
  function el(tag,text){const e=document.createElement(tag);if(text!==undefined)e.textContent=String(text);return e;}
  function btn(label,fn){
    const b=el("button",label);b.type="button";b.addEventListener("click",async()=>{
      b.disabled=true;try{await fn();}catch(e){status(e.message||"Action unavailable.");}finally{b.disabled=false;}
    });return b;
  }
  function status(msg){const s=mount.querySelector('[data-action-status]');if(s)s.textContent=msg;}
  const api=(path,method="GET",data)=>window.VoicePlatform.api(path,{method,...(data===undefined?{}:{headers:{"Content-Type":"application/json"},body:JSON.stringify(data)})});
  function details(step){
    const wrap=el("div");const h=el("h5",step.kind.replaceAll("_"," ")+" · "+step.status);wrap.append(h);
    const data=step.payload||{};
    for(const [key,val] of Object.entries(data)){
      const line=el("p"), title=el("strong",key.replaceAll("_"," ")+": ");
      const value=key==="attachments"?val.map(x=>x.name+" ("+x.size+" bytes, SHA-256 "+x.sha+")").join("\n"):Array.isArray(val)?val.join(", "):String(val);
      line.style.whiteSpace="pre-wrap";line.append(title,document.createTextNode(value||"None"));wrap.append(line);
    }
    if(step.receipt)wrap.append(el("p","Verified receipt: "+JSON.stringify(step.receipt)));
    if(step.error)wrap.append(el("p",step.error));return wrap;
  }
  async function render(){
    const [connections,result]=await Promise.all([api("/api/connections"),api("/api/actions")]);
    mount.replaceChildren();mount.append(el("h3","Connected actions"));
    const st=el("p");st.setAttribute("role","status");st.dataset.actionStatus="";mount.append(st);
    mount.append(el("p","Ask the assistant for availability or a draft. Review every recipient, attachment, event or workflow step here before confirming."));
    if(!connections.configured)mount.append(el("p","Google actions aren’t configured on this server. Drafts still work."));
    const controls=el("div");
    for(const [cap,on] of Object.entries(connections.permissions||{})){
      const label=cap.replaceAll("_"," ");
      const b=btn((on?"Disconnect ":"Connect ")+label,async()=>{
        if(on){await api("/api/connections/google/"+cap,"DELETE");await render();status("Disconnected in this app. Google permissions can also be revoked in your Google account.");}
        else{const r=await api("/api/connections/google/"+cap+"/authorize","POST");
          const a=el("a","Open Google consent for "+label);a.href=r.authorization_url;a.target="_blank";a.rel="noopener noreferrer";st.replaceChildren(a,document.createTextNode(" · After consent, return and refresh actions."));}
      });
      b.disabled=!on&&!connections.configured;controls.append(b,document.createTextNode(" "));
    }
    controls.append(btn("Refresh actions",render));mount.append(controls);
    const form=el("details");form.append(el("summary","Attach a file to an email draft"));
    const picker=el("input");picker.type="file";picker.accept=".pdf,.txt,.png,.jpg,.jpeg";picker.setAttribute("aria-label","PDF, text or image up to one MiB");
    form.append(picker,btn("Upload attachment",async()=>{
      const file=picker.files[0];if(!file||file.size>1048576)throw Error("Choose a file up to 1 MiB.");
      const data=new FormData();data.append("file",file);
      const r=await window.VoicePlatform.api("/api/action-attachments",{method:"POST",body:data});
      status("Attachment "+r.name+" ready. Include this ID in your draft request: "+r.id);
    }));mount.append(form);
    for(const row of result.actions||[]){
      const box=el("details"),summary=el("summary",row.title+" · "+row.status);
      box.append(summary);for(const s of row.steps)box.append(details(s));
      if(["awaiting_confirmation","failed","running"].includes(row.status)){
        const ok=el("input");ok.type="checkbox";const label=el("label");
        label.append(ok,document.createTextNode(" I reviewed all destinations, content, files and remaining steps."));
        const go=btn(row.status==="failed"?"Confirm retry of unfinished steps":"Confirm reviewed steps",async()=>{
          if(!ok.checked)throw Error("Review the details first.");
          const r=await api("/api/actions/"+row.id+"/confirm","POST",{confirmed:true});await render();status("Action status: "+r.status);
        });
        go.disabled=true;ok.addEventListener("change",()=>{go.disabled=!ok.checked;});box.append(label,go);
        box.append(btn("Cancel remaining steps",async()=>{const r=await api("/api/actions/"+row.id+"/cancel","POST");await render();status(r.message||r.status);}));
        if(row.status!=="running")box.append(btn("Refresh connected account for this draft",async()=>{
          await api("/api/actions/"+row.id+"/refresh","POST");await render();status("Review the refreshed draft before confirming.");
        }));
      }
      if(row.status==="needs_reconciliation")box.append(el("p","The provider receipt was uncertain. Check your Sent folder. This submission cannot be replayed."));
      mount.append(box);
    }
    if(!(result.actions||[]).length)mount.append(el("p","No drafts yet. Try: Draft an email to an explicit address, or plan a study note and a reminder."));
  }
  async function init(){
    mount=document.getElementById("actions-mount");if(!mount||!window.VoicePlatform)return;
    await window.VoicePlatform.ready();try{await render();}catch{mount.replaceChildren(el("p","Actions are unavailable."),btn("Retry loading actions",render));}
  }
  if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",init,{once:true});else init();
})();
