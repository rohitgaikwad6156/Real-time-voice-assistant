"""Authenticated personal assistant domain. Only callers supply the authenticated owner."""
from datetime import datetime,timedelta
import re
from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from app.database.mongodb import get_database
from . import models as m
from .time_rules import UTC,utc,zone,resolve

DEFAULTS={"mode":"general","private_session":False,"timezone":"UTC","briefing_enabled":False,
          "briefing_time":"08:00","quiet_start":"22:00","quiet_end":"07:00","briefing_sources":["tasks"]}
MODES={"general":"Give a direct, practical answer.",
       "study":"Teach with a short explanation, a worked example and one check for understanding.",
       "coding":"Explain the code and propose a minimal change and test. Do not claim unrun tests passed.",
       "interview":"Ask one practice question at a time; wait for the answer before giving specific feedback.",
       "planner":"Separate suggestions from commitments; confirm absolute dates before scheduling anything."}
MODE_TOOLS={"general":(),"study":("lookup_personal_data","change_note"),"coding":("lookup_personal_data","change_note"),
            "interview":("lookup_personal_data",),"planner":("lookup_personal_data","change_project","create_reminder")}
class Missing(LookupError): pass
class Conflict(ValueError): pass
def now(): return datetime.now(UTC)
def oid(rid):
    if not ObjectId.is_valid(rid): raise Missing("Not found.")
    return ObjectId(rid)
def clean(obj):
    if isinstance(obj,datetime): return utc(obj).isoformat()
    if isinstance(obj,ObjectId):return str(obj)
    if isinstance(obj,list):return [clean(x) for x in obj]
    if isinstance(obj,dict):return {("id" if k=="_id" else k):clean(v) for k,v in obj.items() if k not in ("user_id","dedupe_key","inbox")}
    return obj
def owner(uid):
    if not isinstance(uid,str) or not uid.strip(): raise PermissionError("Sign in first.")
    return uid
def must(doc):
    if doc is None: raise Missing("Not found.")
    return doc
def record(col,uid,rid):
    return must(col.find_one({"_id":oid(rid),"user_id":owner(uid)}))
def validated(cls,fields,partial=False):
    return cls.model_validate(fields).model_dump(exclude_unset=partial,exclude_none=True)

def source(uid,p):
    cid=p.get("source_conversation_id");ids=p.get("source_message_ids") or []
    if ids and not cid: raise ValueError("Source messages require an owned conversation.")
    if not cid:return {}
    db=get_database()
    record(db.conversations,uid,cid)
    if ids and db.messages.count_documents({"user_id":uid,"conversation_id":cid,"_id":{"$in":[oid(i) for i in set(ids)]}})!=len(set(ids)):
        raise Missing("Source message not found.")
    return {"source_conversation_id":cid,"source_message_ids":list(dict.fromkeys(ids))}
def settings(uid):
    p=get_database().personal_settings.find_one({"user_id":owner(uid)}) or {}
    return DEFAULTS|{k:p[k] for k in m.Settings.model_fields if k in p}
def set_settings(uid,p):
    fields=validated(m.Settings,p,True); db=get_database()
    if fields:
        from .worker import next_brief
        for attempt in range(4):
            old=db.personal_settings.find_one({"user_id":owner(uid)}) or {}
            merged=DEFAULTS|old|fields;stamp=now()
            if merged["briefing_enabled"] and not merged["briefing_sources"]: raise ValueError("Enable at least one briefing source.")
            updates=fields|{"updated_at":stamp}
            if any(k in fields for k in ("briefing_enabled","briefing_time","timezone","quiet_start","quiet_end")):
                updates["next_brief_at"]=next_brief(stamp,merged) if merged["briefing_enabled"] else None
            try:
                result=db.personal_settings.update_one({"user_id":uid,"version":old.get("version",{"$exists":False})},{"$set":updates,"$inc":{"version":1}},upsert=not old)
            except DuplicateKeyError:continue
            if result.matched_count or result.upserted_id:break
        else: raise Conflict("Settings changed; refresh and try again.")
    return settings(uid)
def memories(uid):
    rows=get_database().memories.find({"user_id":owner(uid)}).sort("updated_at",-1).limit(100)
    return [clean(r) for r in rows]
def remember(uid,p):
    p=validated(m.Memory,p)
    if settings(uid)["private_session"]: raise Conflict("Personal memory is disabled for this private session.")
    s=source(uid,p); stamp=now(); key=p["key"].casefold()
    d=get_database().memories.find_one_and_update({"user_id":owner(uid),"key":key},{"$set":{
        "value":p["value"],"source_conversation_id":s.get("source_conversation_id"),
        "source_message_ids":s.get("source_message_ids",[]),"source":"explicit_confirmation",
        "updated_at":stamp,"confirmed_at":stamp}},upsert=True,return_document=ReturnDocument.AFTER)
    return clean(d)
def forget(uid,key):
    if not get_database().memories.delete_one({"user_id":owner(uid),"key":key.strip().casefold()}).deleted_count:raise Missing("Not found.")

def inserted(col,uid,data,key=None):
    data=dict(data,user_id=owner(uid))
    if key:
        if not isinstance(key,str) or not 1<=len(key)<=180:raise ValueError("Invalid idempotency key.")
        q={"user_id":uid,"dedupe_key":key}
        try:
            row=col.find_one_and_update(q,{"$setOnInsert":data|{"dedupe_key":key}},upsert=True,return_document=ReturnDocument.AFTER)
        except DuplicateKeyError: row=must(col.find_one(q))
        return clean(row)
    row=dict(data); row["_id"]=col.insert_one(row).inserted_id;return clean(row)
def put_note(uid,payload,*,dedupe_key=None):
    p=validated(m.Note,payload);stamp=now()
    return inserted(get_database().notes,uid,p|source(uid,p)|{"updated_at":stamp,"created_at":stamp},dedupe_key)
def notes(uid,q="",limit=100):
    cond={"user_id":owner(uid)}
    if q:
        needle=re.escape(q.strip()[:180])
        cond["$or"]=[{k:{"$regex":needle,"$options":"i"}} for k in ("title","content","tags")]
    return [clean(d) for d in get_database().notes.find(cond).sort("updated_at",-1).limit(min(100,max(1,limit)))]
def get_note(uid,rid):return clean(record(get_database().notes,uid,rid))
def update_note(uid,rid,p):
    fields=validated(m.NoteEdit,p,True)
    if not fields: raise ValueError("Supply a title, content or tags.")
    return clean(must(get_database().notes.find_one_and_update({"user_id":owner(uid),"_id":oid(rid)},{"$set":fields|{"updated_at":now()}},return_document=ReturnDocument.AFTER)))
def delete_note(uid,rid):
    if not get_database().notes.delete_one({"_id":oid(rid),"user_id":owner(uid)}).deleted_count:raise Missing("Not found.")
def export_note(uid,rid):
    r=get_note(uid,rid); tags=", ".join(r.get("tags",[])); cid=r.get("source_conversation_id")
    return "# "+r["title"]+"\n\n"+r["content"]+("\n\nTags: "+tags if tags else "")+("\n\nSource conversation: "+cid if cid else "")+"\n"

def add_reminder(uid,payload,*,dedupe_key=None):
    if dedupe_key:
        if not isinstance(dedupe_key,str) or not 1<=len(dedupe_key)<=180:raise ValueError("Invalid idempotency key.")
        existing=get_database().reminders.find_one({"user_id":owner(uid),"dedupe_key":dedupe_key})
        if existing:return clean(existing)
    p=validated(m.Reminder,payload);stamp=now(); tz=p.get("timezone") or settings(uid)["timezone"]
    due=resolve(p["remind_at"],tz,stamp);local=due.astimezone(zone(tz)).isoformat()
    return inserted(get_database().reminders,uid,p|source(uid,p)|{"timezone":tz,"remind_at":local,"due_at":due,
        "anchor_at":due,"version":1,"status":"pending","task_state":"open","updated_at":stamp,"created_at":stamp},dedupe_key)
def reminders(uid):
    return [clean(d) for d in get_database().reminders.find({"user_id":owner(uid)}).sort("created_at",-1).limit(150)]
def update_reminder(uid,rid,p):
    p=validated(m.ReminderEdit,p,True);db=get_database();r=record(db.reminders,uid,rid);a=p["action"];stamp=now()
    version=r.get("version"); fields={"updated_at":stamp}
    if a in ("cancel","complete"):
        fields.update(task_state="cancelled" if a=="cancel" else "completed",status="cancelled" if a=="cancel" else "completed",due_at=None)
    else:
        if r.get("task_state") in ("cancelled","completed"):raise Conflict("This task is closed.")
        if a=="snooze":
            if p.get("minutes") is None:raise ValueError("Supply snooze minutes.")
            due=stamp+timedelta(minutes=p["minutes"]);tz=r.get("timezone") or settings(uid)["timezone"]
            fields.update(due_at=due,status="pending",remind_at=due.astimezone(zone(tz)).isoformat())
        else:
            if not set(p).intersection({"title","recurrence","remind_at","timezone"}):raise ValueError("Nothing to edit.")
            if "timezone" in p and "remind_at" not in p:raise ValueError("Confirm a new local date/time when changing timezone.")
            if "title" in p:fields["title"]=p["title"]
            if "recurrence" in p:fields["recurrence"]=p["recurrence"]
            if "remind_at" in p:
                tz=p.get("timezone") or r.get("timezone") or settings(uid)["timezone"];due=resolve(p["remind_at"],tz,stamp)
                fields.update(due_at=due,anchor_at=due,timezone=tz,remind_at=due.astimezone(zone(tz)).isoformat(),status="pending")
            if fields.get("recurrence","none")!="none" and r.get("status")=="delivered" and not fields.get("due_at"):
                raise ValueError("Supply a new start time for recurrence.")
    d=db.reminders.find_one_and_update({"_id":r["_id"],"user_id":uid,"version":version},{"$set":fields,"$inc":{"version":1}},return_document=ReturnDocument.AFTER)
    if not d:raise Conflict("Reminder changed; refresh and retry.")
    return clean(d)

STOP={"what","where","when","which","about","have","with","that","from","find","chat","discussed","please","your","conversation","need","some"}
SYN={"assignment":"project","coursework":"project","capstone":"project","meeting":"meet","revision":"study","exam":"study","coding":"code","programming":"code","algorithms":"algorithm","java":"java"}
def tokens(text):
    words=re.findall(r"[^\W_]+",text.casefold())
    return {SYN.get(t,t) for t in words if len(t)>1 and t not in STOP}
def summary(uid,cid):
    db=get_database();conv=record(db.conversations,uid,cid)
    rows=list(db.messages.find({"user_id":uid,"conversation_id":cid},{"text":1,"role":1}).sort("_id",-1).limit(24))[::-1]
    points=[]; proposed=[]
    for r in rows:
        s=" ".join(str(r.get("text","")).split())
        if not s:continue
        snippet=re.split(r"(?<=[.!?])\s+",s,1)[0][:320]
        ref={"message_id":str(r["_id"]),"role":r.get("role","user"),"excerpt":snippet}
        points.append(ref)
        if r.get("role")=="user" and re.search(r"\b(need to|have to|i will|i'll|todo|to-do|remind me|maybe|could|might|should)\b",s,re.I):
            proposed.append({"title":snippet,"source_message_id":ref["message_id"],"state":"proposal","scheduled":False})
    return {"conversation_id":cid,"title":conv.get("title","Chat"),"kind":"extractive_summary",
            "summary":" • ".join(x["excerpt"] for x in points[-5:])[:1500],"sources":points,"proposed_tasks":proposed[:10]}
def search_chats(uid,query,limit=20):
    query=query.strip()[:180]
    if not query:return []
    terms=tokens(query)
    if not terms:return []
    db=get_database();res=[]
    # Query both owned messages and titles. Candidate pool is bounded to avoid a full transcript dump.
    related=(terms|{key for key,value in SYN.items() if value in terms})
    pattern="|".join(re.escape(x) for x in sorted(related)[:18])
    hits=list(db.messages.find({"user_id":owner(uid),"text":{"$regex":pattern,"$options":"i"}},{"text":1,"conversation_id":1}).sort("_id",-1).limit(250))
    bycid={}
    for h in hits:
        cid=h.get("conversation_id");score=len(terms&tokens(h.get("text","")))
        if score and score>bycid.get(cid,(0,None))[0]:bycid[cid]=(score,h)
    ids=[oid(x) for x in bycid if ObjectId.is_valid(x)]
    cs=db.conversations.find({"user_id":uid,"$or":[{"_id":{"$in":ids}},{"title":{"$regex":pattern,"$options":"i"}},{"summary":{"$regex":pattern,"$options":"i"}}]}).sort("updated_at",-1).limit(100)
    for c in cs:
        cid=str(c["_id"]);score,hit=bycid.get(cid,(0,None)); score+=2*len(terms&tokens(c.get("title","")))+len(terms&tokens(c.get("summary","")))
        if score:res.append((score,{"conversation_id":cid,"title":c["title"],"summary":c.get("summary",""),"source_message_id":str(hit["_id"]) if hit else None}))
    return [r for _,r in sorted(res,key=lambda x:-x[0])[:limit]]
def voice_context(user_id,conversation_id,*,private=False,query=""):
    uid=owner(user_id);prefs=settings(uid);mode=prefs["mode"]; r=get_database().conversations.find_one({"_id":oid(conversation_id),"user_id":uid},{"context_summary":1}) if conversation_id else None
    ms=[];terms=tokens(query)
    if not (private or prefs["private_session"]):
        for item in memories(uid):
            overlap=tokens(item["key"]+" "+item["value"])&terms
            if overlap or re.search(r"language|style|brevity|voice|response|explain",item["key"],re.I):
                ms.append((len(overlap),{"key":item["key"],"value":item["value"]}))
    return {"mode":mode,"mode_version":1,"mode_instruction":MODES.get(mode,MODES["general"]) + ((" Prefer relevant tools: "+", ".join(MODE_TOOLS[mode])+".") if MODE_TOOLS.get(mode) else ""),
            "mode_preferred_tools":list(MODE_TOOLS.get(mode,())),"settings":prefs,
            "summary":(r or {}).get("context_summary","")[:1500],"memories":[v for _,v in sorted(ms,key=lambda x:-x[0])[:5]]}

def projects(uid):
    return [clean(r) for r in get_database().projects.find({"user_id":owner(uid)}).sort("updated_at",-1).limit(100)]
def put_project(uid,p):
    p=validated(m.Project,p);stamp=now()
    tasks=[{"id":str(ObjectId()),"title":x,"status":"open"} for x in p.pop("milestones")]
    return inserted(get_database().projects,uid,p|{"tasks":tasks,"progress":[],"activity":[],"created_at":stamp,"updated_at":stamp,"version":1})
def update_project(uid,rid,p):
    p=validated(m.ProjectEdit,p,True);db=get_database();r=record(db.projects,uid,rid);tasks=r["tasks"];progress=r.get("progress",[]);a=p["action"]
    if a=="add":
        if not p.get("task") or len(tasks)>=100:raise ValueError("Supply a task (100 maximum).")
        tasks.append({"id":str(ObjectId()),"title":p["task"],"status":"open"})
    elif a=="progress":
        if not p.get("update"):raise ValueError("Supply a progress update.")
        progress=(progress+[{"text":p["update"],"at":now()}])[-100:]
    else:
        target=next((x for x in tasks if x["id"]==p.get("task_id")),None)
        if target is None:raise Missing("Task not found.")
        target["status"]="done" if a=="finish" else "open"
    text=p.get("update") or p.get("task") or next((t["title"] for t in tasks if t["id"]==p.get("task_id")), "")
    stamp=now();changed=db.projects.find_one_and_update({"_id":r["_id"],"user_id":uid,"version":r["version"]},{"$inc":{"version":1},
        "$set":{"updated_at":stamp,"tasks":tasks,"progress":progress},"$push":{"activity":{"$each":[{"at":stamp,"kind":a,"text":text}],"$slice":-730}}},return_document=ReturnDocument.AFTER)
    if not changed:raise Conflict("Project changed; refresh and retry.")
    return clean(changed)

def notifications(uid):
    db=get_database();uid=owner(uid);rows=[]
    for col in (db.reminders,db.personal_settings):
        pipeline=[{"$match":{"user_id":uid,"inbox.0":{"$exists":True}}},{"$unwind":"$inbox"},
                  {"$sort":{"inbox.created_at":-1}},{"$limit":80},{"$replaceRoot":{"newRoot":"$inbox"}}]
        rows.extend(col.aggregate(pipeline))
    return [clean(r) for r in sorted(rows,key=lambda x:utc(x["created_at"]),reverse=True)[:80]]

def read_notification(uid,nid):
    oid(nid);db=get_database();stamp=now();uid=owner(uid)
    for col in (db.reminders,db.personal_settings):
        d=col.find_one({"user_id":uid,"inbox.id":nid},{"inbox":{"$elemMatch":{"id":nid}}})
        if not d:continue
        card=d["inbox"][0]
        if card.get("read_at"):return clean(card)
        late=max(0,int((stamp-utc(card.get("scheduled_at") or card["created_at"])).total_seconds()))
        col.update_one({"_id":d["_id"],"user_id":uid,"inbox":{"$elemMatch":{"id":nid,"read_at":None}}},
            {"$set":{"inbox.$.read_at":stamp,"inbox.$.receipt_late_seconds":late}})
        return clean(card|{"read_at":stamp,"receipt_late_seconds":late})
    raise Missing("Notification not found.")

def propose(uid,kind,data):
    db=get_database();stamp=now()
    if kind=="memory":
        if settings(uid)["private_session"]:raise Conflict("Memory is off in this private session.")
        fields=validated(m.Memory,data|{"confirmed":True});source(uid,fields);fields.pop("confirmed")
        label="Remember "+fields["key"]+": "+fields["value"]
    elif kind=="reminder":
        fields=validated(m.Reminder,data);source(uid,fields)
        tz=fields.get("timezone") or settings(uid)["timezone"];due=resolve(fields["remind_at"],tz,stamp)
        fields.update(timezone=tz,remind_at=due.astimezone(zone(tz)).isoformat())
        label=fields["title"]+" at "+fields["remind_at"]+" ("+tz+", "+fields["recurrence"]+")"
    else:raise ValueError("Unsupported proposal.")
    r=inserted(db.personal_proposals,uid,{"kind":kind,"label":label,"fields":fields,"status":"pending","created_at":stamp,"expires_at":stamp+timedelta(minutes=10)})
    return {"status":"needs_confirmation","proposal_id":r["id"],"kind":kind,"label":label,"scheduled":False,"message":"Review in Personal workspace: "+label+". Nothing has been saved as memory or scheduled yet."}

def pending(uid):
    return [clean(r) for r in get_database().personal_proposals.find({"user_id":owner(uid),"status":"pending","expires_at":{"$gt":now()}}).sort("created_at",-1).limit(20)]
def decide(uid,rid,approve):
    db=get_database();stamp=now();q={"user_id":owner(uid),"_id":oid(rid),"expires_at":{"$gt":stamp},
        "$or":[{"status":"pending"},{"status":"processing","lease_until":{"$lte":stamp}}]}
    row=db.personal_proposals.find_one_and_update(q,{"$set":{"status":"processing" if approve else "dismissed","lease_until":stamp+timedelta(seconds=60)}})
    if not row:raise Missing("Proposal unavailable or already handled.")
    if not approve:return {"status":"dismissed"}
    try:
        if row["kind"]=="memory": result=remember(uid,row["fields"]|{"confirmed":True})
        else: result=add_reminder(uid,row["fields"],dedupe_key="proposal:"+rid)
    except Exception:
        db.personal_proposals.update_one({"_id":row["_id"],"user_id":uid,"status":"processing"},{"$set":{"status":"pending"}})
        raise
    db.personal_proposals.update_one({"_id":row["_id"],"user_id":uid},{"$set":{"status":"confirmed"}})
    return {"status":"confirmed",row["kind"]:result}

def weekly_project(uid,rid):
    r=record(get_database().projects,uid,rid);tz=zone(settings(uid)["timezone"]);today=now().astimezone(tz).date()
    log=r.get("activity",[]);days={utc(x["at"]).astimezone(tz).date() for x in log if x["kind"] in ("progress","finish")}
    end=today if today in days else today-timedelta(days=1);streak=0
    while end in days:streak+=1;end-=timedelta(days=1)
    recent=[clean(x) for x in log if 0<=(today-utc(x["at"]).astimezone(tz).date()).days<7]
    return {"project_id":rid,"title":r["title"],"last_seven_days":recent[-40:],"progress_streak_days":streak,
            "next_open_task":next((x for x in r.get("tasks",[]) if x["status"]=="open"),None),"scheduled":False}

def source_message(uid,cid,mid):
    db=get_database();uid=owner(uid);record(db.conversations,uid,cid)
    r=must(db.messages.find_one({"user_id":uid,"conversation_id":cid,"_id":oid(mid)},{"role":1,"text":1,"created_at":1}))
    return clean(r)

def inbox_count(uid):
    db=get_database();uid=owner(uid);count=0
    for col in (db.reminders,db.personal_settings):
        row=list(col.aggregate([{"$match":{"user_id":uid,"inbox.0":{"$exists":True}}},{"$unwind":"$inbox"},
                                 {"$match":{"inbox.read_at":None}},{"$count":"n"}]))
        count+=row[0]["n"] if row else 0
    return count+db.personal_proposals.count_documents({"user_id":uid,"status":"pending","expires_at":{"$gt":now()}})
