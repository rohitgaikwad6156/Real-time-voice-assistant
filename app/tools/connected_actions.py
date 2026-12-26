"""Only READ and PREVIEW tools: confirmation is authenticated UI-only."""
import json
from google.genai import types
from app.services import action_workflows as f, google_actions as g


def _safe(op,*args):
    try:return {"status":"success",**op(*args)}
    except g.ActionError as exc:return {"status":"error","error":str(exc)}


def calendar_availability(start:str,end:str,calendar:str="primary",minutes:int=60,*,user_id:str):
    try:return _safe(g.availability,user_id,f.calendar_id({"calendar":calendar}),f.when(start),f.when(end),minutes)
    except g.ActionError as exc:return {"status":"error","error":str(exc)}


def preview_email(to:list[str],subject:str,body:str,attachment_ids:list[str]|None=None,*,user_id:str):
    return _safe(f.plan,user_id,"Email draft: "+subject[:135],[{"kind":"email","payload":{"to":to,"subject":subject,"body":body,"attachment_ids":attachment_ids or []}}])


def preview_calendar_event(title,start,end,timezone,calendar="primary",attendees=None,*,user_id):
    return _safe(f.plan,user_id,"Calendar preview: "+title[:125],[{"kind":"calendar_event","payload":{"title":title,"start":start,"end":end,"timezone":timezone,"calendar":calendar,"attendees":attendees or []}}])


def preview_workflow(title,steps_json,*,user_id):
    try:steps=json.loads(steps_json)
    except (ValueError,TypeError):return {"status":"error","error":"Use a valid JSON list of steps."}
    return _safe(f.plan,user_id,title,steps)


def action_status(action_id,*,user_id):
    try:return f.public(f.owned(user_id,action_id))
    except g.ActionError as exc:return {"status":"error","error":str(exc)}


def register_action_tools(registry):
    from app.tools.registry import ToolDefinition
    string={"type":"STRING"}; strings={"type":"ARRAY","items":string}
    definitions=[
        ("calendar_availability","Read actual Google free/busy in an explicit timezone-aware window; do not assume missing data is free.",calendar_availability,
         {"start":string,"end":string,"minutes":{"type":"INTEGER"},"calendar":string},["start","end"],True),
        ("preview_email","Prepare an immutable email draft for the user's review. Not a send operation. Use explicit addresses and approved uploaded attachment IDs only.",preview_email,
         {"to":strings,"subject":string,"body":string,"attachment_ids":strings},["to","subject","body"],False),
        ("preview_calendar_event","Prepare a reviewable event. Named IANA timezone and offsets must agree; explicit guest emails. Does not schedule or invite.",preview_calendar_event,
         {"title":string,"start":string,"end":string,"timezone":string,"calendar":string,"attendees":strings},["title","start","end","timezone"],False),
        ("preview_workflow","Prepare a reviewable sequential plan. steps_json is a JSON list of {kind,payload}. note {title,content,tags?}; reminder {title,remind_at:ISO-with-offset,timezone?}; email {to:[emails],subject,body}; calendar_event {calendar,title,start,end,timezone,attendees:[]}. Use material the user has supplied or actually retrieved. Nothing executes until the user approves in Actions.",preview_workflow,
         {"title":string,"steps_json":string},["title","steps_json"],False),
        ("action_status","Read actual status and step receipts for one of this user's action plans.",action_status,{"action_id":string},["action_id"],True)]
    for name,desc,fn,props,required,ro in definitions:
        obj=ToolDefinition(name,desc,types.Schema(type="OBJECT",properties=props,required=required),fn)
        obj.read_only=ro;obj.requires_user=True;obj.timeout_seconds=30 if name=="calendar_availability" else 12
        registry.register(obj)
