"""Platform routes. Mount build_router(current_user) on the authenticated API."""
from __future__ import annotations
import json
from datetime import timedelta
from typing import Literal
from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError
from app.database import mongodb
from app.services import platform_push as push, platform_sessions as sessions


class Strict(BaseModel):
    model_config=ConfigDict(extra="forbid")
class PushKey(Strict):
    p256dh: str = Field(max_length=120)
    auth: str = Field(max_length=50)
class PushSub(Strict):
    endpoint: str = Field(max_length=2048)
    keys: PushKey
class Remove(Strict):
    endpoint: str = Field(max_length=2048)
class Erase(Strict):
    confirmation: Literal["DELETE MY ACCOUNT"]
class Name(Strict):
    label: str = Field(min_length=1,max_length=70)
class Retention(Strict):
    days: Literal[0,7,30,90]
class Sample(Strict):
    name: Literal["reply_latency_ms","barge_stop_ms","underrun","reconnect_ok","reconnect_failed","tool_ok","tool_failed"]
    value: float = Field(ge=0,le=600000,allow_inf_nan=False)
class Metrics(Strict):
    samples: list[Sample] = Field(min_length=1,max_length=60)
class VoicePrefs(Strict):
    turnMode: Literal["hands-free","push-to-talk"]="hands-free"
    pauseMs: int = Field(default=900,ge=200,le=3000)
    voice: Literal["Puck","Charon","Kore","Fenrir","Aoede"]="Puck"
    spokenLanguage: Literal["auto","en","hi","mr","mixed"]="auto"
    responseLanguage: Literal["auto","en","hi","mr","mixed"]="auto"
    transcriptScript: Literal["auto","latin","devanagari"]="auto"
    brevity: Literal["normal","short","detailed"]="normal"
    playbackRate: float = Field(default=1.0,ge=0.7,le=1.4)

def init_indexes(db=None):
    db=mongodb.get_database() if db is None else db
    db.platform_erasure.create_index("expires",expireAfterSeconds=0)
    db.platform_erasure.create_index([("state",1),("next_at",1)])
    db.platform_devices.create_index("expires",expireAfterSeconds=0)
    db.platform_metrics.create_index("expires",expireAfterSeconds=0)
    db.platform_push_jobs.create_index("expires",expireAfterSeconds=0)
    db.platform_push_jobs.create_index([("done",1),("next",1)])
    db.platform_push.create_index("user_id")
    db.platform_retention.create_index("next_at")
    db.platform_metrics.create_index([("user_id",1),("created_at",-1)])


def build_router(current_user):
    router=APIRouter(prefix="/api/platform",tags=["platform"])
    def me(u): return str(u["id"])
    def token_id(header): return sessions.session_key(header.split(" ",1)[1])

    @router.get("/voice")
    def voice(u=Depends(current_user)):
        row=mongodb.get_database().platform_voice.find_one({"_id":me(u)}) or {}
        return {"settings":VoicePrefs(**row.get("settings",{})).model_dump(),"voices":["Puck","Charon","Kore","Fenrir","Aoede"]}
    @router.put("/voice")
    def set_voice(p:VoicePrefs,u=Depends(current_user)):
        mongodb.get_database().platform_voice.update_one({"_id":me(u)},{"$set":{"settings":p.model_dump()}},upsert=True)
        return {"settings":p.model_dump()}

    @router.get("/push/config")
    def push_config(u=Depends(current_user)): return push.config()
    @router.post("/push/subscriptions",status_code=201)
    def sub(p:PushSub,u=Depends(current_user),authorization:str=Header()):
        if not push.config()["public_key"]: raise HTTPException(503,"Web Push is not configured; use the in-app inbox.")
        try: clean=push.validate_subscription(p.model_dump())
        except ValueError: raise HTTPException(422,"Unsupported push service or invalid subscription.") from None
        uid=me(u); col=mongodb.get_database().platform_push; key=push.endpoint_key(p.endpoint)
        if not col.find_one({"_id":key,"user_id":uid}) and col.count_documents({"user_id":uid},limit=10)>=10:
            raise HTTPException(409,"Remove an old subscription before enabling another device.")
        try: col.update_one({"_id":key,"user_id":uid},{"$set":{"subscription":clean,"session":token_id(authorization)}},upsert=True)
        except DuplicateKeyError: raise HTTPException(409,"Remove the old browser subscription and try again.") from None
        return {"subscribed":True}
    @router.delete("/push/subscriptions")
    def unsub(p:Remove,u=Depends(current_user)):
        mongodb.get_database().platform_push.delete_one({"user_id":me(u),"_id":push.endpoint_key(p.endpoint)})
        return {"subscribed":False}

    @router.get("/devices")
    def devices(u=Depends(current_user),authorization:str=Header()):
        return {"devices":sessions.active_sessions(mongodb.get_database(),me(u),token_id(authorization))}
    @router.put("/devices/current")
    def name(p:Name,u=Depends(current_user),authorization:str=Header()):
        q={"_id":token_id(authorization),"user_id":me(u),"revoked":False}
        if not mongodb.get_database().platform_devices.update_one(q,{"$set":{"label":p.label.strip()}}).matched_count:
            raise HTTPException(404,"Current device session not found.")
        return {"saved":True}
    @router.delete("/devices/current")
    def revoke_current(u=Depends(current_user),authorization:str=Header()):
        if not sessions.revoke(mongodb.get_database(),me(u),token_id(authorization)): raise HTTPException(404,"Current device not found.")
        return {"revoked":True}
    @router.delete("/devices/{key}")
    def revoke(key:str,u=Depends(current_user)):
        if not sessions.revoke(mongodb.get_database(),me(u),key): raise HTTPException(404,"Device not found.")
        return {"revoked":True}

    @router.get("/retention")
    def retention(u=Depends(current_user)):
        row=mongodb.get_database().platform_retention.find_one({"_id":me(u)}) or {}
        return {"days":row.get("days",0)}
    @router.put("/retention")
    def set_retention(p:Retention,u=Depends(current_user)):
        mongodb.get_database().platform_retention.update_one({"_id":me(u)},{"$set":{"days":p.days,"next_at":sessions.now()}},upsert=True)
        return {"days":p.days}

    @router.post("/account-erasure",status_code=202)
    def erase(p:Erase,u=Depends(current_user),authorization:str=Header()):
        from app.services.auth import decode_access_token
        token=authorization.split(" ",1)[1]
        try:
            claims=decode_access_token(token)
            fresh=0 <= sessions.now().timestamp()-float(claims.get("iat",0)) <= 600
            if not fresh or claims.get("sub")!=me(u): raise ValueError()
        except (ValueError,TypeError):
            raise HTTPException(403,"Sign out and sign in again before requesting account deletion.") from None
        sessions.queue_erasure(mongodb.get_database(),me(u))
        return {"status":"queued","message":"Account locked. The worker will erase your owned data."}

    @router.get("/export/{conversation_id}")
    def export(conversation_id:str,u=Depends(current_user)):
        uid=me(u); chat=mongodb.get_conversation(uid,conversation_id)
        if not chat: raise HTTPException(404,"Conversation not found.")
        def lines():
            yield json.dumps({"type":"conversation","id":conversation_id,"title":chat.get("title","")},ensure_ascii=False)+"\n"
            rows=mongodb.get_database().messages.find({"user_id":uid,"conversation_id":conversation_id},
                {"role":1,"text":1,"created_at":1,"status":1}).sort([("created_at",1),("_id",1)]).batch_size(100)
            for m in rows:
                yield json.dumps({k:m.get(k) for k in ["role","text","created_at","status"]},default=str,ensure_ascii=False)+"\n"
        return StreamingResponse(lines(),media_type="application/x-ndjson",headers={
            "Content-Disposition":"attachment; filename=voice-conversation.ndjson","Cache-Control":"no-store"})

    @router.post("/metrics",status_code=201)
    def metrics(body:Metrics,u=Depends(current_user)):
        now=sessions.now(); uid=me(u)
        bucket=str(int(now.timestamp()//10))
        row={"_id":uid+":"+bucket,"user_id":uid,"created_at":now,"expires":now+timedelta(days=7),
             "samples":[s.model_dump() for s in body.samples]}
        try: mongodb.get_database().platform_metrics.insert_one(row)
        except DuplicateKeyError: raise HTTPException(429,"Wait ten seconds before sharing another batch.") from None
        return {"accepted":len(body.samples)}
    @router.get("/metrics")
    def dashboard(u=Depends(current_user)):
        since=sessions.now()-timedelta(days=7)
        rows=mongodb.get_database().platform_metrics.find({"user_id":me(u),"created_at":{"$gt":since}},{"samples":1}).sort("created_at",-1).limit(200)
        return {"summary":sessions.metric_summary([sample for row in rows for sample in row["samples"]]),
                "scope":"most recent 200 shared batches, up to seven days"}
    @router.delete("/metrics")
    def reset_metrics(u=Depends(current_user)):
        mongodb.get_database().platform_metrics.delete_many({"user_id":me(u)})
        return {"cleared":True}
    return router
