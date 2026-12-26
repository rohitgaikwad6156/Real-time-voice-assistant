"""Human activation endpoints are intentionally not exposed to the model."""
from datetime import datetime, timezone
from typing import Literal
from fastapi import APIRouter, Body, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from app.database.mongodb import get_database
from app.services import action_workflows as flow, google_actions as google
from app.services.rate_limiter import rate_limiter
from app.services.usage_budget import summary


class Draft(BaseModel):
    model_config=ConfigDict(extra="forbid")
    title:str=Field(min_length=1,max_length=180)
    steps:list[dict]=Field(min_length=1,max_length=8)


class Confirm(BaseModel):
    model_config=ConfigDict(extra="forbid")
    confirmed:Literal[True]


class Availability(BaseModel):
    model_config=ConfigDict(extra="forbid")
    calendar:str=Field(default="primary",max_length=254)
    start:datetime
    end:datetime
    minutes:int=Field(default=60,ge=5,le=1440)


def call(fn,*args):
    try:return fn(*args)
    except google.ActionError as e:raise HTTPException(400,str(e)) from None


def limit(user,group,n=20):
    ok,delay=rate_limiter.check("action:"+group+":"+user,n,60)
    if not ok:raise HTTPException(429,"Please wait before retrying.",headers={"Retry-After":str(delay or 60)})


def make_action_router(current_user):
    r=APIRouter(prefix="/api",tags=["actions"])
    @r.get("/connections")
    def connections(user=Depends(current_user)):
        return call(google.connections,user["id"])
    @r.post("/connections/google/{cap}/authorize")
    def authorize(cap:str,user=Depends(current_user)):
        limit(user["id"],"oauth",8)
        return call(google.begin_connection,user["id"],cap)
    @r.delete("/connections/google/{cap}")
    def disconnect(cap:str,user=Depends(current_user)):
        return call(google.disconnect,user["id"],cap)
    @r.get("/connections/google/launch")
    def launch(ticket:str):
        if len(ticket)>120:raise HTTPException(400,"Invalid link.")
        url,name,value=call(google.launch,ticket)
        resp=RedirectResponse(url,status_code=303,headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})
        resp.set_cookie(name,value,max_age=480,secure=True,httponly=True,samesite="lax",path="/")
        return resp
    @r.get("/connections/google/callback")
    def callback(request:Request,state:str="",code:str="",error:str=""):
        if len(state)>120 or len(code)>8192:raise HTTPException(400,"Invalid callback.")
        name=google.cookie_name(state)
        try:
            cap=google.finish_connection(state,request.cookies.get(name),code if not error else "")
            message="Connected "+cap.replace("_"," ")+". Close this tab and refresh Connections in your assistant.";status=200
        except google.ActionError as ex:
            message=str(ex);status=400
        resp=PlainTextResponse(message,status_code=status,headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})
        resp.delete_cookie(name,path="/",secure=True,httponly=True,samesite="lax")
        return resp
    @r.post("/calendar/availability")
    def availability(p:Availability,user=Depends(current_user)):
        limit(user["id"],"freebusy")
        cal=call(flow.calendar_id,{"calendar":p.calendar})
        return call(google.availability,user["id"],cal,p.start,p.end,p.minutes)
    @r.get("/actions")
    def actions(user=Depends(current_user)):return {"actions":flow.all_plans(user["id"])}
    @r.get("/actions/{aid}")
    def action(aid:str,user=Depends(current_user)):return flow.public(call(flow.owned,user["id"],aid))
    @r.post("/actions")
    def draft(p:Draft,user=Depends(current_user)):
        limit(user["id"],"preview")
        return call(flow.plan,user["id"],p.title,p.steps)
    @r.post("/actions/{aid}/confirm")
    def confirm(aid:str,p:Confirm,user=Depends(current_user)):
        limit(user["id"],"confirm")
        return call(flow.confirm,user["id"],aid)
    @r.post("/actions/{aid}/refresh")
    def refresh(aid:str,user=Depends(current_user)):return call(flow.rebind,user["id"],aid)
    @r.post("/actions/{aid}/cancel")
    def cancel(aid:str,user=Depends(current_user)):return call(flow.cancel,user["id"],aid)
    @r.post("/action-attachments")
    def upload(file:UploadFile=File(...),user=Depends(current_user)):
        limit(user["id"],"attachment",8)
        return call(flow.attach,user["id"],file.filename or "",file.content_type or "",file.file.read(1024*1024+1))
    @r.get("/usage")
    def usage(user=Depends(current_user)):return summary(user["id"])
    @r.get("/operations/worker/ready",include_in_schema=False)
    def worker_ready():
        try:
            x=get_database().worker_health.find_one({"_id":"personal"})
            t=x["last_success_at"].replace(tzinfo=timezone.utc)
            if not 0<=(datetime.now(timezone.utc)-t).total_seconds()<=120:raise ValueError()
        except Exception:
            raise HTTPException(503,"Worker heartbeat unavailable or stale.") from None
        return {"status":"ready"}
    return r
