import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {PcmCapture} from '../public/pcm-capture.mjs';

function render(rate,chunk){
  const outputs=[];
  const capture=new PcmCapture(rate,16000,(pcm)=>outputs.push(...new Int16Array(pcm)));
  const data=Float32Array.from({length:rate},(_,i)=>.3*Math.sin(i/rate*2*Math.PI*350));
  for(let i=0;i<data.length;i+=chunk)capture.push(data.subarray(i,i+chunk));
  return outputs;
}
for(const rate of [44100,48000,16000])test('resampling stays continuous across '+rate+' Hz chunks',()=>{
  const out=render(rate,128);assert.equal(out.length,16000);assert.deepEqual(out,render(rate,999));
});
test('speaker residual is suppressed, sustained onset recovers prefix',()=>{
  const src=readFileSync(new URL('../public/app.js',import.meta.url),'utf8');
  const start=src.indexOf('class SpeechEchoGate'), end=src.indexOf('function handleBargeIn',start);
  const Gate=vm.runInNewContext(src.slice(start,end)+'; SpeechEchoGate');
  const g=new Gate();
  for(let i=0;i<8;i++)assert.equal(g.accept(i,.009,true).length,0);
  assert.equal(g.accept(8,.07,true).length,0); assert.equal(g.accept(9,.08,true).length,0);
  assert.deepEqual([...g.accept(10,.10,true)],[1,2,3,4,5,6,7,8,9,10]);
  assert.deepEqual([...g.accept(11,.03,false)],[11]);
});
