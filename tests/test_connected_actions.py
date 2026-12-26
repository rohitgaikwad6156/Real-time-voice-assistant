"""Offline acceptance cases: isolated Mongo double, fake Google transports, real routes."""
import asyncio
import base64
import json
import threading
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from urllib.parse import parse_qs,urlsplit
import pytest
from fastapi import FastAPI,HTTPException,Header
from fastapi.testclient import TestClient
from cryptography.fernet import Fernet
from google.genai import types
from app.routers.actions import make_action_router
from app.services import action_workflows as flow,google_actions as g,usage_budget as budget,tool_executor as ex
from app.tools.registry import ToolDefinition,ToolRegistry

mongomock=pytest.importorskip("mongomock",reason="Install requirements-dev.txt for the full action acceptance suite")


@pytest.fixture
def db(monkeypatch):
    database=mongomock.MongoClient(tz_aware=True).voice
    for mod in (flow,g,budget,ex):monkeypatch.setattr(mod,"get_database",lambda:database)
    import app.routers.actions as routes
    monkeypatch.setattr(routes,"get_database",lambda:database)
    monkeypatch.delenv("VOICE_SHARED_BUDGETS",raising=False)
    monkeypatch.delenv("VOICE_SHARED_RATE_LIMITS",raising=False)
    return database


@pytest.fixture
def client(db):
    def identity(authorization:str|None=Header(default=None)):
        if authorization not in ("Bearer alice","Bearer bob"):raise HTTPException(401)
        return {"id":authorization.split()[1]}
    app=FastAPI();app.include_router(make_action_router(identity))
    return TestClient(app)


def headers(u="alice"):return {"Authorization":"Bearer "+u}

def note():return {"kind":"note","payload":{"title":"DSA","content":"Review binary search"}}

def reminder():return {"kind":"reminder","payload":{"title":"Review","remind_at":"2080-01-01T14:00:00+00:00","timezone":"UTC"}}

def email(to=None):return {"kind":"email","payload":{"to":to or ["faculty@example.org"],"subject":"Project","body":"Please review our proposal."}}


def test_draft_never_sends_and_confirmation_is_scoped(client,db,monkeypatch):
    calls=[]
    db.action_grants.insert_one({"_id":"alice:email_send","user":"alice","cap":"email_send","version":"v1"})
    monkeypatch.setattr(g,"send_email",lambda user,p,key,version:calls.append((user,p["subject"],version)) or {"message_id":"gmail-123"})
    body={"title":"Faculty draft","steps":[email()]}
    assert client.post("/api/actions",json=body).status_code==401
    row=client.post("/api/actions",json=body,headers=headers()).json()
    path="/api/actions/"+row["id"]+"/confirm"
    assert row["status"]=="awaiting_confirmation" and not calls
    assert client.post(path,json={"confirmed":False},headers=headers()).status_code==422
    assert client.post(path,json={"confirmed":True},headers=headers("bob")).status_code==400
    assert client.get("/api/actions",headers=headers("bob")).json()["actions"]==[]
    assert not calls
    for _ in range(2):
        got=client.post(path,json={"confirmed":True},headers=headers()).json()
        assert got["status"]=="complete" and got["steps"][0]["receipt"]["message_id"]=="gmail-123"
    assert calls==[("alice","Project","v1")]


def test_concurrent_replay_only_one_dispatch(db,monkeypatch):
    row=flow.plan("alice","Save",[note()])
    started=threading.Event();resume=threading.Event();done=[]
    def fake(*_):
        started.set();assert resume.wait(4);return {"record_id":"saved"}
    monkeypatch.setattr(flow,"_dispatch",fake)
    runner=threading.Thread(target=lambda:done.append(flow.confirm("alice",row["id"])))
    runner.start();assert started.wait(4)
    try:assert flow.confirm("alice",row["id"])["status"]=="running"
    finally:resume.set();runner.join(4)
    assert done[0]["steps"][0]["status"]=="done"


def test_partial_failure_retries_only_unfinished_and_shows_receipts(db,monkeypatch):
    row=flow.plan("alice","Revision",[note(),reminder()])
    order=[]
    def dispatch(user,kind,p,key,v):
        order.append(kind)
        if len(order)==2:raise g.ActionError("reminder worker unavailable")
        return {"record_id":"abc"}
    monkeypatch.setattr(flow,"_dispatch",dispatch)
    a=flow.confirm("alice",row["id"]);assert a["status"]=="failed"
    assert [s["status"] for s in a["steps"]]==["done","failed"]
    b=flow.confirm("alice",row["id"]);assert b["status"]=="complete" and order==["note","reminder","reminder"]


def test_ambiguous_or_crashed_mail_is_not_replayed(db,monkeypatch):
    row=flow.plan("alice","Mail",[email()]);calls=[]
    def uncertain(*_):calls.append(1);raise g.UncertainResult("Connection lost after send.")
    monkeypatch.setattr(flow,"_dispatch",uncertain)
    assert flow.confirm("alice",row["id"])["status"]=="needs_reconciliation"
    assert flow.confirm("alice",row["id"])["status"]=="needs_reconciliation" and calls==[1]
    another=flow.plan("alice","Mail",[email()])
    db.action_plans.update_one({"_id":another["id"]},{"$set":{"steps.0.status":"sending","status":"running","lease":g.now()-timedelta(seconds=5)}})
    assert flow.confirm("alice",another["id"])["status"]=="needs_reconciliation" and calls==[1]


def test_cancellation_and_owner_bound_attachments(db,monkeypatch):
    att=flow.attach("alice","points.txt","text/plain",b"notes")
    step=email();step["payload"]["attachment_ids"]=[att["id"]]
    with pytest.raises(g.ActionError):flow.plan("bob","Test",[step])
    assert flow.plan("alice","Attachment",[step])["steps"][0]["payload"]["attachments"][0]["sha"]==att["sha"]
    row=flow.plan("alice","Revision",[note(),reminder()]);calls=[]
    def run(*args):
        calls.append(1);flow.cancel("alice",row["id"]);return {"record_id":"saved"}
    monkeypatch.setattr(flow,"_dispatch",run)
    got=flow.confirm("alice",row["id"]);assert got["status"]=="cancelled"
    assert calls==[1] and [s["status"] for s in got["steps"]]==["done","pending"]
    with pytest.raises(g.ActionError):flow.plan("alice","Bad",[email(["my teacher"])])


def test_oauth_state_cookie_scopes_encryption_and_disconnect(db,monkeypatch):
    monkeypatch.setenv("ACTION_GOOGLE_CLIENT_ID","mock-id")
    monkeypatch.setenv("ACTION_GOOGLE_CLIENT_SECRET","mock-secret")
    monkeypatch.setenv("ACTION_GOOGLE_REDIRECT_URI","https://example.org"+g.CALLBACK_PATH)
    monkeypatch.setenv("ACTION_TOKEN_KEY",Fernet.generate_key().decode())
    ref=g.begin_connection("alice","email_send")["authorization_url"]
    link,cookie_name,cookie=g.launch(parse_qs(urlsplit(ref).query)["ticket"][0])
    p=parse_qs(urlsplit(link).query)
    assert p["scope"]==[g.SCOPES["email_send"]] and p["code_challenge_method"]==["S256"]
    state=p["state"][0]; assert cookie_name==g.cookie_name(state)
    with pytest.raises(g.ActionError):g.finish_connection(state,"wrong","code")
    monkeypatch.setattr(g,"_token_post",lambda *_:{"scope":g.SCOPES["email_send"],"refresh_token":"fixture-secret-refresh"})
    assert g.finish_connection(state,cookie,"code")=="email_send"
    assert g.connections("alice")["permissions"]=={"calendar_read":False,"calendar_write":False,"email_send":True}
    row=db.action_grants.find_one({"user":"alice"})
    assert b"fixture-secret" not in row["refresh"]
    with pytest.raises(g.ActionError):g.finish_connection(state,cookie,"code")
    with pytest.raises(g.ActionError):g._access("alice","email_send","other-version")
    g.disconnect("alice","email_send")
    assert not g.connections("alice")["permissions"]["email_send"]


def test_free_busy_partial_error_not_treated_as_free(monkeypatch,db):
    monkeypatch.setattr(g,"_access",lambda *_:{})
    day=datetime(2080,1,1,tzinfo=timezone.utc)
    monkeypatch.setattr(g,"_request",lambda *_args,**kw:{"calendars":{"primary":{"errors":[{"reason":"notFound"}]}}})
    with pytest.raises(g.ActionError):g.availability("alice","primary",day,day+timedelta(hours=3))
    monkeypatch.setattr(g,"_request",lambda *_args,**kw:{"calendars":{"primary":{"busy":[{"start":(day+timedelta(hours=1)).isoformat(),"end":(day+timedelta(hours=2)).isoformat()}]}}})
    r=g.availability("alice","primary",day,day+timedelta(hours=3))
    assert len(r["free_ranges"])==2
    with pytest.raises(g.ActionError):flow.plan("alice","TZ",[{"kind":"calendar_event","payload":{"title":"Study","calendar":"primary","start":day.isoformat(),"end":(day+timedelta(hours=1)).isoformat(),"timezone":"Asia/Kolkata"}}])


def test_end_to_end_approved_gmail_protocol(db,monkeypatch):
    row=flow.attach("alice","notes.txt","text/plain",b"verified notes")
    db.action_grants.insert_one({"_id":"alice:email_send","user":"alice","cap":"email_send","version":"v"})
    step=email();step["payload"]["attachment_ids"]=[row["id"]]
    a=flow.plan("alice","mail",[step])
    monkeypatch.setattr(g,"_access",lambda *_:{"Authorization":"Bearer fixture"})
    def request(method,url,headers,**kwargs):
        assert (method,url)==("POST",g.MAIL)
        payload=base64.urlsafe_b64decode(kwargs["json"]["raw"])
        assert b"faculty@example.org" in payload and b"notes.txt" in payload
        return {"id":"receipt"}
    monkeypatch.setattr(g,"_request",request)
    r=flow.confirm("alice",a["id"])
    assert r["steps"][0]["receipt"]=={"provider":"Gmail","message_id":"receipt"}


def test_two_executors_share_writes_reject_owner_injection(db):
    calls=[];registry=ToolRegistry()
    def save(title,*,user_id):calls.append((title,user_id));return {"status":"success"}
    registry.register(ToolDefinition("save","Test",types.Schema(type="OBJECT",properties={"title":{"type":"STRING"}},required=["title"]),save))
    async def scenario():
        for e in (ex.ToolExecutor(registry,"alice","chat"),ex.ToolExecutor(registry,"alice","chat")):
            got=await e.execute("save","call1",{"title":"revision"})
            assert got.response["result"]["status"]=="success"
        assert (await e.execute("save","call1",{"title":"different"})).response["result"]["code"]=="conflict"
        assert (await e.execute("save","call2",{"title":"inject","user_id":"bob"})).response["result"]["status"]=="error"
    asyncio.run(scenario());assert calls==[("revision","alice")]


def test_slow_read_timeout(db):
    reg=ToolRegistry()
    async def slow():await asyncio.sleep(.5)
    item=ToolDefinition("lookup","Test",types.Schema(type="OBJECT",properties={}),slow)
    item.read_only=True;item.timeout_seconds=.01;reg.register(item)
    res=asyncio.run(ex.ToolExecutor(reg,"alice").execute("lookup","read",{}));assert res.response["result"]["code"]=="timeout"


def test_shared_budget_lease_quota_and_worker_readiness(db,monkeypatch,client):
    monkeypatch.setenv("VOICE_SHARED_BUDGETS","true");monkeypatch.setenv("VOICE_CONCURRENT_SESSIONS","1")
    budget.acquire_session("alice","one");budget.acquire_session("alice","one")
    with pytest.raises(budget.BudgetExceeded):budget.acquire_session("alice","two")
    budget.acquire_session("bob","one")
    budget.release_session("alice","one")
    with pytest.raises(budget.BudgetExceeded):budget.touch_session("alice","one")
    budget.acquire_session("alice","two")
    monkeypatch.setenv("VOICE_DAILY_TOKENS","80")
    with pytest.raises(budget.BudgetExceeded):budget.record_usage("alice",45,35)
    assert budget.summary("alice")["tokens"]==80
    assert client.get("/api/operations/worker/ready").status_code==503
    db.worker_health.insert_one({"_id":"personal","last_success_at":g.now()})
    assert client.get("/api/operations/worker/ready").status_code==200
