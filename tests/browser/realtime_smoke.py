"""Manual offline Chromium acceptance: python tests/browser/realtime_smoke.py.
Requires Playwright Python + Chromium (CHROMIUM_PATH may override). Uses a fake
microphone and localhost; no Gemini account, real camera, or microphone needed.
"""
import functools
import http.server
import os
import shutil
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    assets = Path(__file__).resolve().parents[2] / "public"
    handler = functools.partial(http.server.SimpleHTTPRequestHandler,directory=str(assets))
    with http.server.ThreadingHTTPServer(("127.0.0.1",0),handler) as server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        origin = f"http://127.0.0.1:{server.server_port}"
        try:
            with sync_playwright() as pw:
                chromium = os.getenv("CHROMIUM_PATH") or shutil.which("chromium")
                browser = pw.chromium.launch(executable_path=chromium, args=[
                    "--use-fake-device-for-media-stream","--use-fake-ui-for-media-stream",
                    "--autoplay-policy=no-user-gesture-required"])
                context = browser.new_context(permissions=["microphone"])
                page = context.new_page()
                page.goto(origin + "/audio-streamer.js")
                page.add_script_tag(url=origin+"/audio-streamer.js")
                result=page.evaluate("""async()=>{
                    const streamer=new AudioStreamer(); let resolve;
                    const ready=new Promise(r=>resolve=r), sizes=[];
                    try {
                        await streamer.start((pcm,rms)=>{
                            sizes.push(pcm.byteLength);
                            if(sizes.length===10)resolve();
                        });
                        await Promise.race([ready,new Promise((_,reject)=>setTimeout(()=>reject(Error('No PCM')),8000))]);
                        const track=streamer.mediaStream.getAudioTracks()[0];
                        const engine=streamer.captureEngine;
                        streamer.stop();
                        return {engine,sizes,ended:track.readyState};
                    } finally { streamer.stop(); }
                }""")
                assert result["engine"]=="worklet" and result["ended"]=="ended",result
                assert len(result["sizes"])>=10 and set(result["sizes"])=={640},result
                browser.close()
                print("PASS: Chromium microphone -> AudioWorklet -> 20ms PCM16 @16kHz; tracks stopped.")
        finally:
            server.shutdown()

if __name__ == "__main__": main()
