"""Gemini functions with owner and source injected only by the authenticated executor."""
from . import service as s

def lookup_personal_data(kind,query="",resource_id="",user_id=None,conversation_id=None):
    uid=s.owner(user_id);kind=str(kind)
    if kind=="notes":data=s.notes(uid,query,8) if not resource_id else [s.get_note(uid,resource_id)]
    elif kind=="reminders":data=s.reminders(uid)[:20]
    elif kind=="weekly":data=s.weekly_project(uid,resource_id)
    elif kind=="projects":data=s.projects(uid)[:12]
    elif kind=="memory":data=[] if s.settings(uid)["private_session"] else s.memories(uid)[:20]
    elif kind=="chats":data=s.search_chats(uid,query)
    elif kind=="summary":data=s.summary(uid,resource_id or conversation_id)
    elif kind=="mode":data={"mode":s.settings(uid)["mode"]}
    else:raise ValueError("Unsupported lookup.")
    # Keep tool result sizes bounded while letting users open the original in the UI.
    if kind=="notes":
        data=[{k:(str(v)[:1800] if k=="content" else v) for k,v in r.items() if k in ("id","title","content","tags","source_conversation_id")} for r in data]
    elif kind=="projects":
        data=[{"id":r["id"],"title":r["title"],"goal":r["goal"][:250],"tasks":r["tasks"][:12],"latest_progress":r.get("progress",[])[-2:]} for r in data]
    return {"status":"success","kind":kind,"data":data}

def propose_memory(key,value,user_id=None,conversation_id=None):
    fields={"key":key,"value":value}
    if conversation_id:fields["source_conversation_id"]=conversation_id
    return s.propose(s.owner(user_id),"memory",fields)

def change_note(action,user_id=None,conversation_id=None,note_id="",title="",content="",tags=None):
    uid=s.owner(user_id);p={k:v for k,v in {"title":title,"content":content,"tags":tags}.items() if v not in ("",None)}
    if action=="create":
        if conversation_id:p["source_conversation_id"]=conversation_id
        d=s.put_note(uid,p)
    elif action=="edit":d=s.update_note(uid,note_id,p)
    elif action=="delete":s.delete_note(uid,note_id);d={"deleted":note_id}
    else:raise ValueError("Unknown note action.")
    return {"status":"success","note":d}

def manage_reminder(reminder_id,action,user_id=None,title="",remind_at="",minutes=None,recurrence=None):
    p={k:v for k,v in locals().items() if k in ("action","title","remind_at","minutes","recurrence") and v not in (None,"")}
    return {"status":"success","reminder":s.update_reminder(s.owner(user_id),reminder_id,p)}

def change_project(action,user_id=None,project_id="",title="",goal="",task="",task_id="",update=""):
    uid=s.owner(user_id)
    if action=="create":r=s.put_project(uid,{"title":title,"goal":goal})
    else:r=s.update_project(uid,project_id,{k:v for k,v in {"action":action,"task":task,"task_id":task_id,"update":update}.items() if v})
    return {"status":"success","project":r}

def forget_memory(key,user_id=None):
    s.forget(s.owner(user_id),key);return {"status":"success","forgotten":key}

def set_assistant_mode(mode,user_id=None):
    prefs=s.set_settings(s.owner(user_id),{"mode":mode})
    return {"status":"success","mode":prefs["mode"],"mode_version":1,"style":s.MODES[prefs["mode"]]}

def register_personal_tools(registry):
    from app.tools.registry import ToolDefinition
    from google.genai import types
    st=types.Type.STRING
    def label(description,enum=None):
        return types.Schema(type=st,description=description,**({"enum":enum} if enum else {}))
    def add(fn,desc,props,required,read=False):
        opts={}
        # Supports both original and upgraded registry during staged rollout.
        fields=getattr(ToolDefinition,"__dataclass_fields__",{})
        if "read_only" in fields:opts["read_only"]=read
        if "requires_user" in fields:opts["requires_user"]=True
        registry.register(ToolDefinition(name=fn.__name__,description=desc,
            parameters=types.Schema(type=types.Type.OBJECT,properties=props,required=required),func=fn,**opts))
    add(lookup_personal_data,"Read the signed-in user's personal workspace. Summaries cite source messages; proposed tasks are not scheduled.",
        {"kind":label("Resource",["notes","reminders","projects","weekly","memory","chats","summary","mode"]),"query":label("Search text"),"resource_id":label("Exact resource or conversation id")},["kind"],True)
    add(propose_memory,"Propose a personal preference only when explicitly requested. User must confirm in Personal workspace before it is saved.",
        {"key":label("Preference name"),"value":label("Explicitly requested value")},["key","value"])
    add(forget_memory,"Forget the exact explicitly identified saved preference.",{"key":label("Exact saved key")},["key"])
    add(change_note,"Create, edit or delete an owned note on explicit request. Look up exact note id before editing/deleting; ask if ambiguous.",
        {"action":label("Action",["create","edit","delete"]),"note_id":label("ID for edit or delete"),"title":label("Title"),"content":label("Complete note content; preserve untouched paragraphs"),"tags":types.Schema(type=types.Type.ARRAY,items=types.Schema(type=st))},["action"])
    add(manage_reminder,"Edit or close an existing owned reminder on explicit request. Identify the exact reminder id; never guess which one.",
        {"reminder_id":label("Exact reminder id"),"action":label("Action",["edit","complete","cancel","snooze"]),"minutes":types.Schema(type=types.Type.INTEGER),"title":label("New title"),"remind_at":label("Concrete target date and time"),"recurrence":label("Repeat",["none","daily","weekly"])},["reminder_id","action"])
    add(change_project,"Track projects and milestones. Suggestions are not tasks until explicitly accepted.",
        {k:label("Explicit "+k) for k in ("project_id","title","goal","task","task_id","update")}|{"action":label("Action",["create","add","finish","reopen","progress"])},["action"])
    add(set_assistant_mode,"Switch style without clearing conversation or changing access permissions.",{"mode":label("Mode",list(s.MODES))},["mode"])
