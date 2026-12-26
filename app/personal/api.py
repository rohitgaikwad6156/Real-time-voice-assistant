"""Mount once: app.include_router(router_for(current_user))."""
from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from . import service as s, models as m

def call(fn,*a,**kw):
    try:return fn(*a,**kw)
    except s.Missing:raise HTTPException(404,"Resource not found.") from None
    except s.Conflict as exc:raise HTTPException(409,str(exc)) from None
    except PermissionError:raise HTTPException(403,"Not permitted.") from None
    except ValueError as exc:raise HTTPException(422,str(exc)[:300]) from None

def router_for(current_user):
    r=APIRouter(prefix="/api/personal",tags=["personal"])
    who=Depends(current_user)
    @r.get("/settings")
    def get_settings(user=who):return {"settings":call(s.settings,user["id"]),"available_modes":list(s.MODES),"mode_version":1}
    @r.patch("/settings")
    def change_settings(p:m.Settings,user=who):return {"settings":call(s.set_settings,user["id"],p.model_dump(exclude_unset=True))}
    @r.get("/memories")
    def memories(user=who):return {"memories":call(s.memories,user["id"])}
    @r.put("/memories")
    def remember(p:m.Memory,user=who):return {"memory":call(s.remember,user["id"],p.model_dump(exclude_none=True))}
    @r.delete("/memories/{key}",status_code=204)
    def forget(key:str,user=who):call(s.forget,user["id"],key);return Response(status_code=204)
    @r.get("/chats")
    def chats(q:Annotated[str,Query(min_length=1,max_length=180)],user=who):return {"chats":call(s.search_chats,user["id"],q)}
    @r.get("/chats/{cid}/summary")
    def summary(cid:str,user=who):return call(s.summary,user["id"],cid)
    @r.get("/notes")
    def notes(q:Annotated[str,Query(max_length=180)]="",user=who):return {"notes":call(s.notes,user["id"],q)}
    @r.post("/notes",status_code=201)
    def add_note(p:m.Note,user=who):return {"note":call(s.put_note,user["id"],p.model_dump(exclude_none=True))}
    @r.get("/notes/{rid}")
    def note(rid:str,user=who):return {"note":call(s.get_note,user["id"],rid)}
    @r.get("/notes/{rid}/export")
    def export(rid:str,user=who):return Response(call(s.export_note,user["id"],rid),media_type="text/markdown",headers={"Content-Disposition":'attachment; filename="note.md"'})
    @r.patch("/notes/{rid}")
    def edit_note(rid:str,p:m.NoteEdit,user=who):return {"note":call(s.update_note,user["id"],rid,p.model_dump(exclude_unset=True))}
    @r.delete("/notes/{rid}",status_code=204)
    def delete_note(rid:str,user=who):call(s.delete_note,user["id"],rid);return Response(status_code=204)
    @r.get("/reminders")
    def reminders(user=who):return {"reminders":call(s.reminders,user["id"])}
    @r.post("/reminders/preview")
    def preview(p:m.Reminder,user=who):
        from .time_rules import resolve,zone
        tz=p.timezone or call(s.settings,user["id"])["timezone"];due=call(resolve,p.remind_at,tz,s.now())
        return {"due_at":due,"local_time":due.astimezone(zone(tz)).isoformat(),"timezone":tz,"recurrence":p.recurrence,"scheduled":False}
    @r.post("/reminders",status_code=201)
    def add_reminder(p:m.Reminder,user=who):return {"reminder":call(s.add_reminder,user["id"],p.model_dump(exclude_none=True))}
    @r.patch("/reminders/{rid}")
    def edit_reminder(rid:str,p:m.ReminderEdit,user=who):return {"reminder":call(s.update_reminder,user["id"],rid,p.model_dump(exclude_unset=True))}
    @r.get("/projects")
    def projects(user=who):return {"projects":call(s.projects,user["id"])}
    @r.post("/projects",status_code=201)
    def add_project(p:m.Project,user=who):return {"project":call(s.put_project,user["id"],p.model_dump(exclude_none=True))}
    @r.patch("/projects/{rid}")
    def edit_project(rid:str,p:m.ProjectEdit,user=who):return {"project":call(s.update_project,user["id"],rid,p.model_dump(exclude_unset=True))}
    @r.get("/notifications")
    def notifications(user=who):return {"notifications":call(s.notifications,user["id"])}
    @r.post("/notifications/{nid}/read")
    def mark(nid:str,user=who):return {"notification":call(s.read_notification,user["id"],nid)}
    @r.get("/projects/{rid}/weekly")
    def weekly(rid:str,user=who):return call(s.weekly_project,user["id"],rid)
    @r.get("/chats/{cid}/messages/{mid}")
    def source_message(cid:str,mid:str,user=who):return {"message":call(s.source_message,user["id"],cid,mid)}
    @r.get("/inbox-count")
    def badge(user=who):return {"count":call(s.inbox_count,user["id"])}
    @r.get("/proposals")
    def proposals(user=who):return {"proposals":call(s.pending,user["id"])}
    @r.post("/proposals/{rid}/confirm")
    def confirm(rid:str,user=who):return call(s.decide,user["id"],rid,True)
    @r.post("/proposals/{rid}/dismiss")
    def dismiss(rid:str,user=who):return call(s.decide,user["id"],rid,False)
    return r
