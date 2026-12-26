"""Authenticated knowledge studio. Mount make_knowledge_router(current_user) once at startup."""
import asyncio
from datetime import timedelta
from typing import Literal
from uuid import uuid4
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from fastapi.routing import APIRoute
from starlette.requests import Request
from pydantic import BaseModel, Field, ConfigDict, SecretStr
from starlette.concurrency import run_in_threadpool
from app.services import knowledge_core as core, knowledge_provider as provider, knowledge_learning as learning

class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")
class Ask(Input):
    query: str=Field(min_length=1,max_length=1500)
    document_id: str|None=Field(None,max_length=64)
    page: int|None=Field(None,ge=1,le=40)
class Lesson(Input):
    topic: str=Field(min_length=1,max_length=220)
    language: str=Field("English",max_length=80)
    goal: str=Field("",max_length=512)
    document_id: str|None=Field(None,max_length=64)
    conversation_id: str|None=Field(None,max_length=64)
    save: bool=False
class Attempt(Input):
    answer: str=Field(min_length=1,max_length=2400)
class Review(Input):
    rating: Literal["again","hard","good"]
class Code(Input):
    question: str=Field(min_length=1,max_length=1400)
    filename: str=Field("snippet",min_length=1,max_length=512)
    code: str=Field("",max_length=48000)
    repository: str=Field("",max_length=150)
    ref: str=Field("",max_length=160)
    token: SecretStr|None=None
class Interview(Input):
    role: str=Field(min_length=1,max_length=140)
    level: Literal["beginner","intermediate","advanced"]="beginner"
    previous: str=Field("",max_length=3500)
class Feedback(Interview):
    question: str=Field(min_length=1,max_length=1200)
    answer: str=Field(min_length=8,max_length=3500)
    reviewed: bool
    elapsed_seconds: int=Field(0,ge=0,le=14400)
    save: bool=False
    session_id: str|None=Field(None,max_length=64)

def call(fn,*args,**kwargs):
    try: return fn(*args,**kwargs)
    except core.KnowledgeError as e: raise HTTPException(e.status,str(e)) from None

def budget(uid,kind,limit):
    from pymongo.errors import DuplicateKeyError
    now=core.utc(); db=core.getdb(); col=db.knowledge_usage
    col.create_index("expires_at",expireAfterSeconds=0)
    key=uid+":"+kind+":"+now.strftime("%Y%m%d%H")
    try:
        col.update_one({"_id":key,"count":{"$lt":limit}},{"$inc":{"count":1},"$setOnInsert":{"user_id":uid,"expires_at":now+timedelta(hours=2)}},upsert=True)
    except DuplicateKeyError: raise core.KnowledgeError("Hourly quota reached. Please try again later.",429)

def owned_chat(uid,cid):
    from app.database.mongodb import get_conversation
    if cid:
        try: chat=get_conversation(uid,cid)
        except ValueError: chat=None
        if not chat: raise core.KnowledgeError("Conversation not found.",404)

def purge_conversation_knowledge(uid,cid):
    """Hook for conversation or account deletion; originals uploaded to the library are independent."""
    core.getdb().knowledge_lessons.delete_many({"user_id":uid,"source_chat":cid})

def purge_account_knowledge(uid):
    for name in ("knowledge_documents","knowledge_lessons","knowledge_interviews","knowledge_usage"):
        core.getdb()[name].delete_many({"user_id":uid})

class BoundedRoute(APIRoute):
    """Limit the streamed request before multipart parsers spool large uploads to disk."""
    def get_route_handler(self):
        original=super().get_route_handler()
        async def bounded(request:Request):
            maximum=core.MAX_BYTES+96_000 if self.path.endswith(("/documents","/vision")) else 240_000
            length=request.headers.get("content-length")
            if length:
                try: declared=int(length)
                except ValueError: raise HTTPException(400,"Invalid Content-Length.")
                if not 0<=declared<=maximum: raise HTTPException(413,"Request exceeds the size limit.")
            total=0
            async def receive():
                nonlocal total
                event=await request.receive()
                total+=len(event.get("body",b""))
                if total>maximum: raise HTTPException(413,"Request exceeds the size limit.")
                return event
            return await original(Request(request.scope,receive))
        return bounded

def make_knowledge_router(current_user):
    api=APIRouter(prefix="/api/knowledge",tags=["Knowledge studio"],route_class=BoundedRoute)

    @api.get("/documents")
    def documents(user=Depends(current_user)):
        rows=core.getdb().knowledge_documents.find({"user_id":user["id"]},{"title":1,"created_at":1}).sort("created_at",-1).limit(core.MAX_DOCS)
        return {"documents":[{"id":d["_id"],"title":d["title"],"created_at":d.get("created_at")} for d in rows]}

    @api.post("/documents",status_code=201)
    async def upload(file: UploadFile=File(...),user=Depends(current_user)):
        await run_in_threadpool(call,budget,user["id"],"upload",10)
        try: raw=await file.read(core.MAX_BYTES+1)
        finally: await file.close()
        return await run_in_threadpool(call,core.save_document,user["id"],file.filename or "",raw)

    @api.get("/documents/{did}/pages/{page}")
    def page(did:str,page:int,user=Depends(current_user)):
        d=core.getdb().knowledge_documents.find_one({"_id":did,"user_id":user["id"],"pages.page":page},{"title":1,"pages":{"$elemMatch":{"page":page}}})
        if not d: raise HTTPException(404,"Page not found.")
        return {"title":d["title"],**d["pages"][0]}

    @api.get("/documents/{did}/pdf")
    def pdf(did:str,user=Depends(current_user)):
        d=core.getdb().knowledge_documents.find_one({"_id":did,"user_id":user["id"]},{"original_pdf":1})
        if not d or "original_pdf" not in d: raise HTTPException(404,"Original PDF not found.")
        return Response(bytes(d["original_pdf"]),media_type="application/pdf",headers={"Content-Disposition":'attachment; filename="source.pdf"',"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})

    @api.delete("/documents/{did}")
    def remove(did:str,user=Depends(current_user)):
        uid=user["id"]; db=core.getdb()
        if not db.knowledge_documents.delete_one({"_id":did,"user_id":uid}).deleted_count: raise HTTPException(404,"Document not found.")
        db.knowledge_lessons.delete_many({"user_id":uid,"sources":{"$elemMatch":{"kind":"document","id":did}}})
        return {"deleted":True}

    @api.post("/ask")
    def ask(a:Ask,user=Depends(current_user)):
        call(budget,user["id"],"model",40)
        sources=call(core.retrieve,user["id"],a.query,a.document_id,a.page)
        return call(provider.document_answer,a.query,sources)

    @api.post("/web")
    def web(a:Ask,user=Depends(current_user)):
        call(budget,user["id"],"web",20)
        return call(provider.web_research,a.query)

    @api.post("/vision")
    async def vision(file:UploadFile=File(...),question:str=Form(...,min_length=1,max_length=1200),
                     conversation_id:str=Form(...,min_length=1,max_length=64),kind:Literal["upload","selected_screen"]=Form("upload"),user=Depends(current_user)):
        uid=user["id"]; await run_in_threadpool(call,owned_chat,uid,conversation_id)
        await run_in_threadpool(call,budget,uid,"vision",30)
        try: raw=await file.read(3*1024*1024+1)
        finally: await file.close()
        answer=await run_in_threadpool(call,provider.visual_answer,raw,question,kind)
        return {**answer,"conversation_id":conversation_id}

    @api.post("/lessons")
    def create_lesson(a:Lesson,user=Depends(current_user)):
        uid=user["id"]; call(owned_chat,uid,a.conversation_id); call(budget,uid,"model",40)
        d=call(learning.lesson,uid,a.topic,a.language,a.document_id,a.goal)
        lid=call(learning.store_lesson,uid,d,a.conversation_id) if a.save else None
        return {k:v for k,v in {**d,"lesson_id":lid,"saved":bool(lid)}.items() if k not in {"expected","why"}}

    @api.get("/lessons")
    def saved_lessons(user=Depends(current_user)):
        rows=core.getdb().knowledge_lessons.find({"user_id":user["id"]},{"topic":1,"goal":1,"created_at":1}).sort("created_at",-1).limit(80)
        return {"lessons":[{"id":d["_id"],"topic":d["topic"],"goal":d.get("goal","")} for d in rows]}

    @api.get("/lessons/{lid}")
    def saved_lesson(lid:str,user=Depends(current_user)):
        d=core.getdb().knowledge_lessons.find_one({"user_id":user["id"],"_id":lid},{"user_id":0,"expected":0,"why":0})
        if not d: raise HTTPException(404,"Lesson not found.")
        return d

    @api.post("/lessons/{lid}/attempt")
    def attempt(lid:str,a:Attempt,user=Depends(current_user)):
        call(budget,user["id"],"model",40); return call(learning.attempt,user["id"],lid,a.answer)

    @api.get("/review")
    def review(user=Depends(current_user)):
        return {"cards":call(learning.due_cards,user["id"])}

    @api.post("/lessons/{lid}/cards/{cid}")
    def rate(lid:str,cid:str,a:Review,user=Depends(current_user)):
        return call(learning.review,user["id"],lid,cid,a.rating)

    @api.delete("/lessons/{lid}")
    def delete_lesson(lid:str,user=Depends(current_user)):
        if not core.getdb().knowledge_lessons.delete_one({"_id":lid,"user_id":user["id"]}).deleted_count: raise HTTPException(404,"Lesson not found.")
        return {"deleted":True}

    @api.post("/code")
    def coding(a:Code,user=Depends(current_user)):
        call(budget,user["id"],"model",40)
        if a.repository and a.code: raise HTTPException(422,"Choose pasted code or one repository file, not both.")
        token=a.token.get_secret_value() if a.token else ""
        if len(token)>1024: raise HTTPException(422,"Invalid GitHub credential.")
        if token and not a.repository: raise HTTPException(422,"A token is only for a selected repository file.")
        file=call(provider.repository_file,a.repository,a.filename,a.ref,token) if a.repository else {"filename":a.filename,"code":a.code}
        result=call(learning.coding,file["code"],file["filename"],a.question)
        return {**result,"repository":a.repository,"revision":file.get("revision")}

    @api.post("/interview/question")
    def question(a:Interview,user=Depends(current_user)):
        call(budget,user["id"],"model",40)
        return call(learning.interview_question,a.role,a.level,a.previous)

    @api.post("/interview/feedback")
    def feedback(a:Feedback,user=Depends(current_user)):
        if not a.reviewed: raise HTTPException(422,"Review and approve the answer text before evaluation.")
        uid=user["id"]; call(budget,uid,"model",40)
        r=call(learning.evaluate_interview,a.question,a.answer,a.role,a.level)
        session=None
        if a.save:
            session=a.session_id or uuid4().hex
            data={"question":a.question,"answer":a.answer,"feedback":r,"elapsed_seconds":a.elapsed_seconds}
            coll=core.getdb().knowledge_interviews
            if a.session_id:
                if not coll.update_one({"_id":session,"user_id":uid},{"$push":{"rounds":{"$each":[data],"$slice":-25}}}).matched_count:
                    raise HTTPException(404,"Interview not found.")
            else: coll.insert_one({"_id":session,"user_id":uid,"role":a.role,"level":a.level,"created_at":core.utc(),"rounds":[data]})
        return {**r,"elapsed_seconds":a.elapsed_seconds,"saved":a.save,"session_id":session}

    @api.get("/interviews")
    def interviews(user=Depends(current_user)):
        docs=core.getdb().knowledge_interviews.find({"user_id":user["id"]},{"role":1,"level":1,"created_at":1}).sort("created_at",-1).limit(80)
        return {"interviews":[{"id":d["_id"],"role":d["role"],"difficulty":d["level"],"created_at":d.get("created_at")} for d in docs]}

    @api.get("/interviews/{session}")
    def interview(session:str,user=Depends(current_user)):
        d=core.getdb().knowledge_interviews.find_one({"_id":session,"user_id":user["id"]},{"user_id":0})
        if not d: raise HTTPException(404,"Interview not found.")
        return d

    @api.delete("/interviews/{session}")
    def forget(session:str,user=Depends(current_user)):
        if not core.getdb().knowledge_interviews.delete_one({"_id":session,"user_id":user["id"]}).deleted_count: raise HTTPException(404,"Interview not found.")
        return {"deleted":True}
    return api
