// AudioWorklet: Float32 mic frames -> PCM16 mono chunks (~32 ms at 16 kHz). Never stores audio.
class PcmCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buf = new Int16Array(512); this.n = 0;
    this.port.onmessage = (e) => { if (e.data === 'flush') { this.emit(); this.port.postMessage('flushed'); } };
  }
  emit() {
    if (this.n === 0) return;
    const out = this.buf.slice(0, this.n); this.n = 0;
    this.port.postMessage(out.buffer, [out.buffer]);
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) for (let i = 0; i < ch.length; i++) {
      const s = Math.max(-1, Math.min(1, ch[i]));
      this.buf[this.n++] = s < 0 ? s * 0x8000 : s * 0x7fff;
      if (this.n === this.buf.length) this.emit();
    }
    return true;
  }
}
registerProcessor('pcm-capture', PcmCapture);
