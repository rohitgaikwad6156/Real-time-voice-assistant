"""Bounded ingestion, owner-scoped retrieval and inspectable source citations."""
from __future__ import annotations

import hashlib
import math
import os
import re
import sys
from functools import lru_cache
from threading import Lock
from pathlib import Path
import json
import subprocess
from collections import Counter
from datetime import datetime, timezone
from io import BytesIO
from pathlib import PurePath
from uuid import uuid4


class KnowledgeError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


MAX_BYTES = 4 * 1024 * 1024
MAX_PAGES = 40
MAX_CHARS = 160_000
MAX_DOCS = 24
TEXT_EXT = set("txt md rst csv py js ts jsx tsx cpp cc c h hpp java go rs css json html sql sh rb yaml yml xml log".split())
STOP = set("a an and are as at be by do does explain find for from how i in is it me my of on or please that the this to what where which with would".split())
# Local query expansion complements IDF retrieval without sending private notes to an embedding API.
CONCEPTS = (
    ("binary search", "sorted data", "sorted list", "sorted array", "halve the search"),
    ("stack", "last in first out", "lifo"), ("queue", "first in first out", "fifo"),
    ("breadth first", "bfs", "level order"), ("depth first", "dfs", "backtracking"),
    ("recursion", "calls itself", "recursive"), ("latency", "response delay", "response time"),
    ("deadline", "due date", "submission date"), ("database", "data store", "dbms"),
    ("derivative", "rate of change", "slope"), ("variance", "spread of data"),
    ("मुदत", "deadline"), ("पुनरावृत्ती", "revision", "review"), ("द्विआधारी खोज", "binary search"),
)
def utc():
    return datetime.now(timezone.utc)

def getdb():
    from app.database.mongodb import get_database
    return get_database()

def clean(x, n=800):
    return str(x or "").strip()[:n]

def tokens(text):
    low = str(text).casefold()
    out = [w for w in re.findall(r"[^\W_]{2,}", low) if w not in STOP]
    for i, variants in enumerate(CONCEPTS):
        if any(v in low for v in variants):
            out.extend([f"concept_{i}"] * 2)
    return out

def pieces(text, width=1100):
    # Non-overlapping blocks, with stable line references even for code.
    lines = text.splitlines() or [""]
    out, buf, start = [], "", 1
    for no, line in enumerate(lines, 1):
        if buf and len(buf) + len(line) + 1 > width:
            out.append((start, no-1, buf.strip()))
            start, buf = no, ""
        if len(line) > width:
            for i in range(0, len(line), width):
                out.append((no, no, line[i:i+width]))
            start = no+1
        else:
            if not buf:
                start = no
            buf += line + "\n"
    if buf.strip():
        out.append((start, len(lines), buf.strip()))
    return [r for r in out if r[2]]

def ingest(name, raw):
    name = clean(PurePath(str(name).replace("\\","/")).name, 140)
    ext = name.rsplit(".",1)[-1].lower()
    if not raw or len(raw) > MAX_BYTES:
        raise KnowledgeError("Choose a nonempty file of at most 4 MiB.", 413)
    if ext == "pdf" and raw.startswith(b"%PDF-"):
        try:
            p = subprocess.run([sys.executable, "-m", "app.services.knowledge_extract"],
                               input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=55)
            if p.returncode:
                raise ValueError()
            payload = json.loads(p.stdout)
            if "error" in payload:
                raise KnowledgeError(payload["error"], 422)
            pages = payload["pages"]
        except KnowledgeError:
            raise
        except (ValueError, KeyError, subprocess.TimeoutExpired, OSError):
            raise KnowledgeError("Could not safely read this PDF within the extraction limits.",422)
    elif ext in TEXT_EXT:
        try:
            s = raw.decode("utf-8-sig")
        except UnicodeError:
            raise KnowledgeError("Text and code files must use UTF-8.",422)
        if "\x00" in s or len(s)>MAX_CHARS:
            raise KnowledgeError("Unsupported binary content or text file is too long.",422)
        pages = [{"page":1,"text":s,"method":"text"}]
    else:
        raise KnowledgeError("Use a PDF, UTF-8 notes, or a supported code file.",415)
    if not any(p.get("text","").strip() for p in pages):
        raise KnowledgeError("No readable text found. Enable OCR on the server or upload a clearer text PDF.",422)
    return name, pages

def save_document(uid, name, raw):
    docs = getdb().knowledge_documents
    if docs.count_documents({"user_id":uid}, limit=MAX_DOCS)>=MAX_DOCS:
        raise KnowledgeError("Remove an existing document before uploading another.",409)
    name, pages = ingest(name,raw)
    signature = hashlib.sha256(raw).hexdigest()
    # One record owns both originals and all derived material. Deletion is a single scoped write.
    did = hashlib.sha256((uid+"\0"+signature).encode()).hexdigest()[:36]
    record = {"title":name,"pages":pages,"source_hash":signature,"created_at":utc(),"index_version":1}
    if name.lower().endswith(".pdf"):
        record["original_pdf"]=raw
    docs.update_one({"_id":did,"user_id":uid},{"$setOnInsert":record},upsert=True)
    return {"id":did,"title":name,"page_count":len(pages),"pages":[{"page":p["page"],"method":p["method"]} for p in pages]}

def source_rows(uid, did=None, page=None):
    db=getdb()
    scope={"user_id":uid}
    if did: scope["_id"]=did
    rows=[]
    for doc in db.knowledge_documents.find(scope,{"pages":1,"title":1}).limit(MAX_DOCS):
        for p in doc["pages"]:
            if page and p["page"]!=page: continue
            for a,b,s in pieces(p["text"]):
                rows.append({"kind":"document","id":str(doc["_id"]),"title":doc["title"],"page":p["page"],
                             "line_start":a,"line_end":b,"text":s})
    if not did and not page:
        # Read live note contents under the owner predicate; edits/deletions cannot leave stale vectors.
        for n in db.notes.find({"user_id":uid},{"title":1,"content":1}).sort("updated_at",-1).limit(200):
            for a,b,s in pieces(clean(n.get("content"),6000)):
                rows.append({"kind":"note","id":str(n["_id"]),"title":clean(n.get("title")),"page":1,"line_start":a,"line_end":b,"text":s})
    return rows

_EMBED_LOCK = Lock()
@lru_cache(maxsize=1)
def _local_encoder(directory):
    # Only load an operator-provisioned local model; no implicit model downloads or remote code.
    if not directory or not Path(directory).is_dir(): return None
    try:
        from sentence_transformers import SentenceTransformer
        return SentenceTransformer(directory, local_files_only=True, trust_remote_code=False, device="cpu")
    except (ImportError, OSError, ValueError):
        return None

def semantic_scores(query, rows):
    directory=os.getenv("KNOWLEDGE_EMBEDDINGS_DIR","")
    if not directory: return {}
    with _EMBED_LOCK:
        model=_local_encoder(directory)
        if model is None: return {}
        # At most 256 already-owner-filtered chunks. No cross-user caching or persisted vectors.
        try:
            vecs=model.encode([query]+[r["title"]+"\n"+r["text"] for r in rows],
                              batch_size=16,normalize_embeddings=True,show_progress_bar=False)
            return {i:float(v@vecs[0]) for i,v in enumerate(vecs[1:])}
        except (RuntimeError,ValueError,TypeError,MemoryError):
            return {}

def rank(query, rows, limit=5, page_scope=False):
    if not rows: return []
    q=set(tokens(query)); bags=[Counter(tokens(r["title"]+" "+r["text"])) for r in rows]
    counts=Counter(w for b in bags for w in b)
    scored=[]
    for i,(row,bag) in enumerate(zip(rows,bags)):
        score=0
        for w in q.intersection(bag):
            score+=(1.4 if w.startswith("concept_") else 1)*math.log(1+(len(rows)-counts[w]+.5)/(counts[w]+.5))*bag[w]/(bag[w]+1.2)
        score+=sum((2.0 if word.startswith("concept_") else 0.8) for word in q.intersection(tokens(row["title"])))
        scored.append((score,i,row))
    scored.sort(key=lambda x:(-x[0],x[1]))
    candidates=scored[:256]
    semantic=semantic_scores(query,[r[2] for r in candidates])
    matches=[]
    for i,(lex,index,row) in enumerate(candidates):
        sim=semantic.get(i,0.0)
        if lex or (sim>=.44 and semantic) or page_scope:
            # Normalize lexical scores so high-confidence paraphrases can surface.
            combined=(lex/(lex+2.0))+(max(0,sim)*.85 if semantic else 0.0)
            matches.append((combined,index,row))
    matches.sort(key=lambda x:(-x[0],x[1]))
    mode="hybrid_local_embeddings" if semantic else "local_keywords_and_concept_expansion"
    return [{**row,"source":j+1,"retrieval_mode":mode} for j,(_,__,row) in enumerate(matches[:limit])]

def retrieve(uid, query, did=None, page=None):
    if page is not None and (not did or not 1<=page<=MAX_PAGES):
        raise KnowledgeError("Choose a document and a valid page.")
    return rank(clean(query,1500),source_rows(uid,did,page),page_scope=bool(did and page))

def check_claims(model, sources):
    # The model never controls URLs, document IDs or page numbers. Every claim must cite an exact excerpt.
    result=[]
    for c in (model.get("claims") or [])[:6] if isinstance(model,dict) else []:
        if not isinstance(c,dict): continue
        source=next((s for s in sources if s["source"]==c.get("source")),None)
        quote=clean(c.get("quote"),380); statement=clean(c.get("statement"),780)
        norm=lambda s:" ".join(s.casefold().split())
        if source and len(quote)>=6 and statement and norm(quote) in norm(source["text"]):
            result.append({"statement":statement,"quote":quote,"source":source["source"]})
    return result
