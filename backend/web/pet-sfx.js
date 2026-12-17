/* AIO 智诊大肥鱼萌系互动音效引擎（WebAudio 软萌合成 + 可选自定义 sounds/*.wav 热覆盖）。
 * 覆盖：摸头、Q弹戳脸、碰尾巴、连戳眩晕、拎起/落地、投喂吃播（脆脆/软糯）、算力金币、哄睡/醒来、待办与告警提示。
 */
(function () {
  "use strict";

  const CUSTOM_MAP = {
    pat_head: "click",
    pat_body: "click",
    pat_tail: "click",
    feed_crunch: "feed",
    feed_yum: "feed",
    coin: "coin",
    sleep: "sleep",
    alert: "alert"
  };

  class PetSfx {
    constructor(options) {
      const opts = options || {};
      this.getCtx = opts.getAudioContext || function () { return null; };
      this.isMuted = opts.isMuted || function () { return false; };
      this.enabled = localStorage.getItem("aio-pet-sfx") !== "0";
      this.volume = 0.85;
      this.customUrls = {};
      this.customCache = {};
    }

    setEnabled(flag) {
      this.enabled = Boolean(flag);
      localStorage.setItem("aio-pet-sfx", this.enabled ? "1" : "0");
    }

    setCustomSounds(map) {
      this.customUrls = map && typeof map === "object" ? Object.assign({}, map) : {};
    }

    _playCustomIfAny(name) {
      const alias = this.customUrls[name] ? name : CUSTOM_MAP[name];
      const url = alias ? this.customUrls[alias] : "";
      if (!url) return false;
      try {
        let base = this.customCache[url];
        if (!base) {
          base = new Audio(url);
          base.preload = "auto";
          this.customCache[url] = base;
        }
        const clone = base.cloneNode();
        clone.volume = Math.min(1, 0.72 * this.volume);
        clone.play().catch(() => {});
        return true;
      } catch (_) {
        return false;
      }
    }

    _tone(ctx, opts) {
      const now = ctx.currentTime + (opts.delay || 0);
      const dur = opts.duration || 0.14;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = opts.type || "sine";
      osc.frequency.setValueAtTime(opts.from, now);
      if (opts.mid != null && opts.midAt != null) {
        osc.frequency.exponentialRampToValueAtTime(Math.max(40, opts.mid), now + opts.midAt);
      }
      if (opts.to != null) {
        osc.frequency.exponentialRampToValueAtTime(Math.max(40, opts.to), now + dur);
      }
      const peak = (opts.gain || 0.08) * this.volume;
      gain.gain.setValueAtTime(0.0001, now);
      gain.gain.exponentialRampToValueAtTime(Math.max(0.0002, peak), now + Math.min(0.018, dur * 0.25));
      gain.gain.exponentialRampToValueAtTime(0.0001, now + dur);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + dur + 0.03);
    }

    _crunchPop(ctx, delay, centerHz, gainPeak) {
      const start = ctx.currentTime + (delay || 0);
      const sampleRate = ctx.sampleRate || 44100;
      const length = Math.max(1, Math.floor(sampleRate * 0.065));
      const buffer = ctx.createBuffer(1, length, sampleRate);
      const data = buffer.getChannelData(0);
      for (let i = 0; i < length; i += 1) {
        const env = Math.pow(1 - i / length, 2.2);
        data[i] = (Math.random() * 2 - 1) * env;
      }
      const src = ctx.createBufferSource();
      src.buffer = buffer;

      const filter = ctx.createBiquadFilter();
      filter.type = "bandpass";
      filter.frequency.setValueAtTime(centerHz || 2200, start);
      filter.Q.setValueAtTime(1.8, start);

      const gain = ctx.createGain();
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime((gainPeak || 0.095) * this.volume, start + 0.008);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.065);

      src.connect(filter);
      filter.connect(gain);
      gain.connect(ctx.destination);
      src.start(start);
      src.stop(start + 0.075);
    }

    play(name) {
      if (!this.enabled || this.isMuted()) return;
      if (this._playCustomIfAny(name)) return;
      const ctx = this.getCtx();
      if (!ctx) return;

      switch (name) {
        case "pat_head":
          /* 摸头：温暖轻快的三音风铃啵啵 */
          this._tone(ctx, { type: "sine", from: 784, to: 880, delay: 0, duration: 0.11, gain: 0.065 });
          this._tone(ctx, { type: "triangle", from: 988, to: 1175, delay: 0.065, duration: 0.15, gain: 0.055 });
          break;

        case "pat_body":
          /* 戳肚子：Q 弹果冻 boing */
          this._tone(ctx, { type: "sine", from: 380, mid: 820, midAt: 0.06, to: 560, delay: 0, duration: 0.16, gain: 0.085 });
          this._tone(ctx, { type: "triangle", from: 760, to: 1120, delay: 0.03, duration: 0.11, gain: 0.035 });
          break;

        case "pat_tail":
          /* 碰尾巴：傲娇小啾两连音 */
          this._tone(ctx, { type: "sine", from: 900, to: 620, delay: 0, duration: 0.09, gain: 0.07 });
          this._tone(ctx, { type: "triangle", from: 680, to: 1020, delay: 0.085, duration: 0.12, gain: 0.065 });
          break;

        case "pat_dizzy":
          /* 连戳眩晕：卡通小星星转圈下滑 */
          [988, 830, 698, 587, 659].forEach((hz, idx) => {
            this._tone(ctx, {
              type: "sine",
              from: hz,
              to: hz * 0.92,
              delay: idx * 0.065,
              duration: 0.1,
              gain: 0.058
            });
          });
          break;

        case "drag_pick":
          /* 拎起来悬空：轻快上滑咻声 */
          this._tone(ctx, { type: "sine", from: 430, to: 940, delay: 0, duration: 0.13, gain: 0.068 });
          break;

        case "drag_drop":
          /* 松手弹簧落地：软绵咚啵 */
          this._tone(ctx, { type: "sine", from: 340, mid: 175, midAt: 0.06, to: 270, delay: 0, duration: 0.15, gain: 0.08 });
          break;

        case "feed_crunch":
          /* 投喂脆零食/小鱼干/Token：两声咔嚓 + 开心星光和弦 */
          this._crunchPop(ctx, 0.0, 2400, 0.11);
          this._tone(ctx, { type: "sine", from: 520, to: 740, delay: 0.01, duration: 0.08, gain: 0.05 });
          this._crunchPop(ctx, 0.15, 2700, 0.1);
          this._tone(ctx, { type: "sine", from: 600, to: 880, delay: 0.16, duration: 0.09, gain: 0.05 });
          [1046.5, 1318.5, 1568].forEach((hz, i) => {
            this._tone(ctx, { type: "triangle", from: hz, to: hz * 1.01, delay: 0.3 + i * 0.06, duration: 0.22, gain: 0.045 });
          });
          break;

        case "feed_yum":
          /* 投喂大白饭/大闸蟹/火锅/冰淇淋：软萌啊呜两口 + 满足叮铃 */
          this._tone(ctx, { type: "sine", from: 460, mid: 720, midAt: 0.045, to: 520, delay: 0, duration: 0.11, gain: 0.072 });
          this._tone(ctx, { type: "sine", from: 520, mid: 820, midAt: 0.045, to: 620, delay: 0.14, duration: 0.11, gain: 0.072 });
          [880, 1108.7, 1318.5].forEach((hz, i) => {
            this._tone(ctx, { type: "sine", from: hz, to: hz, delay: 0.28 + i * 0.065, duration: 0.24, gain: 0.052 });
          });
          break;

        case "coin":
          /* 算力小金库：经典清脆双金币叮当 */
          this._tone(ctx, { type: "sine", from: 987.77, to: 987.77, delay: 0, duration: 0.09, gain: 0.07 });
          this._tone(ctx, { type: "triangle", from: 1318.51, to: 1318.51, delay: 0.075, duration: 0.34, gain: 0.072 });
          this._tone(ctx, { type: "sine", from: 2637, to: 2637, delay: 0.075, duration: 0.2, gain: 0.025 });
          break;

        case "sleep":
          /* 哄睡免打扰：轻柔晚安摇篮三音 */
          [659.25, 587.33, 523.25].forEach((hz, idx) => {
            this._tone(ctx, { type: "sine", from: hz, to: hz * 0.99, delay: idx * 0.14, duration: 0.36, gain: 0.048 });
          });
          break;

        case "wake":
          /* 醒来值班：明快上行小竖琴 */
          [523.25, 659.25, 783.99, 1046.5].forEach((hz, idx) => {
            this._tone(ctx, { type: "sine", from: hz, to: hz, delay: idx * 0.065, duration: 0.22, gain: 0.055 });
          });
          break;

        case "todo":
          /* 值守待办到点：清亮钢片琴提示 */
          [783.99, 1046.5, 1318.5].forEach((hz, idx) => {
            this._tone(ctx, { type: "triangle", from: hz, to: hz, delay: idx * 0.09, duration: 0.28, gain: 0.062 });
          });
          break;

        case "alert":
          /* 高危告警 / 惊醒：清晰柔和双连提醒 */
          [880, 1046.5, 880, 1046.5].forEach((hz, idx) => {
            this._tone(ctx, {
              type: "sine",
              from: hz,
              to: hz,
              delay: idx * 0.11 + (idx >= 2 ? 0.06 : 0),
              duration: 0.16,
              gain: 0.072
            });
          });
          break;

        case "done":
        default:
          /* 排查完成：轻盈欢快三音 */
          [659.25, 783.99, 1046.5].forEach((hz, idx) => {
            this._tone(ctx, { type: "sine", from: hz, to: hz, delay: idx * 0.085, duration: 0.28, gain: 0.06 });
          });
          break;
      }
    }
  }

  window.PetSfx = PetSfx;
})();
