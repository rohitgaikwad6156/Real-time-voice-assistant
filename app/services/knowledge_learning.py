"""Study cards, spaced review, source-aware code review and optional mock interview transcripts."""
import os
import re
from datetime import timedelta
from uuid import uuid4
from .knowledge_core import clean, getdb, utc, retrieve, KnowledgeError
from .knowledge_provider import model_json

def lesson(uid,topic,language,document_id=None,goal=""):
    src=retrieve(uid,topic,document_id) if document_id else []
    if document_id and not src:
        raise KnowledgeError("That document has no matching evidence. Try another topic or choose a general lesson.",422)
    result=model_json('Teach one short lesson in the requested language. With sources, ground it only in those excerpts, attribute any quotation to the given source number; otherwise label as general instruction. Provide {"explanation":"...","worked_example":"...","quiz":"...","expected":"...","why":"...","flashcards":[{"front":"...","back":"..."}]}. Keep to two to four cards.',
                      {"topic":topic,"language":language,"learning_goal":goal,"excerpts":[{"number":s["source"],"text":s["text"]} for s in src]})
    vals={k:clean(result.get(k),2500 if k=="worked_example" else 1500) for k in ("explanation","worked_example","quiz","expected","why")}
    if not all(vals[k] for k in ("explanation","quiz","expected","why")): raise KnowledgeError("Incomplete lesson from provider.",502)
    cards=[{"id":uuid4().hex,"front":clean(c.get("front"),400),"back":clean(c.get("back"),800),"due_at":utc(),"interval_days":0}
           for c in (result.get("flashcards") or [])[:5] if isinstance(c,dict) and clean(c.get("front")) and clean(c.get("back"))]
    return {**vals,"cards":cards,"topic":topic,"language":language,"goal":goal,"sources":src,"evidence_type":"document excerpts" if src else "general lesson"}

def store_lesson(uid,data,source_chat):
    lid=uuid4().hex; doc={**data,"_id":lid,"user_id":uid,"source_chat":source_chat,"created_at":utc(),"attempts":[]}
    getdb().knowledge_lessons.insert_one(doc)
    return lid

def attempt(uid,lid,answer):
    coll=getdb().knowledge_lessons
    d=coll.find_one({"_id":lid,"user_id":uid})
    if not d: raise KnowledgeError("Study session not found.",404)
    r=model_json('Compare the submitted text with the expected concept, accepting paraphrases. Return {"outcome":"correct|partly_correct|incorrect","feedback":"specific explanation of what is right, missing or wrong"}. Do not infer ability from language or accent.',
                 {"question":d["quiz"],"expected":d["expected"],"explanation":d["why"],"submission":answer,"feedback_language":d["language"]})
    grade=r.get("outcome"); feedback=clean(r.get("feedback"),1200)
    if grade not in {"correct","partly_correct","incorrect"} or not feedback: raise KnowledgeError("The response could not be graded reliably.",502)
    entry={"answer":answer,"outcome":grade,"feedback":feedback,"at":utc()}
    if not coll.update_one({"_id":lid,"user_id":uid},{"$push":{"attempts":{"$each":[entry],"$slice":-50}}}).matched_count:
        raise KnowledgeError("Study session was deleted.",404)
    return {**entry,"expected":d["expected"],"why":d["why"]}

def review(uid,lid,card_id,rating):
    coll=getdb().knowledge_lessons
    d=coll.find_one({"user_id":uid,"_id":lid,"cards.id":card_id},{"cards":{"$elemMatch":{"id":card_id}}})
    if not d or not d["cards"]: raise KnowledgeError("Flashcard not found.",404)
    old=int(d["cards"][0].get("interval_days",0)); days={"again":0,"hard":max(1,old),"good":min(90,max(2,old*2))}.get(rating)
    if days is None: raise KnowledgeError("Use again, hard or good.")
    due=utc()+(timedelta(days=days) if days else timedelta(minutes=10))
    r=coll.update_one({"_id":lid,"user_id":uid,"cards":{"$elemMatch":{"id":card_id,"interval_days":old}}},
                      {"$set":{"cards.$.due_at":due,"cards.$.interval_days":days}})
    if not r.matched_count: raise KnowledgeError("Card changed; refresh the due list.",409)
    return {"due_at":due,"interval_days":days}

def due_cards(uid):
    now=utc(); result=[]
    for d in getdb().knowledge_lessons.find({"user_id":uid,"cards.due_at":{"$lte":now}},{"cards":1,"topic":1}).limit(60):
        for c in d["cards"]:
            due=c["due_at"]; due=due.replace(tzinfo=now.tzinfo) if due.tzinfo is None else due
            if due<=now: result.append({**c,"lesson_id":d["_id"],"topic":d["topic"]})
    return sorted(result,key=lambda c:c["due_at"])[:30]

def coding(code,filename,question):
    lines=code.splitlines()
    if not 0<len(code)<=48000 or len(lines)>1400: raise KnowledgeError("Use at most 48k characters and 1,400 lines.")
    numbered="\n".join(f"{i}: {s}" for i,s in enumerate(lines,1))
    r=model_json('Review this code as text: never execute anything. Provide a concise explanation and the smallest helpful corrected snippet or diff. Return {"explanation":"...","line_start":1,"line_end":1,"snippet":"...","uncertainty":"..."}. Cite only lines supplied; if evidence is absent use null line numbers.',
                 {"filename":filename,"numbered_source":numbered,"question_or_error":question})
    a,b=r.get("line_start"),r.get("line_end")
    anchored=type(a) is int and type(b) is int and 1<=a<=b<=len(lines)
    return {"filename":filename,"explanation":clean(r.get("explanation"),3000),"snippet":clean(r.get("snippet"),8000),"uncertainty":clean(r.get("uncertainty"),650),
            "line_start":a if anchored else None,"line_end":b if anchored else None,"executed":False,"applied":False}

RUBRIC={"relevance":"Answers the question with relevant evidence","clarity":"Communicates ideas in a logical sequence",
        "technical_correctness":"Uses accurate concepts, with tradeoffs or reasoning where relevant"}
def interview_question(role,level,previous=""):
    r=model_json('Ask one fair mock interview question for the role and level. If a reviewed previous answer is supplied ask a useful follow-up on it. Return {"question":"..."}; no scoring yet.',
                 {"role":role,"difficulty":level,"previous_reviewed_answer":previous})
    q=clean(r.get("question"),850)
    if not q: raise KnowledgeError("No interview question returned.",502)
    return {"question":q,"rubric":RUBRIC}

def evaluate_interview(question,answer,role,level):
    if len(answer.strip())<8: raise KnowledgeError("Review your transcript and provide a substantive answer first.")
    r=model_json('Evaluate only this reviewed answer text using the supplied rubric. Never infer personality, accent, identity, fluency from audio, employability, or general competence. For each criterion return {"score":1-5,"quote":"exact short quotation from submitted answer","feedback":"specific reason or improvement"}. Return {"scores":{"relevance":{...},"clarity":{...},"technical_correctness":{...}},"follow_up":"one focused question","summary":"one useful next practice step"}. If evidence is insufficient set score null.',
                 {"role":role,"difficulty":level,"rubric":RUBRIC,"question":question,"reviewed_answer":answer})
    rows={}
    for k in RUBRIC:
        d=r.get("scores",{}).get(k,{}) if isinstance(r.get("scores"),dict) else {}
        if not isinstance(d,dict): d={}
        q=clean(d.get("quote"),420);score=d.get("score")
        if type(score) is int and 1<=score<=5 and len(q)>=3 and q in answer:
            rows[k]={"score":score,"quote":q,"feedback":clean(d.get("feedback"),700)}
        else: rows[k]={"score":None,"feedback":"Insufficient supporting quotation for a score."}
    return {"scores":rows,"follow_up":clean(r.get("follow_up"),800),"summary":clean(r.get("summary"),1000)}
