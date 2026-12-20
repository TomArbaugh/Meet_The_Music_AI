// Playback: a small FM electric piano (Rhodes-ish) on the Web Audio API.
// Plays the notes the server read from the photo; chord symbols can sound softly underneath.
// Times arrive in quarter notes; tempo turns them into seconds.
"use strict";

class Player {
  constructor() {
    this.ctx = null;
    this.bus = null;
    this.playing = false;
    this.onProgress = null; // (measureNumber) => void
    this.onEnd = null;
    this._raf = 0;
  }

  _ensureContext() {
    if (!this.ctx) {
      this.ctx = new (window.AudioContext || window.webkitAudioContext)();
      // Master chain: gentle compression plus a little slapback delay for room.
      this.comp = this.ctx.createDynamicsCompressor();
      this.comp.threshold.value = -18;
      this.comp.ratio.value = 3;
      const delay = this.ctx.createDelay(1);
      delay.delayTime.value = 0.18;
      const feedback = this.ctx.createGain();
      feedback.gain.value = 0.22;
      const wet = this.ctx.createGain();
      wet.gain.value = 0.18;
      delay.connect(feedback).connect(delay);
      delay.connect(wet).connect(this.comp);
      this.delaySend = delay;
      this.comp.connect(this.ctx.destination);
    }
    // A fresh bus per playback: stopping just disconnects it.
    this.bus = this.ctx.createGain();
    this.bus.gain.value = 0.9;
    this.bus.connect(this.comp);
    this.bus.connect(this.delaySend);
  }

  // Swing: an eighth-note offbeat (a time that falls exactly halfway through a beat) moves later,
  // to `ratio` of the way through the beat: 0.5 is straight, 0.667 is triplet swing. Starts and ends are
  // both moved, so an on-beat eighth gets longer and the offbeat eighth after it shorter. Times that
  // aren't on an eighth (sixteenths, triplets, quarters) stay where they were written.
  static swung(t, ratio) {
    if (ratio <= 0.5) return t;
    const beat = Math.floor(t + 1e-6);
    return Math.abs(t - beat - 0.5) < 1e-3 ? beat + ratio : t;
  }

  static midiToHz(m) { return 440 * Math.pow(2, (m - 69) / 12); }

  // One electric-piano note: sine carrier, sine modulator at 1:1, bright attack that mellows.
  _note(midi, when, seconds, velocity) {
    const ctx = this.ctx;
    const f = Player.midiToHz(midi);
    const carrier = ctx.createOscillator();
    const mod = ctx.createOscillator();
    const modGain = ctx.createGain();
    const amp = ctx.createGain();
    carrier.frequency.value = f;
    mod.frequency.value = f;
    modGain.gain.setValueAtTime(f * 2.6, when);
    modGain.gain.exponentialRampToValueAtTime(f * 0.4, when + 0.9);
    mod.connect(modGain).connect(carrier.frequency);

    const end = when + Math.max(seconds, 0.06);
    const peak = 0.22 * velocity;
    amp.gain.setValueAtTime(0.0001, when);
    amp.gain.exponentialRampToValueAtTime(peak, when + 0.006);
    amp.gain.exponentialRampToValueAtTime(peak * 0.45, when + 0.6);
    amp.gain.setValueAtTime(peak * 0.45, end);
    amp.gain.exponentialRampToValueAtTime(0.0001, end + 0.18);
    carrier.connect(amp).connect(this.bus);
    for (const osc of [carrier, mod]) { osc.start(when); osc.stop(end + 0.2); }
  }

  /**
   * Play measures [first, last] (inclusive, by measure number).
   * data: { measures: [{n, start, dur}], events: [[start, dur, midi, voice]] }, voice 1 = chord symbol.
   */
  play(data, first, last, { bpm = 90, chords = true, swing = 0.5 } = {}) {
    this.stop();
    const span = data.measures.filter((m) => m.n >= first && m.n <= last);
    if (!span.length) return false;
    this._ensureContext();
    if (this.ctx.state === "suspended") this.ctx.resume();

    const from = Math.min(...span.map((m) => m.start));
    const to = Math.max(...span.map((m) => m.start + m.dur));
    const secPerQ = 60 / bpm;
    const t0 = this.ctx.currentTime + 0.12;

    for (const [start, dur, midi, voice] of data.events) {
      if (start < from - 1e-6 || start >= to - 1e-6) continue;
      if (voice === 1 && !chords) continue;
      const swingable = dur >= 0.5 - 1e-3; // shorter notes (sixteenths, triplets) stay as written
      const s = swingable ? Player.swung(start, swing) : start;
      const e = swingable ? Player.swung(Math.min(start + dur, to), swing) : Math.min(start + dur, to);
      this._note(midi, t0 + (s - from) * secPerQ, Math.max(e - s, 0) * secPerQ, voice === 1 ? 0.35 : 0.85);
    }

    this.playing = true;
    const total = (to - from) * secPerQ;
    const tick = () => {
      if (!this.playing) return;
      const elapsedQ = (this.ctx.currentTime - t0) / secPerQ + from;
      if (this.ctx.currentTime - t0 >= total + 0.3) { this.stop(true); return; }
      const current = span.find((m) => elapsedQ >= m.start && elapsedQ < m.start + m.dur);
      if (current && this.onProgress) this.onProgress(current.n);
      this._raf = requestAnimationFrame(tick);
    };
    this._raf = requestAnimationFrame(tick);
    return true;
  }

  stop(finished = false) {
    cancelAnimationFrame(this._raf);
    if (this.bus) {
      const old = this.bus;
      old.gain.setTargetAtTime(0, this.ctx.currentTime, 0.02); // quick fade, no click
      setTimeout(() => old.disconnect(), 200);
      this.bus = null;
    }
    const was = this.playing;
    this.playing = false;
    if (was && this.onEnd) this.onEnd(finished);
  }
}

// Turn chat text like "play measure 5" or "play bars 9-12" into a range. Returns
// { first, last } (last may be null for "to the end"), "all" for the whole piece, or null.
function parsePlayCommand(text) {
  const t = text.trim().toLowerCase().replace(/[.!?]+$/, "").replace(/^(please|can you|could you|now)\s+/, "");
  if (/^(play|play it|play (the )?(whole )?(piece|song|tune|thing|chart)|play everything|play (it )?all|play from the (top|beginning))( again)?$/.test(t)) {
    return "all";
  }
  const unit = "(?:measures?|bars?|m\\.?)";
  const to = "(?:-|–|—|to|through|thru|until|and)";
  let m = t.match(new RegExp(`^play\\s+(?:from\\s+)?(?:the\\s+)?${unit}\\s*(\\d+)(?:\\s*${to}\\s*(?:${unit}\\s*)?(\\d+))?(?:\\s+again)?$`));
  if (m) return { first: +m[1], last: m[2] ? +m[2] : +m[1] };
  m = t.match(new RegExp(`^play\\s+(?:the\\s+)?(\\d+)(?:st|nd|rd|th)\\s+${unit}(?:\\s+again)?$`));
  if (m) return { first: +m[1], last: +m[1] };
  m = t.match(new RegExp(`^play\\s+(?:from\\s+)?${unit}\\s*(\\d+)\\s+(?:to|until)\\s+the\\s+end$`));
  if (m) return { first: +m[1], last: null };
  return null;
}
