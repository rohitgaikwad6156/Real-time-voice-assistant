"""Optional Web Push; Mongo notification history is authoritative. Never include conversation text."""
from __future__ import annotations
import base64
import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from app.database.mongodb import get_database

# An arbitrary user-supplied URL must never become an outbound request target.
_PUSH_SUFFIXES = ("push.services.mozilla.com", "notify.windows.com", "push.apple.com")
_PUSH_EXACT = {"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"}
def _now(): return datetime.now(timezone.utc)

def endpoint_key(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode()).hexdigest()

def validate_subscription(data):
    endpoint = data.get("endpoint","")
    u = urlsplit(endpoint)
    host = (u.hostname or "").lower()
    if (u.scheme != "https" or u.username or u.password or u.fragment or u.port not in (443,None)
        or len(endpoint)>2048 or not u.path.strip("/") or not(host in _PUSH_EXACT or any(host == zone or host.endswith("."+zone) for zone in _PUSH_SUFFIXES))):
        raise ValueError("Unsupported browser push service.")
    keys = data.get("keys", {})
    def decode(field,n):
        v = keys.get(field, "")
        if not isinstance(v,str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,120}={0,2}", v):
            raise ValueError("Invalid subscription key.")
        try: raw = base64.urlsafe_b64decode(v+"===")
        except (ValueError,TypeError): raise ValueError("Invalid subscription key.") from None
        if len(raw)!=n or (field=="p256dh" and raw[0]!=4): raise ValueError("Invalid subscription key.")
        return v
    return {"endpoint":endpoint, "keys":{"p256dh":decode("p256dh",65),"auth":decode("auth",16)}}

def config():
    return {"public_key":os.getenv("VAPID_PUBLIC_KEY","") if all(os.getenv(n) for n in ["VAPID_PUBLIC_KEY","VAPID_PRIVATE_KEY","VAPID_SUBJECT"]) else ""}

def _websend(subscription, payload):
    import requests
    from pywebpush import webpush
    class NoRedirect(requests.Session):
        def request(self, *args, **kwargs):
            kwargs["allow_redirects"] = False
            return super().request(*args, **kwargs)
    with NoRedirect() as session:
        resp=webpush(subscription_info=validate_subscription(subscription), data=json.dumps(payload),
                     vapid_private_key=os.environ["VAPID_PRIVATE_KEY"],vapid_claims={"sub":os.environ["VAPID_SUBJECT"]},
                     requests_session=session, timeout=6, ttl=300)
        if not (200<=resp.status_code<300): raise RuntimeError("Push provider declined.")

def _send_due(db, row, sender):
    from pymongo import ReturnDocument
    now = _now(); nonce=uuid.uuid4().hex
    run=db.platform_push_jobs.find_one_and_update(
        {"_id":row["_id"],"done":False,"next":{"$lte":now},"expires":{"$gt":now}},
        {"$set":{"next":now+timedelta(minutes=2),"lease":nonce},"$inc":{"attempts":1}},
        return_document=ReturnDocument.AFTER)
    if not run: return
    sub=db.platform_push.find_one({"_id":run["sub"],"user_id":run["user_id"]})
    status="unsubscribed"
    if sub:
        try:
            sender(sub["subscription"], {"id":run["notification_id"],"kind":"notification"})
            status="accepted" # Not a device receipt.
        except Exception as exc:
            code=getattr(getattr(exc,"response",None),"status_code",0)
            if code in (404,410):
                db.platform_push.delete_one({"_id":sub["_id"],"user_id":run["user_id"]}); status="expired"
            elif run["attempts"]<4:
                db.platform_push_jobs.update_one({"_id":run["_id"],"lease":nonce},{"$set":{"next":now+timedelta(seconds=30*(2**run["attempts"])),"state":"retry"}}); return
            else: status="failed"
    db.platform_push_jobs.update_one({"_id":run["_id"],"lease":nonce},{"$set":{"done":True,"state":status}})

def deliver_notification(user_id, notification_id, *, db=None, sender=None):
    if sender is None and not config()["public_key"]: return
    db = get_database() if db is None else db
    now=_now()
    for sub in db.platform_push.find({"user_id":str(user_id)}).limit(10):
        job = hashlib.sha256((str(user_id)+":"+str(notification_id)+":"+sub["_id"]).encode()).hexdigest()
        db.platform_push_jobs.update_one({"_id":job},{"$setOnInsert":{"sub":sub["_id"],"user_id":str(user_id),
            "notification_id":str(notification_id)[:128],"attempts":0,"done":False,"next":now,"expires":now+timedelta(days=1)}},upsert=True)
        _send_due(db, {"_id":job}, sender or _websend)

def retry_pending(db=None):
    if not config()["public_key"]: return
    db=get_database() if db is None else db
    for row in db.platform_push_jobs.find({"done":False,"next":{"$lte":_now()},"expires":{"$gt":_now()}}).sort("next",1).limit(25):
        _send_due(db,row,_websend)
