"""Immutable human-reviewed plans with per-user, per-step receipts and retry fences."""
import hashlib
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pymongo import ReturnDocument
from app.database.mongodb import get_database
from app.services import google_actions as google
from app.services.google_actions import ActionError, UncertainResult, now

MAILBOX=re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_\x60{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}$")
TYPES={"note","reminder","email","calendar_event"}
MIME={"application/pdf","text/plain","image/jpeg","image/png"}
LEASE=timedelta(seconds=90)


def text(p,key,limit,optional=False):
    val=p.get(key,"")
    if not isinstance(val,str) or len(val)>limit or (not optional and not val.strip()) or "\x00" in val:
        raise ActionError(f"Invalid {key} (maximum {limit} characters).")
    return val.strip()


def fields(p,keys):
    if not isinstance(p,dict) or set(p)-set(keys): raise ActionError("Unexpected or missing action fields.")


def emails(values,required=False):
    if not isinstance(values,list) or len(values)>10 or (required and not values): raise ActionError("Provide one to ten explicit email addresses.")
    for v in values:
        if not isinstance(v,str) or len(v)>254 or not MAILBOX.fullmatch(v): raise ActionError("Use explicit email addresses, not names.")
    return list(dict.fromkeys(values))


def calendar_id(p):
    v=text(p,"calendar",254)
    if v!="primary" and not MAILBOX.fullmatch(v): raise ActionError("Choose 'primary' or an explicit calendar email address.")
    return v


def when(v):
    try:
        t=datetime.fromisoformat(str(v).replace("Z","+00:00"))
        if t.tzinfo is None: raise ValueError
        return t
    except (TypeError,ValueError):
        raise ActionError("Use an ISO date and time with a numeric timezone offset.") from None


def attach(user,name,mime,data):
    name=os.path.basename(name.replace("\\","/"))
    if not name or len(name)>160 or any(ord(x)<32 for x in name): raise ActionError("Invalid attachment filename.")
    if mime not in MIME or not 0<len(data)<=1024*1024: raise ActionError("Use a PDF, plain text, JPEG or PNG file up to 1 MiB.")
    if mime=="application/pdf" and not data.startswith(b"%PDF-") or mime=="image/png" and not data.startswith(b"\x89PNG\r\n\x1a\n") or mime=="image/jpeg" and not data.startswith(b"\xff\xd8"):
        raise ActionError("Attachment type does not match its contents.")
    if mime=="text/plain":
        try: data.decode("utf-8")
        except UnicodeError: raise ActionError("Text attachments must be UTF-8.") from None
    col=get_database().action_attachments
    col.create_index("expires",expireAfterSeconds=0)
    if col.count_documents({"user":user,"expires":{"$gt":now()}},limit=10)>=10: raise ActionError("Attachment limit reached; wait for old uploads to expire.")
    aid=secrets.token_hex(16); sha=hashlib.sha256(data).hexdigest()
    col.insert_one({"_id":aid,"user":user,"name":name,"mime":mime,"data":data,"size":len(data),"sha":sha,"expires":now()+timedelta(hours=1)})
    return {"id":aid,"name":name,"size":len(data),"sha":sha}


def normalize(user,kind,p):
    if kind not in TYPES: raise ActionError("Unsupported workflow step.")
    if kind=="email":
        fields(p,["to","subject","body","attachment_ids"])
        sub=text(p,"subject",250)
        if "\r" in sub or "\n" in sub: raise ActionError("Subject must be a single line.")
        ids=p.get("attachment_ids",[])
        if not isinstance(ids,list) or len(ids)>4 or any(not isinstance(x,str) or len(x)>64 for x in ids): raise ActionError("Choose up to four attachments.")
        at=[]
        for aid in dict.fromkeys(ids):
            a=get_database().action_attachments.find_one({"_id":aid,"user":user,"expires":{"$gt":now()}},{"data":0})
            if not a: raise ActionError("Attachment not found in this account.")
            at.append({"id":aid,**{k:a[k] for k in ("name","size","sha")}})
        return {"to":emails(p.get("to"),True),"subject":sub,"body":text(p,"body",12000),"attachments":at}
    if kind=="calendar_event":
        fields(p,["calendar","title","start","end","timezone","attendees"])
        start,end=when(p.get("start")),when(p.get("end"))
        if not timedelta(0)<end-start<=timedelta(days=14): raise ActionError("Event must end after it starts, within 14 days.")
        tz=text(p,"timezone",100)
        try: zone=ZoneInfo(tz)
        except (ValueError,ZoneInfoNotFoundError): raise ActionError("Use an IANA timezone such as Asia/Kolkata.") from None
        for t in (start,end):
            if t.astimezone(zone).utcoffset()!=t.utcoffset():raise ActionError("Time offset does not match the named timezone.")
        return {"calendar":calendar_id(p),"title":text(p,"title",200),"start":start.isoformat(),"end":end.isoformat(),"timezone":tz,"attendees":emails(p.get("attendees",[]))}
    if kind=="note":
        fields(p,["title","content","tags","source_conversation_id"])
        tags=p.get("tags",[])
        if not isinstance(tags,list) or len(tags)>10 or any(not isinstance(t,str) or len(t)>40 for t in tags):raise ActionError("Invalid note tags.")
        q={"title":text(p,"title",180),"content":text(p,"content",12000),"tags":tags}
    else:
        fields(p,["title","remind_at","timezone","source_conversation_id"])
        t=when(p.get("remind_at"))
        if t<=now(): raise ActionError("Choose a future reminder time.")
        q={"title":text(p,"title",180),"remind_at":t.isoformat(),"timezone":p.get("timezone","UTC")}
        try: ZoneInfo(q["timezone"])
        except (TypeError,ValueError,ZoneInfoNotFoundError): raise ActionError("Invalid reminder timezone.") from None
    if p.get("source_conversation_id"):
        from app.database.mongodb import get_conversation
        cid=text(p,"source_conversation_id",64)
        if not get_conversation(user,cid): raise ActionError("Source conversation not found.")
        q["source_conversation_id"]=cid
    return q


def public(row):
    return {"id":row["_id"],"title":row["title"],"status":row["status"],"created":row["created"].isoformat(),
        "steps":[{k:s[k] for k in ("kind","payload","status","receipt","error") if k in s} for s in row["steps"]]}


def plan(user,title,steps):
    if not isinstance(steps,list) or not 1<=len(steps)<=8:raise ActionError("A plan must contain one to eight steps.")
    title=text({"title":title},"title",180)
    running=[]
    for s in steps:
        fields(s,["kind","payload"]); kind=s.get("kind"); p=normalize(user,kind,s.get("payload"))
        cap={"calendar_event":"calendar_write","email":"email_send"}.get(kind)
        # Writing a draft does not require a grant. Review again after connecting.
        grant=get_database().action_grants.find_one({"user":user,"cap":cap},{"version":1}) if cap else None
        if kind=="calendar_event":
            p["availability"]="Not checked: calendar-read permission was not connected."
            if get_database().action_grants.find_one({"user":user,"cap":"calendar_read"},{"_id":1}):
                try:
                    info=google.availability(user,p["calendar"],when(p["start"]),when(p["end"]),5)
                    p["availability"]=("Conflicts with busy time" if info["busy"] else "Free at time of check")+" ("+info["as_of"]+")."
                except ActionError:p["availability"]="Availability unavailable; this slot is not verified free."
        running.append({"kind":kind,"payload":p,"status":"pending","grant":grant["version"] if grant else None})
    row={"_id":secrets.token_hex(16),"user":user,"title":title,"steps":running,"status":"awaiting_confirmation","created":now(),"updated":now()}
    get_database().action_plans.insert_one(row)
    return public(row)


def owned(user,aid):
    row=get_database().action_plans.find_one({"_id":aid,"user":user})
    if not row: raise ActionError("Action not found.")
    return row


def all_plans(user):
    return [public(r) for r in get_database().action_plans.find({"user":user}).sort("created",-1).limit(40)]


def rebind(user,aid):
    row=owned(user,aid)
    if row["status"] not in ("awaiting_confirmation","failed") or any(s["status"] in ("unknown","sending","done") for s in row["steps"]):
        raise ActionError("Only an unexecuted draft can be refreshed.")
    values={}
    for i,s in enumerate(row["steps"]):
        cap={"calendar_event":"calendar_write","email":"email_send"}.get(s["kind"])
        if cap:values[f"steps.{i}.grant"]=google.grant(user,cap)["version"]
    if values:
        updated=get_database().action_plans.find_one_and_update({"_id":aid,"user":user,"status":row["status"],"updated":row["updated"]},{"$set":{**values,"updated":now()}},return_document=ReturnDocument.AFTER)
        if not updated: raise ActionError("The draft changed. Refresh it before confirming.")
        return public(updated)
    return public(row)


def cancel(user,aid):
    col=get_database().action_plans
    row=col.find_one_and_update({"_id":aid,"user":user,"status":{"$in":["awaiting_confirmation","failed"]}},{"$set":{"status":"cancelled","updated":now()}},return_document=ReturnDocument.AFTER)
    if row:return public(row)
    row=col.find_one_and_update({"_id":aid,"user":user,"status":"running"},{"$set":{"cancel_requested":True}},return_document=ReturnDocument.AFTER)
    if row:
        r=public(row);r["message"]="Cancellation requested. An in-flight step may already have completed.";return r
    return public(owned(user,aid))


def _dispatch(user,kind,p,key,version):
    if kind in ("email","calendar_event"):
        if not version:raise ActionError("Connect the required permission, refresh the draft, and review it again.")
        return (google.send_email if kind=="email" else google.send_event)(user,p,key,version)
    from app.personal.service import put_note,add_reminder
    rec=(put_note if kind=="note" else add_reminder)(user,p,dedupe_key=key)
    if not rec or not rec.get("id"):raise ActionError("The step returned no saved record.")
    return {"record_id":str(rec["id"])}


def confirm(user,aid):
    col=get_database().action_plans; token=secrets.token_hex(16); t=now()
    base={"_id":aid,"user":user}
    row=col.find_one_and_update({**base,"$or":[{"status":{"$in":["awaiting_confirmation","failed"]}},{"status":"running","lease":{"$lt":t}}]},
        {"$set":{"status":"running","token":token,"lease":t+LEASE,"updated":t}},return_document=ReturnDocument.AFTER)
    if not row:return public(owned(user,aid))
    ours={**base,"token":token,"status":"running"}
    def change(values):
        return col.update_one(ours,{"$set":{**values,"updated":now()}}).matched_count==1
    for i,s in enumerate(row["steps"]):
        if s["status"]=="done":continue
        key=f"{aid}:{i}"; pre=f"steps.{i}."
        if s["status"]=="sending" and s["kind"]=="email":
            change({pre+"status":"unknown",pre+"error":"Email may have been sent before restart. Check Sent; no retry.","status":"needs_reconciliation"})
            break
        if col.find_one({**ours,"cancel_requested":True}):
            change({"status":"cancelled"});break
        # Atomically fence dispatch against cancellation. Never start a later step
        # after an earlier one fails or the user's cancel wins this race.
        locked=col.update_one({**ours,"cancel_requested":{"$ne":True}},{"$set":{pre+"status":"sending",pre+"error":None,"lease":now()+LEASE}})
        if not locked.matched_count:
            change({"status":"cancelled"});break
        try: receipt=_dispatch(user,s["kind"],s["payload"],key,s.get("grant"))
        except UncertainResult as exc:
            retry=s["kind"]=="calendar_event"  # Calendar inserts carry a stable provider id.
            change({pre+"status":"failed" if retry else "unknown",pre+"error":str(exc),"status":"failed" if retry else "needs_reconciliation"});break
        except (ActionError,ValueError) as exc:
            change({pre+"status":"failed",pre+"error":str(exc)[:300],"status":"failed"});break
        except Exception:
            uncertain=s["kind"]=="email"
            change({pre+"status":"unknown" if uncertain else "failed",pre+"error":"Step did not return a verified receipt.","status":"needs_reconciliation" if uncertain else "failed"});break
        if not change({pre+"status":"done",pre+"receipt":receipt}):break
    else: change({"status":"complete"})
    return public(owned(user,aid))
