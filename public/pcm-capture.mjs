// Stateful area resampler. Keep the fractional sample window across all render quanta.
export class PcmCapture {
  constructor(fromRate, toRate, emit, frameSamples = Math.round(toRate / 50)) {
    this.step = fromRate / toRate;
    this.remaining = this.step;
    this.sum = 0;
    this.size = frameSamples;
    this.out = new Int16Array(frameSamples);
    this.at = this.power = 0;
    this.emit = emit;
  }
  push(samples) {
    for (let i=0; i<samples.length; ++i) {
      let left = 1;
      const value = Number.isFinite(samples[i]) ? samples[i] : 0;
      while (left > 1e-9) {
        const weight = Math.min(this.remaining, left);
        this.sum += value * weight;
        this.remaining -= weight;
        left -= weight;
        if (this.remaining < 1e-9) {
          const v = Math.max(-1, Math.min(1, this.sum / this.step));
          this.out[this.at++] = Math.round(v * (v < 0 ? 32768 : 32767));
          this.power += v * v;
          this.remaining = this.step;
          this.sum = 0;
          if (this.at === this.size) {
            const buf = this.out.buffer;
            const rms = Math.sqrt(this.power / this.size);
            this.out = new Int16Array(this.size);
            this.at = this.power = 0;
            this.emit(buf, rms);
          }
        }
      }
    }
  }
}
if (typeof registerProcessor === 'function') {
  class PcmCaptureWorklet extends AudioWorkletProcessor {
    constructor(options) {
      super();
      this.capture = new PcmCapture(sampleRate, options.processorOptions.rate, (pcm, rms) =>
        this.port.postMessage({pcm, rms}, [pcm]));
    }
    process(inputs) {
      if (inputs[0]?.[0]) this.capture.push(inputs[0][0]);
      return true;
    }
  }
  registerProcessor('voice-pcm-capture-v1', PcmCaptureWorklet);
}
