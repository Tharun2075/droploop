// DropLoop rider page: push-to-talk mic -> /ws/rider, 24 kHz audio playback, transcript, tool chips, latency HUD.
const $ = (id) => document.getElementById(id);
const talkBtn = $('talk'), liveBadge = $('live');
let ws, ctx, micNode, micStream, talking = false, pressed = false, ready = false, flushWaiter = null;
let playHead = 0, playing = [];            // scheduled AudioBufferSourceNodes
let turn = 0, tSpeechEnd = 0, gotFirstAudio = false, toolMs = 0, hudSent = {};
let lastLine = { you: null, agent: null };

function line(kind, text) {
  const t = $('transcript');
  if ((kind === 'you' || kind === 'agent') && lastLine[kind] && t.lastElementChild === lastLine[kind]) {
    lastLine[kind].textContent += text; t.scrollTop = t.scrollHeight; return;
  }
  const d = document.createElement('div'); d.className = 'line ' + kind; d.textContent = text;
  t.appendChild(d); t.scrollTop = t.scrollHeight;
  if (kind === 'you' || kind === 'agent') lastLine[kind] = d;
}

// Chip/line suffix for a tool result: read tools never say saved.
function toolTag(name, r) { return r.queued_id ? ' - waiting for dispatcher' : (r.ok ? (READ_TOOLS.includes(name) ? ' - checked' : ' - saved') : ' - ' + (r.reason || 'failed')); }
const READ_TOOLS = ['lookup_order'];

function chip(id, label, cls) {
  let c = document.querySelector(`[data-call="${id}"]`);
  const box = $('chips');
  if (box.querySelector('.muted')) box.innerHTML = '';
  if (!c) { c = document.createElement('span'); c.dataset.call = id; box.prepend(c); }
  c.className = 'chip ' + cls; c.textContent = label;
}

function stopPlayback() {
  for (const s of playing) { try { s.stop(); } catch (e) {} }
  playing = []; if (ctx) playHead = ctx.currentTime;
}

function playPcm24k(buf) {
  if (!ctx) return;
  const i16 = new Int16Array(buf);
  const ab = ctx.createBuffer(1, i16.length, 24000);
  const ch = ab.getChannelData(0);
  for (let i = 0; i < i16.length; i++) ch[i] = i16[i] / 32768;
  const src = ctx.createBufferSource(); src.buffer = ab; src.connect(ctx.destination);
  const at = Math.max(ctx.currentTime + 0.02, playHead);
  src.start(at); playHead = at + ab.duration;
  playing.push(src); src.onended = () => { playing = playing.filter((s) => s !== src); };
}

function sendHud() {
  if (!turn || hudSent[turn]) return;
  hudSent[turn] = true;
  const e2fa = gotFirstAudio && tSpeechEnd ? Math.round(firstAudioAt - tSpeechEnd) : null;
  ws.send(JSON.stringify({ type: 'hud', turn, e2fa_ms: e2fa, tool_ms: toolMs || null }));
}
let firstAudioAt = 0;

async function ensureAudio() {
  if (ctx) { if (ctx.state === 'suspended') await ctx.resume(); return; }
  ctx = new AudioContext({ sampleRate: 16000 });   // mic at 16 kHz; 24 kHz buffers are resampled on playback
  await ctx.audioWorklet.addModule('/static/pcm-capture.js');
}

// One mic stream per page, opened on the first press and kept: audio is only SENT while talking.
async function micOn() {
  if (micStream) return;
  await ensureAudio();
  micStream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
  const src = ctx.createMediaStreamSource(micStream);
  micNode = new AudioWorkletNode(ctx, 'pcm-capture');
  micNode.port.onmessage = (e) => {
    if (e.data === 'flushed') { if (flushWaiter) flushWaiter(); return; }
    if (talking && e.data instanceof ArrayBuffer && ws.readyState === 1) ws.send(e.data); };
  src.connect(micNode);
}

// Push the worklet's partial chunk (up to 32 ms of tail speech) before the turn ends.
function flushMic() {
  return new Promise((res) => {
    if (!micNode) return res();
    const t = setTimeout(done, 100);
    function done() { clearTimeout(t); flushWaiter = null; res(); }
    flushWaiter = done; micNode.port.postMessage('flush');
  });
}

function micOff() {
  if (micStream) micStream.getTracks().forEach((t) => t.stop());
  micStream = null; if (micNode) micNode.disconnect(); micNode = null;
}

async function startTalk() {
  if (!ready || talking || pressed) return;
  pressed = true;
  stopPlayback();                                 // barge-in: silence the agent at once
  try { await micOn(); } catch (e) { pressed = false; line('sys', 'Microphone blocked: ' + e.message); return; }
  if (!pressed) { micOff(); return; }             // released while the mic was opening: send nothing
  talking = true; talkBtn.classList.add('live'); talkBtn.textContent = 'Listening... release to send';
  liveBadge.classList.add('on'); liveBadge.textContent = 'Sending audio';
  ws.send(JSON.stringify({ type: 'start' }));
}

async function endTalk() {
  pressed = false;
  if (!talking) return;
  const tRelease = performance.now();
  await flushMic();                               // tail audio goes out before 'stop'
  talking = false;
  talkBtn.classList.remove('live'); talkBtn.textContent = 'Hold to talk';
  liveBadge.classList.remove('on'); liveBadge.textContent = 'Not sending';
  ws.send(JSON.stringify({ type: 'stop' }));
  newTurn(); tSpeechEnd = tRelease;
}

function newTurn() {
  tSpeechEnd = performance.now(); gotFirstAudio = false; toolMs = 0;
  $('hud-e2fa').textContent = '...'; $('hud-tool').textContent = '-';
}

function sendText() {
  const v = $('text').value.trim(); if (!v || !ready) return;
  ensureAudio().catch(() => {});
  stopPlayback(); $('text').value = '';
  line('you', v); lastLine.you = null;
  ws.send(JSON.stringify({ type: 'text', text: v }));
  newTurn();
}

function connect() {
  ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/rider');
  ws.binaryType = 'arraybuffer';
  ws.onmessage = (ev) => {
    if (ev.data instanceof ArrayBuffer) {
      if (talking) return;                        // never play over the rider
      if (!gotFirstAudio) {
        gotFirstAudio = true; firstAudioAt = performance.now();
        if (tSpeechEnd) $('hud-e2fa').textContent = Math.round(firstAudioAt - tSpeechEnd);
      }
      playPcm24k(ev.data); return;
    }
    const m = JSON.parse(ev.data);
    switch (m.type) {
      case 'ready':
        ready = true; talkBtn.disabled = false; talkBtn.textContent = 'Hold to talk';
        $('model').textContent = 'Model: ' + m.model + (m.stub ? ' (demo data)' : '') + ' - session ends after ' + Math.round(m.max_session_s / 60) + ' min.';
        break;
      case 'turn': turn = m.turn; $('hud-turn').textContent = turn; break;
      case 'you': line('you', m.text); break;
      case 'agent': line('agent', m.text); break;
      case 'tool_call': chip(m.id, m.name + ' ' + JSON.stringify(m.args), 'pending'); break;
      case 'tool_result': {
        const r = m.result || {};
        toolMs += m.ms || 0; $('hud-tool').textContent = Math.round(toolMs);
        const cls = r.queued_id ? 'queued' : (r.ok ? 'ok' : 'fail');
        const tag = toolTag(m.name, r);
        chip(m.id, m.name + ' ' + JSON.stringify(m.args) + tag, cls);
        line('sys', m.name + tag + ' (' + Math.round(m.ms) + ' ms)');
        break;
      }
      case 'tool_cancelled': {
        const r = m.result || {};
        chip(m.id, 'cancelled - ' + (r.ok ? 'taken back' : (r.reason || 'could not take back')), r.ok ? 'fail' : 'queued');
        line('sys', 'Cancelled by barge-in: ' + (m.write_id || m.queued_id) + (r.ok ? ' taken back' : ' - ' + (r.reason || 'check dispatcher')));
        break;
      }
      case 'interrupted': stopPlayback(); line('sys', 'interrupted'); break;
      case 'unsaved_claim':                      // server guard: the voice said done, nothing was written
        chip('unsaved-' + m.turn, m.text, 'fail'); line('sys warn', m.text);
        $('hud-turn').textContent = m.turn + ' NOT saved'; console.warn('DropLoop turn ' + m.turn + ': ' + m.text);
        break;
      case 'turn_done': lastLine = { you: null, agent: null }; sendHud(); break;
      case 'notice': line('sys', m.text); break;
      case 'error': line('sys', 'Error: ' + m.text); break;
    }
  };
  ws.onclose = () => {
    ready = false; talking = false; pressed = false; micOff(); talkBtn.disabled = true; talkBtn.textContent = 'Session ended - tap to reconnect';
    talkBtn.disabled = false; talkBtn.onclick = () => location.reload();
  };
}

talkBtn.addEventListener('pointerdown', (e) => { e.preventDefault(); startTalk(); });
talkBtn.addEventListener('pointerup', endTalk);
talkBtn.addEventListener('pointercancel', endTalk);
talkBtn.addEventListener('pointerleave', endTalk);
document.addEventListener('keydown', (e) => { if (e.code === 'Space' && e.target.tagName !== 'INPUT' && !e.repeat) { e.preventDefault(); startTalk(); } });
document.addEventListener('keyup', (e) => { if (e.code === 'Space' && e.target.tagName !== 'INPUT') endTalk(); });
$('send').onclick = sendText;
$('text').addEventListener('keydown', (e) => { if (e.key === 'Enter') sendText(); });
window.addEventListener('pagehide', () => { micOff(); if (ws) ws.close(); });
connect();
