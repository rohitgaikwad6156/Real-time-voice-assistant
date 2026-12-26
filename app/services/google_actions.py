"""Optional Google Calendar/Gmail grants; sign-in alone grants no API access.

Only this server handles OAuth codes/tokens. Never log requests to the callback
(including access logs with query strings). No automatic retries of external writes.
"""
import base64
import hashlib
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email import policy
from urllib.parse import quote, urlencode, urlsplit

import httpx
from app.database.mongodb import get_database

SCOPES = {
    "calendar_read": "https://www.googleapis.com/auth/calendar.freebusy",
    "calendar_write": "https://www.googleapis.com/auth/calendar.events.owned",
    "email_send": "https://www.googleapis.com/auth/gmail.send",
}
TOKEN = "https://oauth2.googleapis.com/token"
CAL = "https://www.googleapis.com/calendar/v3"
MAIL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
CALLBACK_PATH = "/api/connections/google/callback"


class ActionError(ValueError):
    """Message is safe to show to the current user."""


class UncertainResult(ActionError):
    """The provider may have performed the action. Do not blindly retry."""


def now():
    return datetime.now(timezone.utc)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def require_cap(cap):
    if cap not in SCOPES:
        raise ActionError("Unknown Google permission.")
    return cap


def config():
    keys = ("ACTION_GOOGLE_CLIENT_ID", "ACTION_GOOGLE_CLIENT_SECRET", "ACTION_GOOGLE_REDIRECT_URI", "ACTION_TOKEN_KEY")
    conf = [os.getenv(k, "").strip() for k in keys]
    if not all(conf):
        raise ActionError("Google actions are not configured on this server.")
    redirect = urlsplit(conf[2])
    if redirect.scheme != "https" or not redirect.hostname or redirect.username or redirect.password or redirect.path != CALLBACK_PATH or redirect.query or redirect.fragment:
        raise ActionError("Configure an exact HTTPS Google action callback URI.")
    try:
        from cryptography.fernet import Fernet
        cipher = Fernet(conf[3].encode())
    except (ValueError, ImportError) as exc:
        raise ActionError("Google action token encryption is not configured.") from exc
    return conf[0], conf[1], conf[2], cipher


def begin_connection(user, cap):
    require_cap(cap)
    _, _, redirect, _ = config()
    ticket = secrets.token_urlsafe(32)
    db = get_database()
    db.action_oauth.create_index("expires", expireAfterSeconds=0)
    db.action_oauth.insert_one({"_id": digest(ticket), "phase": "launch", "user": user, "cap": cap, "expires": now()+timedelta(minutes=5)})
    return {"authorization_url": redirect.rsplit("/", 1)[0]+"/launch?ticket="+ticket,
            "capability": cap, "scope": SCOPES[cap]}


def launch(ticket):
    cid, _, redirect, cipher = config()
    row = get_database().action_oauth.find_one_and_delete({"_id": digest(ticket), "phase": "launch", "expires": {"$gt": now()}})
    if not row:
        raise ActionError("This connection link expired or was already used.")
    state, verifier, cookie = (secrets.token_urlsafe(40) for _ in range(3))
    get_database().action_oauth.insert_one({"_id": digest(state), "user": row["user"], "cap": row["cap"],
        "phase": "callback", "proof": digest(cookie), "pkce": cipher.encrypt(verifier.encode()),
        "expires": now()+timedelta(minutes=8)})
    pkce = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    url = "https://accounts.google.com/o/oauth2/v2/auth?"+urlencode({"client_id": cid,
        "redirect_uri": redirect, "response_type": "code", "scope": SCOPES[row["cap"]],
        "access_type": "offline", "prompt": "consent select_account", "state": state,
        "code_challenge": pkce, "code_challenge_method": "S256"})
    return url, cookie_name(state), cookie


def cookie_name(state):
    return "__Host-va-oauth-" + digest(state)[:16]


def _token_post(data):
    try:
        response = httpx.post(TOKEN, data=data, timeout=12, follow_redirects=False)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        raise ActionError("Google authorization failed. Reconnect this permission.") from None


def finish_connection(state, cookie, code):
    cid, secret, redirect, cipher = config()
    row = get_database().action_oauth.find_one_and_delete({"_id": digest(state), "phase": "callback",
        "proof": digest(cookie or ""), "expires": {"$gt": now()}})
    if not row or not code:
        raise ActionError("Authorization was declined, expired, or opened outside its original browser.")
    t = _token_post({"client_id": cid, "client_secret": secret, "redirect_uri": redirect,
        "grant_type": "authorization_code", "code_verifier": cipher.decrypt(row["pkce"]).decode(), "code": code})
    need = SCOPES[row["cap"]]
    if need not in t.get("scope", "").split() or not t.get("refresh_token"):
        raise ActionError("Google did not grant the requested offline permission. Reconnect to try again.")
    user, cap = row["user"], row["cap"]
    get_database().action_grants.replace_one({"_id": user+":"+cap}, {"_id":user+":"+cap, "user":user, "cap":cap,
        "version":secrets.token_hex(16), "scope":need, "created":now(),
        "refresh":cipher.encrypt(t["refresh_token"].encode())}, upsert=True)
    return cap


def connections(user):
    rows = get_database().action_grants.find({"user":user},{"cap":1})
    active = {r["cap"] for r in rows}
    try:
        config()
        enabled = True
    except ActionError:
        enabled = False
    return {"configured": enabled, "permissions": {cap: cap in active for cap in SCOPES}}


def disconnect(user, cap):
    require_cap(cap)
    get_database().action_grants.delete_one({"_id":user+":"+cap, "user":user})
    return {"status":"disconnected", "capability":cap}


def grant(user, cap):
    row = get_database().action_grants.find_one({"_id":user+":"+require_cap(cap), "user":user})
    if not row:
        raise ActionError("Connect the "+cap.replace("_"," ")+" permission, then review the action again.")
    return row


def _access(user, cap, version=None):
    row = grant(user, cap)
    if version and row["version"] != version:
        raise ActionError("The connected account changed. Create a new preview.")
    cid, secret, _, cipher = config()
    try:
        refresh = cipher.decrypt(row["refresh"]).decode()
    except Exception:
        raise ActionError("Stored grant cannot be opened. Reconnect the account.") from None
    data = _token_post({"grant_type":"refresh_token", "refresh_token":refresh,"client_id":cid,"client_secret":secret})
    if not data.get("access_token"):
        raise ActionError("Google did not return an access token. Reconnect this permission.")
    return {"Authorization":"Bearer "+data["access_token"]}


def _request(method, url, headers, *, write=False, **kwargs):
    try:
        r = httpx.request(method,url,headers=headers,timeout=15,follow_redirects=False,**kwargs)
    except httpx.HTTPError:
        if write:
            raise UncertainResult("No confirmed provider receipt; check your calendar or Sent folder before doing anything else.") from None
        raise ActionError("Google is unavailable. No change was made.") from None
    if write and (r.status_code >= 500 or r.status_code in (408, 504)):
        raise UncertainResult("Provider receipt is uncertain. Check the destination; no automatic retry.")
    if not 200 <= r.status_code < 300:
        if r.status_code == 409 and url.startswith(CAL):
            return {"_conflict": True}
        raise ActionError(f"Google rejected the request (HTTP {r.status_code}). Check permission or try again.")
    try:
        return r.json()
    except ValueError:
        if write:
            raise UncertainResult("Google returned no readable receipt. Check the destination.")
        raise ActionError("Google returned an unreadable response.")


def availability(user, calendar, start, end, minutes=60):
    if start.tzinfo is None or end.tzinfo is None or not timedelta(0)<end-start<=timedelta(days=14):
        raise ActionError("Use an explicit start/end with timezone, no more than 14 days apart.")
    if not 5 <= minutes <= 1440:
        raise ActionError("Duration must be 5 to 1440 minutes.")
    r = _request("POST",CAL+"/freeBusy",_access(user,"calendar_read"),json={"timeMin":start.isoformat(),
        "timeMax":end.isoformat(),"timeZone":"UTC","items":[{"id":calendar}]})
    found = r.get("calendars",{}).get(calendar)
    if not isinstance(found, dict) or found.get("errors") or not isinstance(found.get("busy"),list):
        raise ActionError("Calendar did not report availability. No free time can be assumed.")
    busy=found["busy"]; cursor=start; gaps=[]
    def dt(v): return datetime.fromisoformat(v.replace("Z","+00:00"))
    for a,b in sorted((dt(x["start"]),dt(x["end"])) for x in busy):
        a,b=max(start,a),min(end,b)
        if a>=b: continue
        if a-cursor>=timedelta(minutes=minutes): gaps.append((cursor,a))
        cursor=max(cursor,b)
    if end-cursor>=timedelta(minutes=minutes): gaps.append((cursor,end))
    return {"calendar":calendar,"as_of":now().isoformat(),"busy":busy,
        "free_ranges":[{"start":a.isoformat(),"end":b.isoformat()} for a,b in gaps][:100]}


def list_upcoming_for_briefing(user_id, start_utc, end_utc):
    return availability(user_id,"primary",start_utc,end_utc)["busy"]


def send_event(user,p,key,version):
    headers = _access(user,"calendar_write",version)
    eid = digest(user+":"+key)
    target=CAL+"/calendars/"+quote(p["calendar"],safe="")+"/events"
    body={"id":eid,"summary":p["title"],"start":{"dateTime":p["start"],"timeZone":p["timezone"]},
        "end":{"dateTime":p["end"],"timeZone":p["timezone"]},"attendees":[{"email":x} for x in p["attendees"]],
        "extendedProperties":{"private":{"assistantAction":eid}}}
    r = _request("POST",target,headers,write=True,json=body,params={"sendUpdates":"all"})
    if r.get("_conflict"):
        r = _request("GET", target+"/"+eid,headers)
    if r.get("id")!=eid or r.get("status")=="cancelled" or r.get("extendedProperties",{}).get("private",{}).get("assistantAction")!=eid:
        raise UncertainResult("Could not verify the calendar receipt. Check the selected calendar.")
    return {"provider":"Google Calendar","event_id":eid}


def send_email(user,p,key,version):
    headers = _access(user,"email_send",version)
    msg=EmailMessage(policy=policy.SMTP)
    msg["To"]=", ".join(p["to"]); msg["Subject"]=p["subject"]
    msg["Message-ID"]="<"+digest(user+":"+key)+"@voice-assistant.invalid>"
    msg.set_content(p["body"])
    for a in p.get("attachments",[]):
        row=get_database().action_attachments.find_one({"_id":a["id"],"user":user,"sha":a["sha"],"expires":{"$gt":now()}})
        if not row: raise ActionError("An attachment has expired. Create a new preview.")
        major,minor=row["mime"].split("/",1)
        msg.add_attachment(bytes(row["data"]),maintype=major,subtype=minor,filename=row["name"])
    raw=base64.urlsafe_b64encode(msg.as_bytes()).decode()
    r=_request("POST",MAIL,headers,write=True,json={"raw":raw})
    if not isinstance(r.get("id"),str) or not r["id"]:
        raise UncertainResult("No Gmail message ID returned. Check Sent; this will not be resent.")
    return {"provider":"Gmail","message_id":r["id"]}
