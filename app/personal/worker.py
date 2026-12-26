"""Run separately: python -m app.personal.worker. No browser tab or in-process timers required."""
import logging, signal, threading, time as timer, uuid
from datetime import datetime, timedelta
from bson import ObjectId
from app.database.mongodb import get_database
from . import service as s
from .time_rules import UTC, utc, zone, wall, clock, quiet, next_repeat

log=logging.getLogger(__name__)

def wake_after_quiet(local,prefs):
    end=clock(prefs["quiet_end"]);day=local.date()+(timedelta(days=1) if local.time()>=end else timedelta())
    for i in range(4):
        try:return wall(day,end,local.tzinfo,reject_ambiguous=False)
        except ValueError:end=(datetime.combine(day,end)+timedelta(minutes=30)).time()
    return local.astimezone(UTC)+timedelta(hours=3)

def next_brief(stamp,prefs):
    local=utc(stamp).astimezone(zone(prefs["timezone"]))
    for offset in (0,1,2,3):
        try:
            when=wall(local.date()+timedelta(days=offset),clock(prefs["briefing_time"]),local.tzinfo,reject_ambiguous=False)
        except ValueError:continue
        candidate=when.astimezone(local.tzinfo)
        if quiet(candidate.time(),prefs["quiet_start"],prefs["quiet_end"]):
            when=wake_after_quiet(candidate,prefs)
        if when>utc(stamp):return when
    raise ValueError("No available briefing time.")

def deliver(uid,card):
    try:
        from app.services.platform_push import deliver_notification
        deliver_notification(uid,card["id"])
    except ImportError:
        pass # In-app delivery is complete even without a push adapter.
    except Exception as exc:
        log.warning("Optional push unavailable (%s).",type(exc).__name__)

def dispatch_reminder(db,r,stamp):
    due=utc(r["due_at"]);uid=r["user_id"]
    nxt,missed=next_repeat(r.get("anchor_at") or due,r.get("timezone","UTC"),r.get("recurrence","none"),stamp)
    card={"id":str(ObjectId()),"kind":"reminder","resource_id":str(r["_id"]),"title":r["title"],"body":r["remind_at"],
          "created_at":stamp,"source_at":due,"scheduled_at":due,"read_at":None,"channel":"in_app",
          "dispatch_late_seconds":max(0,int((stamp-due).total_seconds())),"missed_occurrences":missed}
    change={"status":"delivered","due_at":None,"updated_at":stamp,"last_delivered_at":stamp}
    if nxt:change.update(status="pending",due_at=nxt,anchor_at=nxt,remind_at=nxt.astimezone(zone(r.get("timezone","UTC"))).isoformat())
    # One document write commits the inbox entry AND advances schedule. No window for a duplicate
    # if a worker exits after the DB acknowledges, or if another worker processed the same version.
    winner=db.reminders.update_one({"_id":r["_id"],"user_id":uid,"version":r.get("version"),"status":"pending","due_at":r["due_at"]},
        {"$set":change,"$inc":{"version":1},"$push":{"inbox":{"$each":[card],"$slice":-60}}})
    if winner.modified_count:deliver(uid,card);return 1
    return 0

def briefing_content(db,uid,prefs,stamp):
    parts=[];src={}
    for key in dict.fromkeys(prefs["briefing_sources"]):
        try:
            if key=="tasks":
                tz=zone(prefs["timezone"]);local=stamp.astimezone(tz);tomorrow=wall(local.date()+timedelta(days=1),clock("00:00"),tz,reject_ambiguous=False)
                rows=list(db.reminders.find({"user_id":uid,"status":"pending","due_at":{"$lte":tomorrow}},{"title":1}).sort("due_at",1).limit(8))
                remaining=[x["title"] for rec in db.projects.find({"user_id":uid}).sort("updated_at",-1).limit(10) for x in rec.get("tasks",[]) if x["status"]=="open"][:5]
                names=[r["title"] for r in rows]+remaining
                value=", ".join(names) if names else "No open project tasks or reminders due today."
            elif key=="calendar":
                from app.services.google_actions import list_upcoming_for_briefing
                periods=list_upcoming_for_briefing(uid,stamp,stamp+timedelta(hours=24))
                zone_now=zone(prefs["timezone"])
                def local_label(t):
                    point=t if isinstance(t,datetime) else datetime.fromisoformat(t.replace("Z","+00:00"))
                    return utc(point).astimezone(zone_now).strftime("%a %H:%M")
                labels=[local_label(x["start"])+"–"+local_label(x["end"]) for x in periods[:4]]
                value=f"{len(periods)} busy interval(s) in the next 24 hours."+(" "+", ".join(labels) if labels else "")
            elif key=="weather":
                if not prefs.get("weather_city"):raise ValueError("Choose a city first.")
                from app.tools.weather import get_weather
                w=get_weather(prefs["weather_city"])
                if w.get("status")!="success":raise RuntimeError("Unavailable")
                value=str(w.get("description") or w.get("message") or w.get("summary") or "Weather available.")[:300]
            else:continue
            src[key]={"status":"available","checked_at":stamp,"text":value};parts.append(key.title()+": "+value)
        except Exception:
            src[key]={"status":"unavailable","checked_at":stamp};parts.append(key.title()+": unavailable.")
    return "\n".join(parts)[:3500],src

def dispatch_briefing(db,r,stamp):
    p=s.DEFAULTS|{k:v for k,v in r.items() if k in s.m.Settings.model_fields};uid=r["user_id"];local=stamp.astimezone(zone(p["timezone"]))
    guard={"_id":r["_id"],"user_id":uid,"briefing_enabled":True,"version":r.get("version"),"next_brief_at":r.get("next_brief_at")}
    if quiet(local.time(),p["quiet_start"],p["quiet_end"]):
        db.personal_settings.update_one(guard,{"$set":{"next_brief_at":wake_after_quiet(local,p)}});return 0
    day=local.date().isoformat();new={"next_brief_at":next_brief(stamp,p)}
    if r.get("last_briefing_date")==day:
        db.personal_settings.update_one(guard,{"$set":new});return 0
    body,sources=briefing_content(db,uid,p,stamp)
    card={"id":str(ObjectId()),"kind":"briefing","title":"Daily briefing","body":body,"sources":sources,
          "source_at":stamp,"created_at":stamp,"read_at":None,"channel":"in_app"}
    new["last_briefing_date"]=day
    winner=db.personal_settings.update_one(guard,{"$set":new,"$push":{"inbox":{"$each":[card],"$slice":-35}}})
    if winner.modified_count:deliver(uid,card);return 1
    return 0

def run_once(db=None,stamp=None,batch=80):
    if db is None:db=get_database()
    stamp=utc(stamp) if stamp else s.now();processed=0; failures=0
    for collection,query,fn in ((db.reminders,{"status":"pending","due_at":{"$lte":stamp}} ,dispatch_reminder),
        (db.personal_settings,{"briefing_enabled":True,"next_brief_at":{"$lte":stamp}},dispatch_briefing)):
        key="due_at" if fn is dispatch_reminder else "next_brief_at"
        jobs=collection.find(query|{"$or":[{"retry_after":{"$exists":False}},{"retry_after":{"$lte":stamp}}]}).sort(key,1).limit(batch)
        for row in jobs:
            try:processed+=fn(db,row,stamp)
            except Exception as exc:
                failures+=1;attempt=int(row.get("attempts",0))+1
                collection.update_one({"_id":row["_id"],"user_id":row["user_id"],"version":row.get("version")},
                    {"$set":{"retry_after":stamp+timedelta(seconds=min(600,2**min(9,attempt))),"last_error":type(exc).__name__},"$inc":{"attempts":1}})
                log.warning("Delivery retry scheduled (%s).",type(exc).__name__)
    db.worker_health.update_one({"_id":"personal"},{"$set":{"last_success_at":stamp,"processed":processed,"failures":failures}},upsert=True)
    return processed

def main():
    from dotenv import load_dotenv
    load_dotenv();logging.basicConfig(level=logging.INFO)
    stop=threading.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stop.set())
    next_retention=next_push=0
    while not stop.is_set():
        try:run_once()
        except Exception as exc:log.warning("Worker pass deferred (%s).",type(exc).__name__)
        tick=timer.monotonic()
        if tick>=next_retention:
            next_retention=tick+3600
            try:
                from app.services.platform_sessions import run_retention_batch
                run_retention_batch()
            except ImportError:pass
            except Exception as exc:log.warning("Retention deferred (%s).",type(exc).__name__)
        if tick>=next_push:
            next_push=tick+60
            try:
                from app.services.platform_push import retry_pending
                retry_pending()
            except ImportError:pass
            except Exception as exc:log.warning("Push retry deferred (%s).",type(exc).__name__)
        stop.wait(5)
if __name__=="__main__":main()
