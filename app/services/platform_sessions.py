"""Authenticated device sessions, optional chat retention, and anonymized delivery timings."""
from __future__ import annotations
import hashlib
import math
from datetime import datetime, timedelta, timezone
from app.database import mongodb


class RevokedSession(ValueError):
    pass


def now():
    return datetime.now(timezone.utc)


def session_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf8")).hexdigest()


def ensure_session(token: str, user_id: str, expires: int | float, *, db=None):
    """Call only after normal JWT validation. Use the existing token expiry for tombstones."""
    from pymongo import ReturnDocument
    db = mongodb.get_database() if db is None else db
    if db.platform_erasure.find_one({'_id':user_id},{'_id':1}):
        raise RevokedSession('Account deletion requested. This login is no longer active.')
    key = session_key(token)
    doc = db.platform_devices.find_one_and_update(
        {"_id": key, "user_id": user_id},
        {"$setOnInsert": {"created_at": now(), "expires": datetime.fromtimestamp(expires, timezone.utc),
         "revoked": False, "label": "Signed-in device"}},
        upsert=True, return_document=ReturnDocument.AFTER,
    )
    if not doc or doc.get("revoked"):
        raise RevokedSession("This device has been signed out.")
    return key


def active_sessions(db, uid, current):
    rows = db.platform_devices.find({"user_id": uid, "expires": {"$gt": now()}, "revoked": False}).sort("created_at", -1).limit(100)
    return [{"id": r["_id"], "label": r.get("label","Signed-in device"), "created_at": r.get("created_at"),
             "current": r["_id"] == current} for r in rows]


def revoke(db, uid, key):
    row = db.platform_devices.update_one({"user_id": uid, "_id": key}, {"$set": {"revoked": True}})
    if row.matched_count:
        db.platform_push.delete_many({"user_id": uid, "session": key})
    return bool(row.matched_count)


def run_retention_batch(db=None, limit=100):
    """Opt-in only; rotate schedules to avoid starving later users. No raw cap bypass."""
    from pymongo import ReturnDocument
    db = mongodb.get_database() if db is None else db
    retry_pending_erasure(db)
    count = 0
    t = now()
    for _ in range(20):
        p = db.platform_retention.find_one_and_update(
            {"days":{"$in":[7,30,90]}, "next_at":{"$lte":t}},
            {"$set":{"next_at":t + timedelta(hours=1)}}, sort=[("next_at",1)],
            return_document=ReturnDocument.AFTER)
        if not p: break
        cutoff = t - timedelta(days=p["days"])
        uid = str(p["_id"])
        for chat in db.conversations.find({"user_id":uid,"updated_at":{"$lt":cutoff}}, {"_id":1}).limit(limit):
            # Recheck settings before each irreversible operation.
            if not db.platform_retention.find_one({"_id":uid,"days":p["days"]}): break
            if db.conversations.find_one({"_id":chat["_id"],"user_id":uid,"updated_at":{"$lt":cutoff}}, {"_id":1}):
                count += int(mongodb.delete_conversation(uid, str(chat["_id"])))
    return count


EVENTS = frozenset(("reply_latency_ms","barge_stop_ms","underrun","reconnect_ok","reconnect_failed","tool_ok","tool_failed"))


def metric_summary(events):
    out = {}
    for name in sorted(EVENTS):
        xs = sorted(e["value"] for e in events if e.get("name") == name and isinstance(e.get("value"),(float,int)) and math.isfinite(e["value"]))
        if xs: out[name] = {"n":len(xs),"p50":xs[math.ceil(.5*len(xs))-1],"p95":xs[math.ceil(.95*len(xs))-1]}
    return out

def queue_erasure(db, uid):
    """Single durable marker blocks newly authenticated requests before any deletion."""
    db.platform_erasure.update_one({"_id":uid},{"$setOnInsert":{
        "created_at":now(),"next_at":now(),"attempts":0,"state":"pending"}},upsert=True)
    db.platform_devices.update_many({"user_id":uid},{"$set":{"revoked":True}})


def purge_legacy_audio(uid, audio_root=None):
    from pathlib import Path
    from shutil import rmtree
    root=Path("data/audio") if audio_root is None else Path(audio_root)
    directory=root / hashlib.sha256(uid.encode("utf-8")).hexdigest()
    # Do not traverse redirected operator directories or unrelated pre-migration media.
    if root.is_symlink() or root.parent.is_symlink(): raise RuntimeError("Audio storage requires operator review.")
    if directory.is_symlink(): directory.unlink()
    elif directory.exists(): rmtree(directory)


def _purge_owned(db,uid, audio_root=None):
    from bson import ObjectId
    import re
    for collection in ("personal_settings","memories","projects","personal_proposals","notes","reminders","messages","conversations",
                       "voice_tool_runs","platform_devices","platform_metrics","platform_push","platform_push_jobs",
                       "knowledge_documents","knowledge_lessons","knowledge_interviews"):
        db[collection].delete_many({"user_id":uid})
    for collection in ("action_plans","action_grants","action_attachments","action_oauth"):
        db[collection].delete_many({"user":uid})
    for collection in ("voice_budgets","platform_voice","platform_retention"):
        db[collection].delete_one({"_id":uid})
    db.knowledge_usage.delete_many({"_id":{"$regex":"^"+re.escape(uid)+":"}})
    purge_legacy_audio(uid,audio_root)
    db.users.delete_one({"_id":ObjectId(uid)})


def retry_pending_erasure(db=None, audio_root=None):
    from pymongo import ReturnDocument
    db=mongodb.get_database() if db is None else db
    processed=0
    for _ in range(8):
        t=now()
        job=db.platform_erasure.find_one_and_update({"state":"pending","next_at":{"$lte":t}},
            {"$set":{"next_at":t+timedelta(minutes=5)},"$inc":{"attempts":1}},sort=[("next_at",1)],return_document=ReturnDocument.AFTER)
        if not job:break
        uid=str(job["_id"])
        try:
            _purge_owned(db,uid,audio_root)
            # Second pass after existing sockets/workers have observed revocation.
            if job.get("swept"):
                db.platform_erasure.update_one({"_id":uid},{"$set":{"state":"complete","expires":t+timedelta(days=30)}})
            else:
                db.platform_erasure.update_one({"_id":uid},{"$set":{"swept":True,"next_at":t+timedelta(minutes=6)}})
            processed+=1
        except Exception:
            # Never log owned content or mark a partial deletion successful. Future
            # worker ticks retry this tenant's job; other tenants remain available.
            db.platform_erasure.update_one({"_id":uid},{"$set":{"next_at":t+timedelta(minutes=min(60,job["attempts"]*5))}})
    return processed
