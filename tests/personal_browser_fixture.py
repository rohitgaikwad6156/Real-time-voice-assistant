"""Loopback-only synthetic data for personal_browser_smoke.cjs. Not part of production."""
import sys
from pathlib import Path
from datetime import datetime, timezone
import mongomock,uvicorn
from fastapi import FastAPI,HTTPException,Header
from fastapi.responses import FileResponse,HTMLResponse
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from app.database import mongodb
from app.personal import api, service as s

if __name__=="__main__":
    db=mongomock.MongoClient(tz_aware=True).db
    mongodb.get_database=s.get_database=lambda:db
    demo=mongodb.create_conversation("fixture","Study")
    mongodb.save_message("fixture",demo["id"],"user","I should practise Java tomorrow.")
    mongodb.save_message("fixture",demo["id"],"assistant","Try an array example first.")
    s.propose("fixture","memory",{"key":"style","value":"Use examples"})
    def auth(authorization:str=Header(default="")):
        if authorization!="Bearer fixture-only":raise HTTPException(401)
        return {"id":"fixture"}
    app=FastAPI();app.include_router(api.router_for(auth))
    @app.get("/personal-panel.js")
    def script():return FileResponse(ROOT/"public/personal-panel.js")
    @app.get("/")
    def home():
        return HTMLResponse("""<!doctype html><html><div id="platform-extensions"><div id="personal-mount"></div></div>
        <script>window.VOICE_AUTH_STATE={authenticated:true,user:{id:'fixture'},conversationId:'"""+demo["id"]+"""'};
        window.VoicePlatform={api:async(path,options={})=>{const res=await fetch(path,{...options,headers:{...options.headers,Authorization:'Bearer fixture-only'}});
        if(!res.ok)throw new Error((await res.json()).detail);return res.status===204?{}:res.json();}};</script>
        <script src="/personal-panel.js"></script></html>""")
    uvicorn.run(app,host="127.0.0.1",port=int(sys.argv[1]),log_level="warning")
