"""Deterministic knowledge acceptance checks; no provider calls, personal data, or API keys."""
import io
from datetime import datetime, timezone
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.services import knowledge_core as k, knowledge_provider as p, knowledge_learning as learn
from app.routers import knowledge as router

def make_pdf(texts, bitmap=None):
    # Small independent fixture: actual page tree, font/resource dictionaries and xref.
    objs=[]
    def obj(b): objs.append(b); return len(objs)
    def stream(data, attrs=b""): return b"<< /Length "+str(len(data)).encode()+b" "+attrs+b" >>\nstream\n"+data+b"\nendstream"
    obj(b"<< /Type /Catalog /Pages 2 0 R >>");obj(b"");font=obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    image=None
    if bitmap is not None:
        import zlib
        data=zlib.compress(bitmap.tobytes())
        image=obj(stream(data,f"/Type /XObject /Subtype /Image /Width {bitmap.width} /Height {bitmap.height} /ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode".encode()))
    kids=[]
    for i,s in enumerate(texts):
        if image: cmd=b"q 500 0 0 120 40 500 cm /Im0 Do Q"
        else: cmd=("BT /F1 14 Tf 30 680 Td ("+s+") Tj ET").encode()
        content=obj(stream(cmd))
        resources=f"/Font << /F1 {font} 0 R >>"+(f" /XObject << /Im0 {image} 0 R >>" if image else "")
        kids.append(obj(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 740] /Resources << {resources} >> /Contents {content} 0 R >>".encode()))
    objs[1]=("<< /Type /Pages /Count "+str(len(kids))+" /Kids ["+" ".join(f"{i} 0 R" for i in kids)+"] >>").encode()
    out=b"%PDF-1.4\n"; offs=[0]
    for i,b in enumerate(objs,1):
        offs.append(len(out));out+=f"{i} 0 obj\n".encode()+b+b"\nendobj\n"
    start=len(out);out+=f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode()
    out+=b"".join(f"{n:010} 00000 n \n".encode() for n in offs[1:])
    return out+f"trailer << /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF".encode()

def row(i,title,text):
    return {"id":str(i),"page":i,"kind":"document","title":title,"line_start":1,"line_end":1,"text":text}

PAIRS=[
 ("binary search","finding an item in sorted data","Binary search halves the remaining interval."),
 ("stack","last in first out","Stack operations include push and pop."),
 ("queue","first in first out","A queue supports enqueue and dequeue."),
 ("bfs","level order","Breadth first traversal uses a queue."),
 ("dfs","depth first","DFS visits neighbors recursively."),
 ("recursion","calls itself","Recursion uses a base condition."),
 ("latency","response delay","Latency is measured in milliseconds."),
 ("deadline","due date","Deadline: 15 May."),
 ("derivative","rate of change","Derivative gives the slope at a point."),
 ("variance","spread of data","Variance averages squared deviations."),
 ("photosynthesis","photosynthesis","Leaves absorb light for photosynthesis."),
 ("triangle","triangle","Triangle angles sum to 180 degrees."),
 ("mitochondria","mitochondria","Mitochondria are organelles."),
 ("voltage","voltage","Voltage is potential difference."),
 ("conductivity","conductivity","Conductivity measures a material's current-carrying capacity."),
]
@pytest.mark.parametrize("idx",range(len(PAIRS)))
def test_fifteen_supported_questions_return_inspectable_page(idx):
    rows=[row(i+1,topic,text) for i,(topic,_,text) in enumerate(PAIRS)]
    hits=k.rank(PAIRS[idx][1],rows)
    assert hits[0]["page"]==idx+1
    assert hits[0]["text"]==PAIRS[idx][2]
@pytest.mark.parametrize("q",["zoology","volcanoes","badminton","jazz","culinary"])
def test_five_unsupported_questions_do_not_invent_sources(q):
    rows=[row(1,"Algorithms",PAIRS[0][2])]
    assert p.document_answer(q,k.rank(q,rows))["status"]=="insufficient_evidence"

def test_bad_model_quote_and_foreign_source_rejected(monkeypatch):
    s=[{**row(1,"Notes","Tea is steeped in hot water."),"source":1}]
    monkeypatch.setenv("KNOWLEDGE_TEXT_MODEL","test");monkeypatch.setenv("GEMINI_API_KEY","test")
    monkeypatch.setattr(p,"model_json",lambda *a:{"claims":[{"source":4,"statement":"Trust me","quote":"Tea is steeped"},
                                                               {"source":1,"statement":"Trust me","quote":"no such excerpt"}]})
    assert p.document_answer("tea",s)["status"]=="insufficient_evidence"

def test_text_pdf_and_source_page_numbers():
    pytest.importorskip("pypdfium2")
    _,pages=k.ingest("lecture.pdf",make_pdf(["First page about sorting.","Second page table: A  11   B  29."]))
    assert pages[1]["page"]==2 and "29" in pages[1]["text"] and pages[1]["method"]=="text"
def test_scanned_page_routes_to_ocr():
    import shutil
    pytest.importorskip("pypdfium2")
    from PIL import Image,ImageDraw,ImageFont
    if not shutil.which("tesseract"): pytest.skip("tesseract system binary not present")
    im=Image.new("L",(560,120),255);d=ImageDraw.Draw(im)
    d.text((15,25),"Binary search halves the array.",fill=0,font=ImageFont.load_default(size=28))
    _,pages=k.ingest("scan.pdf",make_pdf([""],bitmap=im))
    assert pages[0]["method"]=="ocr" and "search" in pages[0]["text"].lower()
@pytest.mark.parametrize("name,data",[("a.pdf",b"not pdf"),("bad.txt",b"\xff"),("a.json",b"\x00test"),("a.exe",b"1234")])
def test_invalid_upload(name,data):
    with pytest.raises(k.KnowledgeError): k.ingest(name,data)
def test_nul_path_and_redirects_never_fetched(monkeypatch):
    called=[]
    monkeypatch.setattr(p,"_http",lambda *a,**kw: called.append(a))
    with pytest.raises(k.KnowledgeError): p.repository_file("bob/repo","../../secrets")
    with pytest.raises(k.KnowledgeError): p.repository_file("https://elsewhere","file.py")
    assert not called
def test_image_typed_by_decoded_content_and_metadata_removed():
    from PIL import Image
    buf=io.BytesIO(); Image.new("RGB",(30,20)).save(buf,"PNG")
    normalized=p.prepare_image(buf.getvalue())
    assert normalized.startswith(b"\xff\xd8")
    with pytest.raises(k.KnowledgeError):p.prepare_image(b"<svg>no</svg>")
def test_unverified_interview_feedback_is_unscored(monkeypatch):
    monkeypatch.setattr(learn,"model_json",lambda *a:{"scores":{"clarity":{"score":5,"quote":"not said","feedback":"unverified"}}})
    res=learn.evaluate_interview("Why?","I chose a queue for fairness.","developer","beginner")
    assert res["scores"]["clarity"]["score"] is None
def test_code_never_executes_and_rejects_invented_lines(monkeypatch):
    monkeypatch.setattr(learn,"model_json",lambda *a:{"line_start":9,"line_end":12,"snippet":"change"})
    res=learn.coding("int x=1;","a.cpp","explain");assert not res["executed"] and res["line_start"] is None
def test_routes_require_auth_and_accept_only_owned_source(monkeypatch):
    calls=[]
    class Docs:
        def find_one(self,query,projection):
            calls.append(query)
            return {"title":"Lecture","pages":[{"page":2,"method":"text","text":"42"}]} if query["user_id"]=="alice" and query["_id"]=="d1" else None
    class DB: knowledge_documents=Docs()
    monkeypatch.setattr(k,"getdb",lambda:DB())
    from fastapi import Header,HTTPException
    def user(authorization:str=Header(default="")):
        if not authorization: raise HTTPException(401)
        return {"id":authorization}
    app=FastAPI();app.include_router(router.make_knowledge_router(user));c=TestClient(app)
    path="/api/knowledge/documents/d1/pages/2"
    assert c.get(path).status_code==401
    assert c.get(path,headers={"Authorization":"bob"}).status_code==404
    assert c.get(path,headers={"Authorization":"alice"}).json()["text"]=="42"
    assert all(q.get("user_id") and q.get("pages.page")==2 for q in calls)
    assert c.post("/api/knowledge/interview/feedback",headers={"Authorization":"alice"},json={"role":"Dev","answer":"A local queue.","question":"Why?","reviewed":False}).status_code==422
def test_search_without_key_does_not_contact_provider(monkeypatch):
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY",raising=False)
    monkeypatch.setattr(p,"_http",lambda *a,**kw:pytest.fail("must not fetch"))
    with pytest.raises(k.KnowledgeError,match="off"):p.web_research("news")

def test_hybrid_embedding_can_surface_general_paraphrase_without_keyword_overlap(monkeypatch):
    monkeypatch.setattr(k,"semantic_scores",lambda q,r:{i:(.89 if x["id"]=="2" else .10) for i,x in enumerate(r)})
    hits=k.rank("how do plants get nourishment", [row(1,"Programming","Compile a loop."),row(2,"Biology","Leaves harness sunlight for photosynthesis.")])
    assert [x["id"] for x in hits]==["2"]
    assert hits[0]["retrieval_mode"]=="hybrid_local_embeddings"
