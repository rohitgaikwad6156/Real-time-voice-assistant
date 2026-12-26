"""Short-lived resource-bounded PDF text/OCR subprocess; no network calls."""
import io
import json
import math
import shutil
import subprocess
import sys

from .knowledge_core import MAX_BYTES, MAX_CHARS, MAX_PAGES

def limits():
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (40,42))
        resource.setrlimit(resource.RLIMIT_AS,(800*1024**2,800*1024**2))
        resource.setrlimit(resource.RLIMIT_FSIZE,(8*1024**2,8*1024**2))
    except (ImportError, ValueError, OSError):
        pass

def extract(data):
    try:
        import pypdfium2 as pdf
    except ImportError:
        return {"error":"Install pypdfium2 to enable PDF ingestion."}
    doc=pdf.PdfDocument(data)
    pages=[]; total=0; ocr_pages=0
    try:
        if not 1<=len(doc)<=MAX_PAGES: return {"error":"Upload a PDF containing 1 to 40 pages."}
        for i in range(len(doc)):
            page=doc[i]
            try:
                t=page.get_textpage()
                try:
                    if t.count_chars()>MAX_CHARS-total: return {"error":"This PDF exceeds the extracted-text limit."}
                    text=t.get_text_bounded().replace("\r\n","\n")
                finally: t.close()
                method="text"
                if len(text.strip())<16:
                    method="unreadable"
                    if shutil.which("tesseract") and ocr_pages<8:
                        w,h=page.get_size()
                        if w>0 and h>0 and math.isfinite(w*h):
                            scale=min(2.0,1600/max(w,h),math.sqrt(1800000/(w*h)))
                            bmp=page.render(scale=scale)
                            try:
                                buf=io.BytesIO(); bmp.to_pil().convert("L").save(buf,format="PNG")
                            finally: bmp.close()
                            try:
                                out=subprocess.run(["tesseract","stdin","stdout","--psm","3"],input=buf.getvalue(),
                                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=5)
                                candidate=out.stdout.decode("utf-8","replace").strip()
                                if not out.returncode and len(candidate)>len(text.strip()): text,method=candidate,"ocr"
                            except (OSError,subprocess.TimeoutExpired): pass
                            ocr_pages+=1
                total+=len(text)
                if total>MAX_CHARS: return {"error":"This PDF exceeds the extracted-text limit."}
                pages.append({"page":i+1,"text":text,"method":method})
            finally: page.close()
    finally: doc.close()
    return {"pages":pages}

if __name__=="__main__":
    limits()
    try:
        data=sys.stdin.buffer.read(MAX_BYTES+1)
        result=extract(data) if len(data)<=MAX_BYTES else {"error":"PDF is too large."}
    except Exception:
        result={"error":"Unreadable, encrypted, or unsupported PDF."}
    sys.stdout.write(json.dumps(result))
