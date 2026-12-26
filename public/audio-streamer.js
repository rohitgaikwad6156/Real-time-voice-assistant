/** 20 ms PCM16 packets; AEC is requested on the actual input track. */
class AudioStreamer {
  constructor({targetSampleRate=16000, onVoiceActivity=null}={}) {
    this.targetSampleRate = targetSampleRate;
    this.onVoiceActivity = onVoiceActivity;
    this.generation = 0;
    this.isRecording = false;
    this.deviceId = '';
  }
  async start(onAudioChunk) {
    if (this.isRecording) return;
    const generation = ++this.generation;
    let stream;
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error('Microphone requires HTTPS and a supported browser.');
      stream = await navigator.mediaDevices.getUserMedia({audio: {
        channelCount:1, echoCancellation:true, noiseSuppression:true, autoGainControl:true,
        ...(this.deviceId ? {deviceId:{exact:this.deviceId}} : {})
      }});
      if (generation !== this.generation) { stream.getTracks().forEach(t=>t.stop()); return; }
      this.mediaStream = stream;
      const Context = window.AudioContext || window.webkitAudioContext;
      const ctx = this.audioContext = new Context({latencyHint:'interactive'});
      await ctx.resume();
      if (generation !== this.generation) return;
      this.sourceNode = ctx.createMediaStreamSource(stream);
      const packet = (pcm, rms) => {
        if (!this.isRecording || this.generation !== generation) return;
        this.onVoiceActivity?.(rms);
        onAudioChunk(pcm, rms);
      };
      // A failed worklet load is surfaced; fallback is only for legacy browsers.
      if (ctx.audioWorklet && typeof AudioWorkletNode !== 'undefined') {
        await ctx.audioWorklet.addModule('/pcm-capture.mjs');
        if (generation !== this.generation) return;
        this.processorNode = new AudioWorkletNode(ctx,'voice-pcm-capture-v1',{
          numberOfInputs:1,numberOfOutputs:1,outputChannelCount:[1],processorOptions:{rate:this.targetSampleRate}
        });
        this.processorNode.port.onmessage = ({data}) => packet(data.pcm,data.rms);
        this.captureEngine = 'worklet';
      } else {
        const {PcmCapture} = await import('/pcm-capture.mjs');
        if (generation !== this.generation) return;
        const capture = new PcmCapture(ctx.sampleRate,this.targetSampleRate,packet);
        this.processorNode = ctx.createScriptProcessor(1024,1,1);
        this.processorNode.onaudioprocess = event=>capture.push(event.inputBuffer.getChannelData(0));
        this.captureEngine = 'legacy';
      }
      this.muteNode = ctx.createGain(); this.muteNode.gain.value = 0;
      this.sourceNode.connect(this.processorNode);
      this.processorNode.connect(this.muteNode);
      this.muteNode.connect(ctx.destination);
      this.isRecording = true;
    } catch (err) {
      if (generation !== this.generation) return;
      this.stop();
      if (err.name === 'NotAllowedError') throw new Error('Microphone access denied. Enable it in site settings or use text.');
      throw err;
    }
  }
  stop() {
    ++this.generation; this.isRecording = false;
    if (this.processorNode?.port) { this.processorNode.port.onmessage=null; this.processorNode.port.close(); }
    for (const n of [this.sourceNode,this.processorNode,this.muteNode]) n?.disconnect();
    this.mediaStream?.getTracks().forEach(t=>t.stop());
    if (this.audioContext && this.audioContext.state !== 'closed') this.audioContext.close().catch(()=>{});
    this.sourceNode=this.processorNode=this.muteNode=this.audioContext=this.mediaStream=null;
  }
}
if (typeof window !== 'undefined') window.AudioStreamer=AudioStreamer;
