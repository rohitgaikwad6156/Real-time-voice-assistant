"""Shared Mongo cost counters and active-session leases (no client-supplied rates).

Configuration is deployment-wide. Caps use server UTC days and provider-reported
token deltas; configured cost is an estimate, never a billing guarantee.
"""
import os
import time
from datetime import datetime, timezone
from decimal import Decimal
from pymongo.errors import DuplicateKeyError
from app.database.mongodb import get_database


class BudgetExceeded(ValueError):
    pass


def setting(name,default):
    try: return max(0,int(os.getenv(name,default)))
    except (ValueError,TypeError): return default


def _enabled():
    return os.getenv("VOICE_SHARED_BUDGETS","").lower() in ("1","true","yes")


def _rate(key):
    try:
        x=Decimal(os.getenv(key,"0"))
        return x if x.is_finite() and x>=0 else Decimal(0)
    except Exception:return Decimal(0)


def _check(r):
    limits=[("seconds","VOICE_DAILY_SECONDS",7200),("tools","VOICE_DAILY_TOOL_CALLS",300),
            ("tokens","VOICE_DAILY_TOKENS",0)]
    for field,env,default in limits:
        cap=setting(env,default)
        if cap and r.get(field,0)>=cap:raise BudgetExceeded("Daily "+field+" limit reached. Try again after midnight UTC.")
    cents=setting("VOICE_DAILY_COST_CENTS",0)
    if cents:
        a,b=_rate("VOICE_INPUT_USD_PER_MILLION"),_rate("VOICE_OUTPUT_USD_PER_MILLION")
        if not a or not b:raise BudgetExceeded("Cost limits require configured model input and output rates.")
        cost=(a*r.get("input",0)+b*r.get("output",0))/Decimal(10000)
        if cost>=cents:raise BudgetExceeded("Daily estimated model spend limit reached.")


def _mutate(user,op):
    if not _enabled():return {}
    if not user:raise BudgetExceeded("Sign in before using live voice.")
    try:
        col=get_database().voice_budgets
        for _ in range(24):
            now=time.time(); day=datetime.fromtimestamp(now,timezone.utc).date().isoformat()
            old=col.find_one({"_id":user})
            r=dict(old or {"_id":user,"version":0,"leases":[]})
            if r.get("day")!=day:r.update(day=day,tools=0,tokens=0,input=0,output=0,seconds=0)
            utc_midnight=datetime.fromtimestamp(now,timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
            leases=[]
            for item in r["leases"]:
                end=min(now,item["expires"])
                r["seconds"]+=max(0,end-max(item["charged"],utc_midnight))
                if item["expires"]>now:leases.append({**item,"charged":now})
            r["leases"]=leases
            # Persist charged usage even when a cap rejects this operation.
            rejected=None
            try:op(r,now)
            except BudgetExceeded as exc: rejected=exc
            r["version"]+=1
            if old is None:
                try:col.insert_one(r)
                except DuplicateKeyError:continue
            elif not col.replace_one({"_id":user,"version":old["version"]},r).matched_count:continue
            if rejected:raise rejected
            return r
    except BudgetExceeded:raise
    except Exception:raise BudgetExceeded("Shared usage limits are temporarily unavailable; please reconnect later.") from None
    raise BudgetExceeded("Usage is busy. Try again shortly.")


def acquire_session(user_id,session_id):
    def op(r,t):
        _check(r)
        for x in r["leases"]:
            if x["id"]==session_id:return
        if len(r["leases"])>=max(1,setting("VOICE_CONCURRENT_SESSIONS",2)):raise BudgetExceeded("Another voice session is active. Close it or wait for its lease to expire.")
        r["leases"].append({"id":session_id,"started":t,"charged":t,"expires":t+60})
    _mutate(user_id,op)


def touch_session(user_id,session_id):
    def op(r,t):
        _check(r)
        for x in r["leases"]:
            if x["id"]==session_id:
                x["expires"]=t+60;return
        raise BudgetExceeded("Voice session lease expired. Reconnect to continue.")
    _mutate(user_id,op)


def release_session(user_id,session_id):
    _mutate(user_id,lambda r,t: r.update(leases=[x for x in r["leases"] if x["id"]!=session_id]))


def record_usage(user_id,input_tokens=0,output_tokens=0):
    def op(r,t):
        a,b=max(0,int(input_tokens)),max(0,int(output_tokens))
        r["input"]+=a;r["output"]+=b;r["tokens"]+=a+b;_check(r)
    _mutate(user_id,op)


def charge_tool(user_id):
    def op(r,t):
        _check(r);r["tools"]+=1
    _mutate(user_id,op)


def summary(user_id):
    r=_mutate(user_id,lambda *_:None)
    return {"enabled":_enabled(), "day":r.get("day"),"active_sessions":len(r.get("leases",[])),
        **{k:round(r.get(k,0)) for k in ("seconds","tools","input","output","tokens")}}
