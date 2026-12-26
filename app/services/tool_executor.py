"""Validate Live tool calls, inject authenticated identity, fence writes across retries."""
import asyncio
import hashlib
import inspect
import json
import logging
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence
from google.genai import types
from pymongo.errors import DuplicateKeyError
from app.database.mongodb import get_database
from app.services.usage_budget import BudgetExceeded,charge_tool
from app.tools.registry import ToolRegistry,get_default_registry

logger=logging.getLogger(__name__)
RESERVED={"user_id","owner_id","conversation_id","dedupe_key"}
LEGACY={"get_weather","create_reminder","search_notes"}


def err(message,code="invalid"):
    return {"status":"error","code":code,"error":message}


def _get(schema,key,default=None):
    return schema.get(key,default) if isinstance(schema,dict) else getattr(schema,key,default)


def validate(schema,value,depth=0):
    if depth>7:raise ValueError("Arguments nested too deeply.")
    typ=_get(schema,"type","")
    typ=str(getattr(typ,"value",typ)).lower()
    valid={"string":isinstance(value,str) and len(value)<=24000,"integer":type(value) is int,
        "number":type(value) in (float,int) and math.isfinite(value),"boolean":type(value) is bool,
        "array":isinstance(value,list) and len(value)<=100,"object":isinstance(value,dict) and len(value)<=64}
    if typ in valid and not valid[typ]:raise ValueError("Incorrect argument type or size.")
    enums=_get(schema,"enum")
    if enums and value not in enums:raise ValueError("Unsupported option.")
    if isinstance(value,dict):
        props=_get(schema,"properties") or {}; required=_get(schema,"required") or []
        if any(k not in value for k in required):raise ValueError("Missing required argument.")
        if any(k not in props for k in value):raise ValueError("Unknown argument.")
        for k,v in value.items():validate(props[k],v,depth+1)
    if isinstance(value,list) and _get(schema,"items"):
        for v in value:validate(_get(schema,"items"),v,depth+1)


def claim(user,cid,name,call_id,args):
    key=hashlib.sha256(json.dumps([user,cid or "",call_id],separators=(",",":")).encode()).hexdigest()
    sig=hashlib.sha256(json.dumps([name,args],sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
    col=get_database().voice_tool_runs
    try:
        col.insert_one({"_id":key,"user_id":user,"conversation_id":cid,"name":name,"sig":sig,"status":"running","created":datetime.now(timezone.utc)})
        return key,None
    except DuplicateKeyError:
        r=col.find_one({"_id":key,"user_id":user})
        if not r or r["sig"]!=sig:return None,err("Call identifier was reused with different arguments.","conflict")
        return None,r.get("result") or err("Prior write is running or unverified; not repeated.","unverified")


def finish(user,key,result):
    get_database().voice_tool_runs.update_one({"_id":key,"user_id":user,"status":"running"},
        {"$set":{"status":"finished","result":result,"finished":datetime.now(timezone.utc)}})


class ToolExecutor:
    def __init__(self,registry:Optional[ToolRegistry]=None,user_id:Optional[str]=None,conversation_id:Optional[str]=None):
        self.registry=registry or get_default_registry()
        self.local_registry=registry is not None and registry is not get_default_registry()
        self.user_id=user_id;self.conversation_id=conversation_id

    def read_only(self,name):
        td=self.registry.get(name)
        return bool(td and (getattr(td,"read_only",False) or name in ("get_weather","search_notes")))

    async def execute(self,name:str,call_id:str,args:Optional[Dict[str,Any]]=None)->types.FunctionResponse:
        def respond(r):return types.FunctionResponse(name=name or "unknown",id=call_id or None,response={"result":r})
        td=self.registry.get(name)
        if td is None:return respond(err("Unknown tool: "+str(name)[:100],"unknown_tool"))
        try:
            args={} if args is None else args
            if not isinstance(args,dict) or RESERVED.intersection(args) or len(json.dumps(args,allow_nan=False))>60000:raise ValueError("Invalid or reserved arguments.")
            validate(td.parameters,args)
            signature=inspect.signature(td.func)
            requires=getattr(td,"requires_user",True) and name not in LEGACY
            if not self.user_id and requires and (not self.local_registry or "user_id" in signature.parameters):
                return respond(err("Sign in to use this tool.","unauthorized"))
            final=dict(args)
            if self.user_id and "user_id" in signature.parameters:final["user_id"]=self.user_id
            if self.conversation_id and "conversation_id" in signature.parameters:final["conversation_id"]=self.conversation_id
            signature.bind(**final)
        except (TypeError,ValueError,OverflowError):
            return respond(err("Invalid tool arguments. Check required fields, types and allowed choices."))
        timeout=max(.01,min(90.,float(getattr(td,"timeout_seconds",12))))
        write=not self.read_only(name);key=None
        try:
            if self.user_id and write:
                if not call_id or len(call_id)>256:return respond(err("A stable call ID is required for this action."))
                key,past=await asyncio.to_thread(claim,self.user_id,self.conversation_id,name,call_id,args)
                if past is not None:return respond(past)
            if self.user_id:await asyncio.to_thread(charge_tool,self.user_id)
            if key and "dedupe_key" in signature.parameters:final["dedupe_key"]=key
            async def run():
                if inspect.iscoroutinefunction(td.func):return await td.func(**final)
                return await asyncio.to_thread(td.func,**final)
            result=await asyncio.wait_for(run(),timeout=timeout)
        except asyncio.TimeoutError:
            result=err("Tool timed out; a write may still finish. Do not repeat it." if write else "Tool timed out. You may retry.","timeout")
        except BudgetExceeded as exc:result=err(str(exc),"budget")
        except asyncio.CancelledError:
            # For writes a persisted claim remains. Cancelling an await cannot
            # guarantee that a synchronous operation running in a thread stopped.
            raise
        except Exception:
            logger.warning("Tool failed: %s",name)
            result=err("Tool failed or its storage is unavailable. No success was verified.","unavailable")
        if key:
            try:await asyncio.to_thread(finish,self.user_id,key,result)
            except Exception:return respond(err("Receipt could not be saved. This write will not be repeated.","unverified"))
        return respond(result)

    async def execute_calls(self,function_calls:Sequence[Any])->List[types.FunctionResponse]:
        # Reads can share a batch. Never race a mutation with a dependent read/write.
        out=[]; pending=[]; seen=set()
        async def flush():
            if pending:out.extend(await asyncio.gather(*pending));pending.clear()
        for call in function_calls:
            name=getattr(call,"name",""); cid=getattr(call,"id","") or ""; args=getattr(call,"args",{}) or {}
            if cid and cid in seen:continue
            if cid:seen.add(cid)
            if self.read_only(name):
                pending.append(self.execute(name,cid,args))
                if len(pending)>=4:await flush()
            else:
                await flush();out.append(await self.execute(name,cid,args))
        await flush();return out


def get_default_tool_executor(user_id:Optional[str]=None,conversation_id:Optional[str]=None)->ToolExecutor:
    return ToolExecutor(user_id=user_id,conversation_id=conversation_id)
