"""Deterministic entrypoint tests, no production DB/cloud credentials."""
from datetime import datetime,timedelta,timezone
import pytest
import sys
from types import SimpleNamespace
from fastapi import FastAPI,Header,HTTPException
from fastapi.testclient import TestClient
from app.personal import api,service as s,worker as w
from app.database import mongodb
from app.personal.voice import propose_memory,change_note,change_project,forget_memory,set_assistant_mode
from app.tools.reminders import create_reminder

@pytest.fixture
def setup(monkeypatch):
    def unavailable(*args,**kwargs):raise RuntimeError("Calendar consent missing in fixture")
    monkeypatch.setitem(sys.modules,"app.services.google_actions",SimpleNamespace(list_upcoming_for_briefing=unavailable))
    mongo=pytest.importorskip("mongomock",reason="Install test-only mongomock to run the REST/worker suite.")
    db=mongo.MongoClient(tz_aware=True).db
    monkeypatch.setattr(mongodb,"get_database",lambda:db)
    monkeypatch.setattr(s,"get_database",lambda:db)
    monkeypatch.setattr(w,"deliver",lambda *_:None)
    instant=datetime(2026,12,26,10,tzinfo=timezone.utc)
    monkeypatch.setattr(s,"now",lambda:instant)
    app=FastAPI()
    def auth(authorization:str=Header(default="")):
        if authorization not in {"Bearer a","Bearer b"}:raise HTTPException(401)
        return {"id":authorization[-1]}
    app.include_router(api.router_for(auth));return TestClient(app),db,instant
def client(cli,method,path,uid="a",data=None):
    return cli.request(method,"/api/personal"+path,headers={"Authorization":"Bearer "+uid},**({"json":data} if data is not None else {}))
def test_two_user_notes_and_cited_extract(setup):
    c,db,stamp=setup; conv=mongodb.create_conversation("a","Java assignment");cid=conv["id"]
    msg=mongodb.save_message("a",cid,"user","Maybe I should revise Java tomorrow.")
    mongodb.save_message("a",cid,"assistant","Let's revise Java in the next session.")
    body={"title":"Revision","content":"DSA\nline two","tags":["college"],"source_conversation_id":cid,"source_message_ids":[msg["id"]]}
    assert client(c,"POST","/notes","b",body).status_code==404
    assert client(c,"POST","/notes","a",body|{"user_id":"b"}).status_code==422
    note=client(c,"POST","/notes","a",body).json()["note"];n="/notes/"+note["id"]
    assert client(c,"GET",n,"b").status_code==404
    assert client(c,"PATCH",n,"b",{"content":"wrong owner"}).status_code==404
    assert client(c,"GET",n+"/export").text.startswith("# Revision")
    assert client(c,"PATCH",n,"a",{"content":"DSA\nrevised"}).json()["note"]["content"].endswith("revised")
    res=client(c,"GET","/chats?q=Java%20project").json()["chats"];assert res[0]["conversation_id"]==cid
    summary=client(c,"GET","/chats/"+cid+"/summary").json()
    assert summary["kind"]=="extractive_summary" and summary["proposed_tasks"][0]["scheduled"] is False
    assert db.reminders.count_documents({})==0
    assert client(c,"DELETE",n).status_code==204
    mongodb.delete_conversation_messages("a",cid)
    assert client(c,"GET","/chats?q=Java").json()=={"chats":[]}
    assert not client(c,"GET","/chats/"+cid+"/summary").json()["sources"]
def test_proposals_require_real_owner_confirmation(setup):
    c,db,stamp=setup
    pr=propose_memory("language","Marathi-English","a");pid=pr["proposal_id"]
    assert not s.memories("a") and client(c,"POST","/proposals/"+pid+"/confirm","b").status_code==404
    assert client(c,"POST","/proposals/"+pid+"/confirm").status_code==200
    assert s.voice_context("a",None)["memories"][0]["value"]=="Marathi-English"
    mem={"key":"language","value":"Hindi","confirmed":True}
    assert client(c,"PUT","/memories",data=mem).json()["memory"]["value"]=="Hindi"
    assert client(c,"PUT","/memories",data=mem|{"confirmed":False}).status_code==422
    client(c,"PATCH","/settings",data={"private_session":True})
    assert client(c,"PUT","/memories",data=mem).status_code==409
    assert s.voice_context("a",None)["memories"]==[]
    forget_memory("language","a");assert s.memories("a")==[]
def test_reminder_restart_recurring_cancel_no_duplicate(setup):
    c,db,stamp=setup
    client(c,"PATCH","/settings",data={"timezone":"Asia/Kolkata"})
    p=create_reminder("Revise trees","in 5 minutes",user_id="a",recurrence="daily")
    pid=p["proposal_id"];assert p["status"]=="needs_confirmation" and not s.reminders("a")
    row=client(c,"POST","/proposals/"+pid+"/confirm").json()["reminder"]
    assert client(c,"POST","/proposals/"+pid+"/confirm").status_code==404
    assert w.run_once(db,stamp+timedelta(minutes=4))==0
    due=stamp+timedelta(minutes=5,seconds=5)
    assert w.run_once(db,due)==1 and w.run_once(db,due)==0
    inbox=client(c,"GET","/notifications").json()["notifications"];assert len(inbox)==1
    assert inbox[0]["dispatch_late_seconds"]==5
    assert client(c,"POST","/notifications/"+inbox[0]["id"]+"/read","b").status_code==404
    assert client(c,"POST","/notifications/"+inbox[0]["id"]+"/read").status_code==200
    assert client(c,"PATCH","/reminders/"+row["id"],"b",{"action":"cancel"}).status_code==404
    stale=db.reminders.find_one({"user_id":"a"})
    client(c,"PATCH","/reminders/"+row["id"],data={"action":"cancel"})
    assert not w.dispatch_reminder(db,stale,due+timedelta(days=1))
    assert w.run_once(db,due+timedelta(days=1))==0
def test_owner_workflow_retry_and_lifecycle(setup):
    c,db,stamp=setup
    p={"title":"DSA","remind_at":"in 5 minutes"}
    r1=s.add_reminder("a",p,dedupe_key="one");r2=s.add_reminder("a",p,dedupe_key="one")
    assert r1["id"]==r2["id"]!=s.add_reminder("b",p,dedupe_key="one")["id"]
    rid=r1["id"]; d=client(c,"PATCH","/reminders/"+rid,data={"action":"snooze","minutes":10}).json()["reminder"]
    assert datetime.fromisoformat(d["due_at"])==stamp+timedelta(minutes=10)
    client(c,"PATCH","/reminders/"+rid,data={"action":"complete"})
    assert w.run_once(db,stamp+timedelta(minutes=11))==1 # B only
    assert not client(c,"GET","/notifications","a").json()["notifications"]
def test_projects_modes_and_opt_in_briefings(setup):
    c,db,stamp=setup
    project=change_project("create","a",title="DSA Lab",goal="Ship demo")["project"]
    p=change_project("add","a",project_id=project["id"],task="Write tests")["project"]
    tid=p["tasks"][0]["id"]
    assert client(c,"PATCH","/projects/"+p["id"],"b",{"action":"finish","task_id":tid}).status_code==404
    assert set_assistant_mode("study","a")["mode"]==s.voice_context("a",None)["mode"]
    assert w.run_once(db,stamp)==0
    client(c,"PATCH","/settings",data={"briefing_enabled":True,"briefing_time":"10:01","timezone":"UTC",
                                      "briefing_sources":["tasks","calendar"],"quiet_start":"22:00","quiet_end":"07:00"})
    assert w.run_once(db,stamp+timedelta(minutes=2))==1
    assert w.run_once(db,stamp+timedelta(minutes=3))==0
    briefing=client(c,"GET","/notifications").json()["notifications"][0]
    assert "Write tests" in briefing["body"] and briefing["sources"]["calendar"]["status"]=="unavailable"
    client(c,"PATCH","/settings",data={"briefing_enabled":False})
    assert not w.run_once(db,stamp+timedelta(days=1,minutes=2))
def test_expired_proposal_and_unauthenticated_request(setup):
    c,db,t=setup
    assert c.get("/api/personal/memories").status_code==401
    r=propose_memory("language","Hindi","a");db.personal_proposals.update_one({"user_id":"a"},{"$set":{"expires_at":t-timedelta(seconds=1)}})
    assert client(c,"POST","/proposals/"+r["proposal_id"]+"/confirm").status_code==404
    assert not s.memories("a")

def test_weekly_progress_sources_and_private_badge(setup):
    c,db,t=setup;pr=s.put_project("a",{"title":"DSA","goal":"Study","milestones":["Revise trees"]})
    rid=pr["id"];s.update_project("a",rid,{"action":"finish","task_id":pr["tasks"][0]["id"]})
    week=client(c,"GET","/projects/"+rid+"/weekly").json()
    assert week["progress_streak_days"]==1 and week["next_open_task"] is None
    assert week["last_seven_days"][0]["text"]=="Revise trees" and not week["scheduled"]
    assert client(c,"GET","/projects/"+rid+"/weekly","b").status_code==404
    cid=mongodb.create_conversation("a")["id"];mid=mongodb.save_message("a",cid,"user","Here is the exact original.")["id"]
    url="/chats/"+cid+"/messages/"+mid
    assert client(c,"GET",url).json()["message"]["text"]=="Here is the exact original."
    assert client(c,"GET",url,"b").status_code==404
    propose_memory("voice style","Concise","a")
    assert client(c,"GET","/inbox-count").json()=={"count":1}
    assert client(c,"GET","/inbox-count","b").json()=={"count":0}
def test_quiet_hours_shift_and_worker_restart(setup):
    c,db,t=setup
    saved=client(c,"PATCH","/settings",data={"timezone":"UTC","briefing_enabled":True,"briefing_time":"23:30","quiet_start":"22:00","quiet_end":"07:00"})
    assert saved.status_code==200
    assert not w.run_once(db,t.replace(hour=23,minute=59))
    newday=t+timedelta(days=1)
    assert not w.run_once(db,newday.replace(hour=6,minute=59))
    assert w.run_once(db,newday.replace(hour=7,minute=0))==1
    assert not w.run_once(db,newday.replace(hour=7,minute=2))

def test_older_context_is_separate_from_recent_window(setup):
    c,db,t=setup;cid=mongodb.create_conversation("a")["id"]
    mongodb.save_message("a",cid,"user","Use project codename Mango.")
    for i in range(16):mongodb.save_message("a",cid,"assistant",f"Recent reply {i}.")
    context=s.voice_context("a",cid)
    assert "Mango" in context["summary"] and "Recent reply 15." not in context["summary"]
    assert not s.voice_context("b",cid)["summary"]
    mongodb.delete_conversation_messages("a",cid);assert not s.voice_context("a",cid)["summary"]
