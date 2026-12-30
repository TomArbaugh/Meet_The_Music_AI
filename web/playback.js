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

  // Called from the tap on ▶: a phone only lets sound start from a tap.
  _ensureContext() {
    // An iPhone treats sound made by a page as background noise and mutes it with the ring/silent switch, in every browser.
    // This says it is music the person asked for, like a song in a music app. Other browsers don't have it.
    if (navigator.audioSession) { try { navigator.audioSession.type = "playback"; } catch { /* sound still plays with the ringer on */ } }
    // After a call, or time in the background, an iPhone can leave the sound "interrupted" for good: start afresh.
    if (this.ctx && (this.ctx.state === "interrupted" || this.ctx.state === "closed")) {
      if (this.ctx.state !== "closed") this.ctx.close().catch(() => {});
      this.ctx = null;
    }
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

  // The inverse of swung(): where in the written music a swung time falls (used to find our place after a tempo or swing change).
  static unswung(q, ratio) {
    if (ratio <= 0.5) return q;
    const beat = Math.floor(q + 1e-9);
    const f = q - beat;
    return f < ratio ? beat + (f / ratio) * 0.5 : beat + 0.5 + ((f - ratio) / (1 - ratio)) * 0.5;
  }

  // One electric-piano note: sine carrier, sine modulator at 1:1, bright attack that mellows.
  // Returns what is needed to cancel it if it hasn't started yet.
  _note(midi, when, seconds, velocity, dest) {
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
    carrier.connect(amp).connect(dest);
    for (const osc of [carrier, mod]) { osc.start(when); osc.stop(end + 0.2); }
    return { when, oscs: [carrier, mod], amp };
  }

  // Schedule every event that starts at or after `resume` (written quarter-note time), so that `resume` sounds at `startAt`.
  // Uses the current this._opts, so calling it again after a tempo or swing change carries on from the same place.
  _schedule(resume, startAt) {
    const { bpm, chords, swing } = this._opts;
    const secPerQ = 60 / bpm;
    const from = this._from;
    const to = this._to;
    this._secPerQ = secPerQ;
    this._t0 = startAt - (Player.swung(resume, swing) - from) * secPerQ; // the moment the first bar would sound
    for (const [start, dur, midi, voice] of this._data.events) {
      if (start < resume - 1e-6 || start >= to - 1e-6) continue;
      const swingable = dur >= 0.5 - 1e-3; // shorter notes (sixteenths, triplets) stay as written
      const s = swingable ? Player.swung(start, swing) : start;
      const e = swingable ? Player.swung(Math.min(start + dur, to), swing) : Math.min(start + dur, to);
      const chord = voice === 1;
      // Chord notes are always scheduled and go through their own volume, so the chords box can switch them on and off at once.
      this._notes.push(this._note(midi, this._t0 + (s - from) * secPerQ, Math.max(e - s, 0) * secPerQ, chord ? 0.35 : 0.85, chord ? this.chordBus : this.bus));
    }
  }

  // Cancel every note that hasn't started sounding yet. Notes already sounding are left to ring out.
  _cancelUpcoming(now) {
    for (const n of this._notes) {
      if (n.when > now) {
        for (const o of n.oscs) { try { o.stop(0); } catch { /* already ended */ } }
        n.amp.disconnect();
      }
    }
    this._notes = this._notes.filter((n) => n.when <= now);
  }

  /**
   * Play measures [first, last] (inclusive, by measure number).
   * data: { measures: [{n, start, dur}], events: [[start, dur, midi, voice]] }, voice 1 = chord symbol.
   */
  play(data, first, last, { bpm = 90, chords = true, swing = 0.5, startFraction = 0 } = {}) {
    this.stop();
    const span = data.measures.filter((m) => m.n >= first && m.n <= last);
    if (!span.length) return false;
    this._ensureContext();
    if (this.ctx.state !== "running") this.ctx.resume().catch(() => logAction("sound_blocked", { state: this.ctx.state }));

    this._data = data;
    this._from = Math.min(...span.map((m) => m.start));
    this._to = Math.max(...span.map((m) => m.start + m.dur));
    this._opts = { bpm, chords, swing };
    this._notes = [];
    this.chordBus = this.ctx.createGain();
    this.chordBus.gain.value = chords ? 1 : 0;
    this.chordBus.connect(this.bus);
    // startFraction: begin part of the way through the range (0 to 1), as when the track bar was moved before pressing play
    const begin = this._from + Math.min(Math.max(startFraction, 0), 0.999) * (this._to - this._from);
    this._schedule(begin, this.ctx.currentTime + 0.12);

    this.playing = true;
    const tick = () => {
      if (!this.playing) return;
      const now = this.ctx.currentTime;
      const elapsedQ = (now - this._t0) / this._secPerQ + this._from;
      if (now - this._t0 >= (this._to - this._from) * this._secPerQ + 0.3) { this.stop(true); return; }
      const current = span.find((m) => elapsedQ >= m.start && elapsedQ < m.start + m.dur);
      const fraction = Math.min(Math.max((elapsedQ - this._from) / Math.max(this._to - this._from, 1e-6), 0), 1);
      if (current && this.onProgress) this.onProgress(current.n, fraction);
      this._raf = requestAnimationFrame(tick);
    };
    this._raf = requestAnimationFrame(tick);
    const inRange = data.events.filter((e) => e[0] >= this._from - 1e-6 && e[0] < this._to - 1e-6);
    logAction("play", { first, last, bpm, chords_on: chords, swing, start_fraction: startFraction, length_beats: this._to - this._from,
      notes: inRange.filter((e) => e[3] !== 1).length, chord_notes: inRange.filter((e) => e[3] === 1).length, scheduled: this._notes.length, sound: this.ctx.state });
    return true;
  }

  /**
   * Change tempo, chords or swing while a song is playing. The chords box takes effect at once; a new tempo or swing carries on
   * from the place the music has reached. Does nothing when nothing is playing (the next play reads the controls).
   */
  setOptions(next) {
    if (!this.playing) return;
    const was = this._opts;
    this._opts = { ...was, ...next };
    if (this._opts.chords !== was.chords) this.chordBus.gain.setTargetAtTime(this._opts.chords ? 1 : 0, this.ctx.currentTime, 0.02);
    logAction("play_options", { bpm: this._opts.bpm, chords_on: this._opts.chords, swing: this._opts.swing });
    if (this._opts.bpm === was.bpm && this._opts.swing === was.swing) return;
    const now = this.ctx.currentTime;
    const reached = Math.max((now - this._t0) / this._secPerQ + this._from, this._from);
    this._cancelUpcoming(now);
    this._schedule(Player.unswung(reached, was.swing), now + 0.04);
  }

  /** Jump to a place in the range being played (0 = its first bar, 1 = its end). Does nothing when nothing is playing. */
  seek(fraction) {
    if (!this.playing) return;
    const now = this.ctx.currentTime;
    const q = this._from + Math.min(Math.max(fraction, 0), 0.999) * (this._to - this._from);
    logAction("seek", { fraction });
    this._cancelUpcoming(now);
    this._schedule(q, now + 0.04);
  }

  stop(finished = false) {
    cancelAnimationFrame(this._raf);
    if (this.bus) {
      const old = this.bus;
      old.gain.setTargetAtTime(0, this.ctx.currentTime, 0.02); // quick fade, no click
      setTimeout(() => old.disconnect(), 200);
      this.bus = null;
    }
    this._notes = [];
    const was = this.playing;
    this.playing = false;
    if (was) logAction("play_ended", { finished });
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
