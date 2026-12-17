/* AIO 智诊实况对话式值守桌面逻辑。
 * - 角色动作与自主玩耍完全由独立层 pet-runtime.js / pet-play.js 驱动，后期换公司原创角色不改业务代码。
 * - 全部业务数据直连真实后端：/api/patrol/status、/api/platform/*、/api/cases/{id}/events、/api/desk/chat。
 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const els = {
    browserTip: $("browserTip"),
    dutyButton: $("dutyButton"),
    dutyDot: $("dutyDot"),
    dutyLabel: $("dutyLabel"),
    lastPatrol: $("lastPatrol"),
    nextPatrol: $("nextPatrol"),
    envLabel: $("envLabel"),
    envButton: $("envButton"),
    muteButton: $("muteButton"),
    muteLabel: $("muteLabel"),
    soundIcon: $("soundIcon"),
    petMoodBtn: $("petMoodBtn"),
    petMoodDot: $("petMoodDot"),
    petMoodLabel: $("petMoodLabel"),
    avatarButton: $("avatarButton"),
    alertCard: $("alertCard"),
    cardStatusDot: $("cardStatusDot"),
    cardStatusText: $("cardStatusText"),
    cardStatusTime: $("cardStatusTime"),
    cardSourceChip: $("cardSourceChip"),
    cardTitle: $("cardTitle"),
    riskPill: $("riskPill"),
    cardRootLabel: $("cardRootLabel"),
    cardRoot: $("cardRoot"),
    notifyRow: $("notifyRow"),
    notifyIcon: $("notifyIcon"),
    notifyText: $("notifyText"),
    notifyDetail: $("notifyDetail"),
    evidenceButton: $("evidenceButton"),
    logsButton: $("logsButton"),
    quickRow: $("quickRow"),
    composer: $("composer"),
    chatInput: $("chatInput"),
    micButton: $("micButton"),
    sendButton: $("sendButton"),
    footnoteSummary: $("footnoteSummary"),
    contextLabel: $("contextLabel"),
    petLayer: $("petLayer"),
    petAnchor: $("petAnchor"),
    petStage: $("petStage"),
    petVideoA: $("petVideoA"),
    petVideoB: $("petVideoB"),
    petHit: $("petHit"),
    petBubble: $("petBubble"),
    petBubbleText: $("petBubbleText"),
    petDebugPanel: $("petDebugPanel"),
    petDebugAction: $("petDebugAction"),
    petDebugPos: $("petDebugPos"),
    petDebugPaused: $("petDebugPaused"),
    petDebugActions: $("petDebugActions"),
    overlay: $("overlay"),
    overlayScrim: $("overlayScrim"),
    overlayPanel: $("overlayPanel"),
    overlayKicker: $("overlayKicker"),
    overlayTitle: $("overlayTitle"),
    overlaySubtitle: $("overlaySubtitle"),
    overlayClose: $("overlayClose"),
    overlayBody: $("overlayBody"),
    petContextMenu: $("petContextMenu"),
    toastStack: $("toastStack"),
    studioViewport: $("studioViewport"),
    studioStage: $("studioStage"),
    studioBgImg: $("studioBgImg"),
    studioSceneVideo: $("studioSceneVideo"),
    studioSceneImg: $("studioSceneImg"),
    studioPropsLayer: $("studioPropsLayer"),
    bubbleCanvas: $("bubbleCanvas"),
    studioCornerPill: $("studioCornerPill"),
    cornerDot: $("cornerDot"),
    cornerText: $("cornerText")
  };

  const SOUND_ON_SVG =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
    '<path d="M4 10v4h3l4 3V7L7 10H4z"/><path d="M15.5 9.2a4 4 0 0 1 0 5.6"/><path d="M18 6.7a7.4 7.4 0 0 1 0 10.6"/></svg>';
  const SOUND_OFF_SVG =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
    '<path d="M4 10v4h3l4 3V7L7 10H4z"/><path d="M16 10l4 4M20 10l-4 4"/></svg>';

  const DEBUG = new URLSearchParams(window.location.search).get("pet-debug") === "1";
  const POLL_INTERVAL_MS = 15000;
  /* 声音与音效方案暂不开放：强制静音，鱼鱼仅以聊天气泡互动。 */
  const AUDIO_ENABLED = false;

  const state = {
    ready: false,
    role: localStorage.getItem("aio-studio-role") === "biz" ? "biz" : "dev",
    status: null,
    overview: null,
    settings: null,
    datasources: null,
    selectedSignature: "",
    activeEvent: null,
    activeCaseId: "",
    activeCaseTitle: "",
    activeCaseService: "",
    activeCaseSource: "patrol", // patrol | manual
    cardState: "idle", // idle | running | done | failed | awaiting
    muted: !AUDIO_ENABLED || localStorage.getItem("aio-pet-muted") === "1",
    voiceArmed: false,
    audioContext: null,
    speakToken: 0,
    speakAbort: null,
    speakAudio: null,
    speakUrl: "",
    busy: false,
    overlayOpen: false,
    activityLockUntil: 0,
    sse: null,
    sseCaseId: "",
    pollTimer: null,
    proactiveTimer: null,
    lastPatrolRunAt: "",
    lastUrgentSignature: "",
    lastUserActivityAt: Date.now(),
    lastProactiveAt: Date.now(),
    companion: {
      state: {
        mood: 88,
        energy: 90,
        satiety: 82,
        sleeping: false,
        mood_label: "鱼鱼值守中",
        status_tone: "happy",
        proactive_mode: "normal",
        dingtalk_persona: false,
        voice_preset: "loli_xiaoyi"
      },
      situation: null,
      food_menu: [],
      voice_presets: [],
      todos: [],
      notes: [],
      diaries: [],
      recent_chats: []
    },
    context: {
      signature: "",
      case_id: "",
      title: "",
      service: "",
      source: "live"
    }
  };

  let pet = null;
  let player = null;
  let studio = null;
  let sfx = null;
  let recognition = null;

  function updateCornerStatus(overrideText, tone) {
    if (!els.cornerText || !els.cornerDot) return;
    const roleLabel = state.role === "biz" ? "业务问答" : "值守中";
    const curSt = state.companion && state.companion.state;
    let label = overrideText || "";
    let dotClass = "corner-dot";
    if (!label) {
      if (state.cardState === "running") {
        label = "大肥鱼工作室 · 电脑前排查中";
        dotClass += " is-alert";
      } else if (curSt && curSt.sleeping) {
        label = "大肥鱼工作室 · 休眠免打扰";
        dotClass += " is-sleep";
      } else if (state.role === "biz") {
        label = "大肥鱼工作室 · " + roleLabel;
      } else {
        const urgent = (state.companion && state.companion.situation && state.companion.situation.urgent_count) || 0;
        label = urgent > 0 ? ("大肥鱼工作室 · " + urgent + " 条待看") : ("大肥鱼工作室 · " + roleLabel);
        if (urgent > 0) dotClass += " is-alert";
      }
    } else if (tone === "alert") {
      dotClass += " is-alert";
    } else if (tone === "sleep") {
      dotClass += " is-sleep";
    }
    els.cornerText.textContent = label;
    els.cornerDot.className = dotClass;
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatNumber(value) {
    return Number(value || 0).toLocaleString("zh-CN");
  }

  function formatShortTime(isoText) {
    if (!isoText) return "—";
    const m = /(\d{2}:\d{2})/.exec(String(isoText));
    return m ? m[1] : String(isoText).slice(0, 16);
  }

  function formatDateTime(isoText) {
    if (!isoText) return "—";
    return String(isoText).replace("T", " ").replace(/\+\d{2}:\d{2}$/, "").slice(0, 16);
  }

  async function apiJSON(url, options) {
    const resp = await fetch(url, options);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || data.error || "请求失败 (" + resp.status + ")");
    }
    return data;
  }

  function toast(message, timeout) {
    if (!message) return;
    const node = document.createElement("div");
    node.className = "toast";
    node.textContent = message;
    els.toastStack.appendChild(node);
    const ms = timeout || 3400;
    setTimeout(() => {
      node.classList.add("is-out");
      setTimeout(() => node.remove(), 260);
    }, ms);
  }

  /* ---------------- 声音与语音 ---------------- */

  function ensureAudio() {
    if (!AUDIO_ENABLED || state.muted) return null;
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return null;
    if (!state.audioContext) {
      try {
        state.audioContext = new Ctx();
      } catch (_) {
        return null;
      }
    }
    if (state.audioContext.state === "suspended") {
      state.audioContext.resume().catch(() => {});
    }
    return state.audioContext;
  }

  function chime(kind) {
    if (!AUDIO_ENABLED || state.muted) return;
    if (sfx) {
      sfx.play(kind || "done");
      return;
    }
    const ctx = ensureAudio();
    if (!ctx) return;
    const now = ctx.currentTime;
    const notes = kind === "done" ? [783.99, 1046.5] : [659.25, 880];
    notes.forEach((freq, index) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      const start = now + index * 0.1;
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(0.065, start + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.42);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(start);
      osc.stop(start + 0.46);
    });
  }

  function playSfx(name) {
    if (!AUDIO_ENABLED || state.muted) return;
    if (sfx) sfx.play(name);
  }

  function armVoice() {
    if (!AUDIO_ENABLED) return;
    state.voiceArmed = true;
    ensureAudio();
  }

  function stopSpeaking() {
    state.speakToken += 1;
    if (state.speakAbort) {
      try {
        state.speakAbort.abort();
      } catch (_) {}
      state.speakAbort = null;
    }
    if (state.speakAudio) {
      try {
        state.speakAudio.pause();
        state.speakAudio.src = "";
      } catch (_) {}
      state.speakAudio = null;
    }
    if (state.speakUrl) {
      try {
        URL.revokeObjectURL(state.speakUrl);
      } catch (_) {}
      state.speakUrl = "";
    }
    if ("speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch (_) {}
    }
  }

  function speakFallbackBrowser(cleanText) {
    if (!("speechSynthesis" in window) || !cleanText) return;
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(cleanText);
      utter.lang = "zh-CN";
      const voices = window.speechSynthesis.getVoices ? window.speechSynthesis.getVoices() : [];
      const preferred = voices.find((v) =>
        /zh|cmn/i.test(v.lang || "") &&
        /Xiaoyi|Xiaoxiao|Meijia|Mei-Jia|Tingting|Google\s*普通话|Yating|Hanhan/i.test(v.name || "") &&
        !/Eddy|Reed|Rocko|Grandpa|Grandma|Flo|Sandy|Shelley/i.test(v.name || "")
      );
      if (preferred) utter.voice = preferred;
      utter.rate = 1.12;
      utter.pitch = 1.42;
      utter.volume = 0.9;
      window.speechSynthesis.speak(utter);
    } catch (_) {}
  }

  function speak(text, overridePreset) {
    if (!AUDIO_ENABLED || state.muted || !state.voiceArmed || !text) return;
    const clean = String(text)
      .replace(/[「」『』【】\[\]<>《》*#@_]+/g, "")
      .replace(/[。！？!?…～~]+/g, "，")
      .trim()
      .slice(0, 96);
    if (!clean) return;

    stopSpeaking();
    const token = state.speakToken;
    const preset = overridePreset || (state.companion && state.companion.state && state.companion.state.voice_preset) || "loli_xiaoyi";
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    state.speakAbort = ctrl;

    const url =
      "/api/pet/companion/tts?text=" +
      encodeURIComponent(clean) +
      "&preset=" +
      encodeURIComponent(preset);

    fetch(url, ctrl ? { signal: ctrl.signal } : undefined)
      .then((resp) => {
        if (!resp.ok) throw new Error("TTS " + resp.status);
        return resp.blob();
      })
      .then((blob) => {
        if (token !== state.speakToken || state.muted) return;
        const objUrl = URL.createObjectURL(blob);
        const audio = new Audio(objUrl);
        audio.volume = 0.92;
        state.speakAudio = audio;
        state.speakUrl = objUrl;
        audio.onended = () => {
          if (state.speakUrl === objUrl) {
            URL.revokeObjectURL(objUrl);
            state.speakUrl = "";
            state.speakAudio = null;
          }
        };
        audio.onerror = () => {
          if (state.speakUrl === objUrl) {
            URL.revokeObjectURL(objUrl);
            state.speakUrl = "";
            state.speakAudio = null;
          }
        };
        return audio.play();
      })
      .catch((err) => {
        if (err && err.name === "AbortError") return;
        if (token !== state.speakToken || state.muted) return;
        speakFallbackBrowser(clean);
      });
  }

  function applyMuteUi() {
    if (!AUDIO_ENABLED) state.muted = true;
    if (els.muteButton) {
      els.muteButton.hidden = !AUDIO_ENABLED;
      els.muteButton.setAttribute("aria-pressed", state.muted ? "true" : "false");
    }
    if (els.muteLabel) els.muteLabel.textContent = state.muted ? "已静音" : "静音";
    if (els.soundIcon) els.soundIcon.innerHTML = state.muted ? SOUND_OFF_SVG : SOUND_ON_SVG;
    if (AUDIO_ENABLED) {
      localStorage.setItem("aio-pet-muted", state.muted ? "1" : "0");
    }
    if (state.muted) {
      stopSpeaking();
    }
  }

  function toggleMute(force) {
    if (!AUDIO_ENABLED) {
      state.muted = true;
      applyMuteUi();
      toast("声音与音效暂未开放，当前仅展示聊天气泡");
      return;
    }
    state.muted = typeof force === "boolean" ? force : !state.muted;
    applyMuteUi();
    if (state.muted) {
      toast("已静音：提示音和语音播报同时关闭");
    } else {
      armVoice();
      chime("done");
      speak("语音已开启。");
      toast("已开启提示音和语音播报");
    }
  }

  /* ---------------- 角色业务反应（排查时坐回右侧电脑椅，日常回到中央地毯） ---------------- */

  function movePetToStudioAnchor(zoneName, moveAnim, endAnim, reason) {
    if (!pet || !studio) return Promise.resolve();
    const anchor = studio.getAnchorPoint(zoneName);
    const hitRect = els.petHit ? els.petHit.getBoundingClientRect() : { width: 220, height: 280 };
    const targetX = Math.round(anchor.x - (hitRect.width || 220) * 0.5);
    const targetY = Math.round(anchor.y - (hitRect.height || 280) * 0.58);
    const walkName = moveAnim || "walk";
    return pet
      .play(walkName, { reason: reason || "business" })
      .then((started) => {
        if (!started) return null;
        const leadIn = pet.leadInOf(walkName) - pet.currentTime * 1000;
        const wait = leadIn > 0 ? new Promise((resolve) => setTimeout(resolve, leadIn)) : Promise.resolve();
        return wait.then(() => pet.moveToAtSpeed(targetX, targetY, pet.speedOf(walkName)));
      })
      .then(() => {
        if (endAnim) pet.play(endAnim, { reason: reason || "business" });
      })
      .catch(() => {
        if (endAnim) pet.play(endAnim, { reason: reason || "business" });
      });
  }

  function petStartInvestigating(bubbleText, opts) {
    if (!pet) return;
    const options = opts || {};
    state.activityLockUntil = Date.now() + 3000;
    if (player) player.hold("business");
    if (bubbleText) {
      pet.say(bubbleText, 8500);
      speak(bubbleText);
    }
    chime("alert");
    updateCornerStatus("大肥鱼工作室 · 电脑前排查中", "alert");

    if (studio) {
      if (options.focusProp) studio.pulseProp(options.focusProp, 6500);
      const hasCodingClip = studio.setScene("coding", { puff: true });
      if (hasCodingClip) return;
      movePetToStudioAnchor("desk", "trot", "coding", "business").then(() => {
        if (state.cardState === "running") {
          pet.play("coding", { reason: "business" });
        } else if (player) {
          player.release("business");
        }
      });
      return;
    }

    pet.play("walk", { reason: "business" }).then((started) => {
      if (!started) return null;
      const leadIn = pet.leadInOf("walk") - pet.currentTime * 1000;
      const wait = leadIn > 0 ? new Promise((resolve) => setTimeout(resolve, leadIn)) : Promise.resolve();
      return wait.then(() => pet.moveToAtSpeed(250, undefined, pet.speedOf("walk")));
    }).then(() => {
      if (state.cardState === "running") {
        pet.play("think", { reason: "business" });
      } else if (player) {
        player.release("business");
      }
    });
  }

  function petCompleteInvestigating(bubbleText) {
    if (!pet) return;
    state.activityLockUntil = Date.now() + 5000;
    if (player) player.hold("business");
    if (bubbleText) {
      pet.say(bubbleText, 12000);
      speak(bubbleText);
    }
    chime("done");
    if (studio) {
      studio.setScene("room", { puff: true });
      movePetToStudioAnchor("rug", "walk", "celebrate", "business");
    } else {
      pet.playOnce("celebrate", { reason: "business" });
      pet.moveTo(180, 1400).catch(() => {});
    }
    setTimeout(() => {
      if (state.cardState !== "running") pet.play("idle", { reason: "business" });
      if (player) player.release("business");
      updateCornerStatus();
    }, 3400);
  }

  /* ---------------- 主卡片渲染 ---------------- */

  function riskPillClass(riskLabel, running) {
    if (running) return "is-pending";
    if (riskLabel === "高风险" || riskLabel === "紧急") return "is-high";
    if (riskLabel === "中风险" || riskLabel === "严重") return "is-medium";
    if (riskLabel === "低风险" || riskLabel === "平稳") return "is-low";
    return "is-pending";
  }

  function renderMainCard(card, animate) {
    const running = card.state === "running";
    state.cardState = card.state || "idle";
    updateCornerStatus();
    if (!els.alertCard) return;
    els.alertCard.classList.toggle("is-running", running);
    if (els.cardStatusText) els.cardStatusText.textContent = card.statusText || (running ? "AI 排查中" : "AI 排查完成");
    if (els.cardStatusTime) els.cardStatusTime.textContent = card.timeText || "—";
    if (els.cardSourceChip) {
      if (card.sourceChip) {
        els.cardSourceChip.hidden = false;
        els.cardSourceChip.textContent = card.sourceChip;
        els.cardSourceChip.title = card.sourceTitle || card.sourceChip;
      } else {
        els.cardSourceChip.hidden = true;
      }
    }

    if (els.cardTitle) els.cardTitle.textContent = card.title || "暂无活跃告警";
    if (els.riskPill) {
      els.riskPill.textContent = card.riskLabel || (running ? "评估中" : "待评估");
      els.riskPill.classList.remove("is-high", "is-medium", "is-low", "is-pending");
      els.riskPill.classList.add(riskPillClass(card.riskLabel, running));
    }

    if (els.cardRootLabel) els.cardRootLabel.textContent = card.rootLabel || (running ? "实时排查进度" : "排查结论 / 疑似根因");
    if (els.cardRoot) els.cardRoot.textContent = card.rootText || "—";

    if (els.notifyText) els.notifyText.textContent = card.metaPrimary || "";
    if (els.notifyDetail) els.notifyDetail.textContent = card.metaSecondary || "";
    const metaPending = Boolean(card.metaPending);
    if (els.notifyRow) els.notifyRow.classList.toggle("is-pending", metaPending);
    if (els.notifyIcon) {
      els.notifyIcon.classList.toggle("is-pending", metaPending);
      els.notifyIcon.innerHTML = metaPending
        ? '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="10" cy="10" r="7"/><path d="M10 6.5V10l2.4 1.5"/></svg>'
        : '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="10" cy="10" r="7.2"/><path d="M6.6 10.2l2.2 2.2 4.6-4.7"/></svg>';
    }

    if (els.evidenceButton) {
      els.evidenceButton.disabled = !card.canOpenEvidence;
      els.evidenceButton.textContent = card.evidenceBtnText || "查看排查证据";
    }
    if (els.logsButton) els.logsButton.disabled = !card.canOpenLogs;

    if (animate || !els.alertCard.classList.contains("is-in")) {
      els.alertCard.classList.remove("is-in");
      requestAnimationFrame(() => {
        els.alertCard.classList.add("is-in");
        els.alertCard.setAttribute("aria-hidden", "false");
      });
    }
  }

  function eventToCard(ev) {
    if (!ev) {
      const nextText = state.status && state.status.next_run_at ? formatShortTime(state.status.next_run_at) : "整点";
      return {
        state: "idle",
        statusText: "线上平稳",
        timeText: state.status && state.status.last_run_at ? formatShortTime(state.status.last_run_at) : "—",
        sourceChip: "4h 值守",
        title: "近 24 小时暂无待处理告警",
        riskLabel: "平稳",
        rootLabel: "值守状态",
        rootText: "已覆盖 8 个后端服务与 6 条只读对账规则，下次整点巡检：" + nextText + "。",
        metaPrimary: "可在下方输入框随时提问或立即巡检",
        metaSecondary: "",
        metaPending: false,
        canOpenEvidence: false,
        canOpenLogs: true
      };
    }

    const stage = ev.ai_stage || "none";
    const running = stage === "running";
    const awaiting = stage === "awaiting_user";
    const failed = stage === "failed";
    const concluded = stage === "concluded";

    let statusText = ev.ai_status_label || "待深度排查";
    if (running) statusText = "AI 排查中";
    else if (concluded) statusText = "AI 排查完成";
    else if (awaiting) statusText = "等待补充信息";
    else if (failed) statusText = "排查失败 / 需介入";

    const serviceTag = ev.kind === "rule" ? "SQL 对账" : (ev.service || "线上日志");
    const rootText = running
      ? "正在联合线上分支代码、生产只读库与 Kibana 日志取证…"
      : (ev.one_line_conclusion || ev.ai_reason || ev.sample || "巡检已归并该告警，点击「查看排查证据」可发起深度排查。");

    let metaPrimary = ev.notify_status || "通知未配置";
    let metaSecondary = ev.notify_recipient || (ev.case_id ? ("案卷 " + ev.case_id) : ("累计 " + formatNumber(ev.count) + " 条"));
    if (ev.notify_status === "未配置渠道" && ev.case_id) {
      metaPrimary = "案卷 " + ev.case_id;
      metaSecondary = ev.count ? ("本轮 " + formatNumber(ev.count) + " 条 · " + (ev.level || "")) : (ev.level || "");
    }

    return {
      state: running ? "running" : (failed ? "failed" : (awaiting ? "awaiting" : "done")),
      statusText,
      timeText: formatShortTime(ev.last_seen || ev.conclusion_generated_at),
      sourceChip: serviceTag,
      sourceTitle: "服务：" + (ev.service || "—") + " · 级别：" + (ev.level || "—"),
      title: ev.display_title || ev.title || ev.signature,
      riskLabel: ev.risk_level || (running ? "评估中" : (ev.level || "待评估")),
      rootLabel: running ? "实时排查进度" : "AI 结论 / 疑似根因",
      rootText,
      metaPrimary,
      metaSecondary,
      metaPending: running || awaiting || failed,
      canOpenEvidence: true,
      evidenceBtnText: ev.case_id ? "查看排查证据" : "查看详情 / 深度排查",
      canOpenLogs: true
    };
  }

  function updateContext(ctx) {
    state.context = Object.assign(
      { signature: "", case_id: "", title: "", service: "", role: state.role, source: "live" },
      ctx || {},
      { role: (ctx && ctx.role) || state.role }
    );
    if (els.contextLabel) {
      els.contextLabel.textContent = state.context.title
        ? "当前聚焦：" + state.context.title
        : "当前聚焦：等待指令或下轮整点巡检";
    }
  }

  function pickDefaultEvent(overview) {
    const events = (overview && overview.events) || [];
    if (!events.length) return null;
    if (state.selectedSignature) {
      const pinned = events.find((e) => e.signature === state.selectedSignature);
      if (pinned) return pinned;
    }
    const running = events.find((e) => e.ai_stage === "running");
    if (running) return running;
    const concludedHigh = events.find(
      (e) => e.ai_stage === "concluded" && (e.risk_level === "高风险" || e.level === "紧急" || e.level === "严重")
    );
    if (concludedHigh) return concludedHigh;
    const concludedAny = events.find((e) => e.ai_stage === "concluded");
    if (concludedAny) return concludedAny;
    return events[0];
  }

  function focusEvent(ev, options) {
    const opts = options || {};
    state.activeEvent = ev;
    state.activeCaseSource = "patrol";
    if (ev) {
      state.selectedSignature = ev.signature || "";
      state.activeCaseId = ev.case_id || "";
      state.activeCaseTitle = ev.display_title || ev.title || "";
      state.activeCaseService = ev.service || "";
      updateContext({
        signature: ev.signature || "",
        case_id: ev.case_id || "",
        title: state.activeCaseTitle,
        service: state.activeCaseService,
        source: "live"
      });
    } else {
      state.selectedSignature = "";
      state.activeCaseId = "";
      state.activeCaseTitle = "";
      state.activeCaseService = "";
      updateContext({ signature: "", case_id: "", title: "", service: "", source: "live" });
    }
    renderMainCard(eventToCard(ev), Boolean(opts.animate));

    if (ev && ev.ai_stage === "running" && ev.case_id) {
      subscribeCase(ev.case_id, state.activeCaseTitle, state.activeCaseService, ev.signature);
    } else if (!ev || ev.ai_stage !== "running") {
      if (state.sse && state.activeCaseSource === "patrol") {
        stopSse();
      }
    }
  }

  /* ---------------- 真实案卷 SSE 实时跟进 ---------------- */

  function stopSse() {
    if (state.sse) {
      try {
        state.sse.close();
      } catch (_) {}
      state.sse = null;
      state.sseCaseId = "";
    }
  }

  function subscribeCase(caseId, title, service, signature) {
    if (!caseId) return;
    if (state.sse && state.sseCaseId === caseId) return;
    stopSse();
    state.sseCaseId = caseId;
    state.activeCaseId = caseId;
    if (title) state.activeCaseTitle = title;
    if (service) state.activeCaseService = service;

    renderMainCard(
      {
        state: "running",
        statusText: "AI 排查中",
        timeText: formatShortTime(new Date().toTimeString()),
        sourceChip: service || (signature ? "自动值守" : "人工提问"),
        title: title || ("案卷 " + caseId),
        riskLabel: "排查中",
        rootLabel: "实时排查进度",
        rootText: "已启动多 Agent 排查，正在分诊与同步线上代码…",
        metaPrimary: "案卷 " + caseId,
        metaSecondary: "实时流已连接",
        metaPending: true,
        canOpenEvidence: true,
        evidenceBtnText: "查看实时进度",
        canOpenLogs: true
      },
      true
    );
    petStartInvestigating((title || "新问题") + "，我去查日志、代码和数据库。");

    const es = new EventSource("/api/cases/" + encodeURIComponent(caseId) + "/events");
    state.sse = es;

    es.onmessage = (evt) => {
      if (!evt.data) return;
      let payload;
      try {
        payload = JSON.parse(evt.data);
      } catch (_) {
        return;
      }
      const type = payload.type || "";
      const data = payload.data || payload;

      if (type === "repo_sync") {
        const msg = data.ok
          ? "已同步 " + (data.repo || "") + " 线上分支 " + (data.branch || "") + "@" + (data.commit_short || "")
          : "线上代码同步跳过：" + (data.error || "");
        if (els.cardRoot) els.cardRoot.textContent = msg;
        if (studio) studio.pulseProp("gitlab", 5000);
        pet.play("coding", { reason: "business" });
        pet.say(
          data.ok
            ? ("正在翻 " + (data.repo || "线上") + " 最新分支代码（" + (data.commit_short || "HEAD") + "）…")
            : msg,
          5500
        );
      } else if (type === "stage") {
        const stTitle = data.title || data.stage || "排查";
        const stText = data.status === "started" ? ("正在执行「" + stTitle + "」…") : ("已完成「" + stTitle + "」");
        if (els.cardStatusText) els.cardStatusText.textContent = "AI 排查中 · " + stTitle;
        if (els.cardRoot) els.cardRoot.textContent = stText;
        if (data.status === "started") {
          const stLower = String(stTitle);
          const stageAnim = /归档|汇总|报告|结论/.test(stLower)
            ? "tidy"
            : (/分诊|推理|根因/.test(stLower) ? "deep-think" : "coding");
          pet.play(stageAnim, { reason: "business" });
        }
      } else if (type === "tool_call") {
        const toolMeta = {
          query_logs: { label: "查询 Kibana 线上日志", anim: "busy", line: "去 Kibana 捞一下线上日志，看看哪行报错…" },
          db_query: { label: "查询生产只读数据库", anim: "busy", line: "正在只读核对生产库真实数据…" },
          db_tables: { label: "核对业务库表清单", anim: "note-taking", line: "先翻翻业务库有哪些表对得上…" },
          db_desc: { label: "核对业务表结构", anim: "note-taking", line: "核对一下表字段定义…" },
          search_code: { label: "检索线上分支代码镜像", anim: "coding", line: "在线上代码库里搜关键逻辑藏哪儿了…" },
          read_file: { label: "精读线上源码", anim: "coding", line: "找到可疑源码文件，仔细读一遍…" },
          search_cases: { label: "检索历史排查案卷", anim: "deep-think", line: "翻翻以前有没有查过同款老毛病…" },
          search_knowledge: { label: "检索智诊知识库", anim: "note-taking", line: "查查智诊知识库小本本里的经验…" }
        };
        const meta = toolMeta[data.tool] || {
          label: "调用工具 " + (data.tool || ""),
          anim: "busy",
          line: "正在取证：" + (data.tool || "") + "…"
        };
        if (els.cardRoot) els.cardRoot.textContent = "取证中：" + meta.label + "…";
        if (studio) {
          const argSvc = (data.args && (data.args.service || data.args.repo)) || state.activeCaseService;
          studio.pulseTool(data.tool, argSvc);
        }
        pet.play(meta.anim, { reason: "business" });
        pet.say(meta.line, 4800);
      } else if (type === "verdicts" && data.conclusion) {
        if (els.cardRoot) els.cardRoot.textContent = data.conclusion;
        pet.play("tidy", { reason: "business" });
        pet.say("证据链对上了，正在帮你整理归档。", 5200);
      } else if (type === "question") {
        const qs = data.questions || [];
        const firstQ = qs[0] || "请补充更多排查线索";
        renderMainCard(
          {
            state: "awaiting",
            statusText: "等待补充信息",
            timeText: formatShortTime(new Date().toTimeString()),
            sourceChip: service || "人工提问",
            title: title || ("案卷 " + caseId),
            riskLabel: "待补充",
            rootLabel: "需要你补充",
            rootText: firstQ,
            metaPrimary: "案卷 " + caseId,
            metaSecondary: "直接在下方输入框回复即可继续",
            metaPending: true,
            canOpenEvidence: true,
            canOpenLogs: true
          },
          true
        );
        pet.play("pace", { reason: "business" });
        pet.say("查到一半缺个线索：" + firstQ, 12000);
        speak("查到一半缺个线索，请在下方补充。");
        setTimeout(() => {
          if (player) player.release("business");
        }, 3800);
      } else if (type === "done") {
        stopSse();
        onCaseFinished(caseId, signature, title, service);
      } else if (type === "error") {
        const errMsg = data.message || "排查过程出现异常";
        if (els.cardStatusText) els.cardStatusText.textContent = "排查异常";
        if (els.cardRoot) els.cardRoot.textContent = errMsg;
        state.cardState = "failed";
        if (studio) studio.setScene("room", { puff: true });
        updateCornerStatus();
        pet.play("sigh", { reason: "business" });
        pet.say("排查遇到阻碍：" + String(errMsg).slice(0, 32), 8000);
        setTimeout(() => {
          if (player) player.release("business");
        }, 3600);
      }
    };

    es.onerror = () => {
      // 容忍短断线，同时查一次最终状态避免僵尸 SSE
      apiJSON("/api/cases/" + encodeURIComponent(caseId))
        .then((snap) => {
          if (snap.status === "done" || snap.status === "error") {
            stopSse();
            onCaseFinished(caseId, signature, title, service);
          }
        })
        .catch(() => {});
    };
  }

  async function onCaseFinished(caseId, signature, title, service) {
    try {
      const snap = await apiJSON("/api/cases/" + encodeURIComponent(caseId));
      const concl = snap.conclusion || snap.report_title || "排查已完成，点击查看完整证据。";
      const risk = (snap.risk_assessment && snap.risk_assessment.level) || (snap.status === "error" ? "排查失败" : "已出结论");

      if (signature) {
        await refreshLive(true);
      } else {
        state.activeCaseSource = "manual";
        state.activeCaseId = caseId;
        updateContext({
          signature: "",
          case_id: caseId,
          title: snap.report_title || title || ("案卷 " + caseId),
          service: (snap.plan && snap.plan.clues && snap.plan.clues.service) || service || "人工提问",
          source: "live"
        });
        renderMainCard(
          {
            state: snap.status === "error" ? "failed" : "done",
            statusText: snap.status === "error" ? "排查失败" : "AI 排查完成",
            timeText: formatShortTime(new Date().toTimeString()),
            sourceChip: "人工提问",
            title: snap.report_title || title || ("案卷 " + caseId),
            riskLabel: risk,
            rootLabel: "AI 最终结论",
            rootText: concl,
            metaPrimary: "案卷 " + caseId,
            metaSecondary: "已生成证据与排查报告",
            metaPending: snap.status === "error",
            canOpenEvidence: true,
            evidenceBtnText: "查看排查证据与报告",
            canOpenLogs: true
          },
          true
        );
      }
      if (snap.status === "error") {
        if (player) player.hold("business");
        if (studio) studio.setScene("room", { puff: true });
        pet.play("sigh", { reason: "business" });
        pet.say("这次排查没跑通：" + String(concl).slice(0, 38), 9000);
        setTimeout(() => {
          if (player) player.release("business");
        }, 3400);
      } else {
        petCompleteInvestigating("查完了：" + String(concl).slice(0, 40) + "。说「看证据」就能翻详情。");
      }
    } catch (_) {
      refreshLive(true);
    }
  }

  /* ---------------- 实时轮询同步 ---------------- */

  function applyTopbarStatus(status, settings) {
    const enabled = Boolean(status && status.enabled);
    const running = Boolean(status && status.running);
    if (els.dutyLabel) {
      els.dutyLabel.textContent = running
        ? "正在执行本轮巡检…"
        : (enabled ? "AI 24 小时值守中" : "值守已暂停");
    }
    if (els.dutyDot) {
      els.dutyDot.classList.toggle("is-paused", !enabled && !running);
    }
    if (els.lastPatrol) els.lastPatrol.textContent = status && status.last_run_at ? formatShortTime(status.last_run_at) : "未执行";
    if (els.nextPatrol) els.nextPatrol.textContent = status && status.next_run_at ? formatShortTime(status.next_run_at) : "—";
    if (els.envLabel) els.envLabel.textContent = (settings && settings.env_label) || "生产环境";

    const intervalMin = (status && status.interval_min) || 240;
    const modeLabel = status && status.schedule_mode === "fixed_slots"
      ? ("每 " + Math.round(intervalMin / 60) + " 小时整点值守")
      : ("每 " + intervalMin + " 分钟值守");
    if (els.footnoteSummary) {
      els.footnoteSummary.textContent = modeLabel + " · Kibana + GitLab 线上代码 + 只读 MySQL";
    }
    updateCornerStatus();
  }

  async function refreshLive(silent) {
    if (state.role === "biz") {
      state.ready = true;
      if (studio) await studio.refreshHealth();
      updateCornerStatus();
      return;
    }
    try {
      const [status, overview, gen] = await Promise.all([
        apiJSON("/api/patrol/status"),
        apiJSON("/api/platform/overview?hours=24"),
        apiJSON("/api/platform/settings/general")
      ]);
      const prevRunAt = state.lastPatrolRunAt;
      state.status = status;
      state.overview = overview;
      state.settings = gen;
      state.ready = true;
      state.lastPatrolRunAt = status.last_run_at || "";

      applyTopbarStatus(status, gen);
      if (studio) studio.refreshHealth();

      // 若正在跟进人工自由提问的案卷，不覆盖主卡片
      if (state.activeCaseSource === "manual" && state.activeCaseId) {
        return;
      }

      const ev = pickDefaultEvent(overview);
      const changed = !state.activeEvent || !ev || state.activeEvent.signature !== ev.signature || state.activeEvent.ai_stage !== ev.ai_stage;

      const isUrgentEv = Boolean(
        ev && (ev.risk_level === "高风险" || ev.level === "紧急" || ev.level === "严重")
      );
      if (player) {
        player.setContext({ alertTension: isUrgentEv ? "high" : "calm" });
      }
      if (isUrgentEv && ev.signature && ev.signature !== state.lastUrgentSignature) {
        const hadPrev = Boolean(state.lastUrgentSignature);
        state.lastUrgentSignature = ev.signature;
        if (state.companion.state.sleeping) {
          handleUrgentAlarmWake(ev);
        } else if (hadPrev && !silent) {
          if (player) player.playReaction("startled", 2800);
          sendBrowserNotification("AIO 智诊 · 高优告警", (ev.service || "") + "：" + (ev.display_title || ev.title));
        }
      } else if (!isUrgentEv) {
        state.lastUrgentSignature = "";
      }

      focusEvent(ev, { animate: !silent && changed });

      if (prevRunAt && state.lastPatrolRunAt && prevRunAt !== state.lastPatrolRunAt) {
        toast("新一轮 4 小时巡检已完成，桌面数据已刷新");
        if (!state.companion.state.sleeping) {
          pet.say("同步一下，新一轮整点巡检刚跑完，桌面已刷新到最新态势。", 8500);
        }
      }
    } catch (error) {
      console.error(error);
      if (!silent) {
        toast("连接后端失败：" + error.message, 5000);
        pet.say("暂时连不上后端服务，请确认 5180 端口已启动。", 6000);
      }
    }
  }

  /* ---------------- 自主玩耍 / 调试面板 ---------------- */

  function buildPlayer() {
    if (!window.PetPlay) return null;
    return new window.PetPlay({
      runtime: pet,
      hit: els.petHit,
      topbar: document.querySelector(".topbar"),
      isBlocked: () =>
        !state.ready ||
        state.busy ||
        state.overlayOpen ||
        state.cardState === "running" ||
        Date.now() < state.activityLockUntil,
      onChange: () => updateDebugPanel(),
      onZoneClick: (zone) => onPetZoneClick(zone),
      onContextMenu: (cx, cy) => openPetContextMenu(cx, cy),
      onDragStart: () => {
        armVoice();
        playSfx("drag_pick");
      },
      onDragEnd: (x, y) => {
        playSfx("drag_drop");
        savePetPosition(x, y);
      }
    });
  }

  function updateDebugPanel() {
    if (!DEBUG || !els.petDebugPanel || els.petDebugPanel.hidden) return;
    const rect = els.petHit.getBoundingClientRect();
    const runtimeAction = (pet && pet.current) || "";
    const action = player && player.action && player.action !== "idle"
      ? player.action
      : runtimeAction || "—";
    els.petDebugAction.textContent = action;
    els.petDebugPos.textContent = Math.round(rect.left) + ", " + Math.round(rect.top);
    const paused = Boolean(player && player.isPaused());
    const reasons = player ? Array.from(player.reasons).join(" / ") : "";
    els.petDebugPaused.textContent = paused
      ? "暂停" + (reasons ? "（" + reasons + "）" : "")
      : "运行中";
  }

  function buildDebugPanel() {
    if (!DEBUG || !window.PetRuntime || !els.petDebugPanel) return;
    els.petDebugPanel.hidden = false;
    els.petDebugActions.innerHTML = "";
    const categoryLabel = window.PetRuntime.CATEGORY_LABEL;
    ["business", "play", "click", "move"].forEach((category) => {
      const items = window.PetRuntime.ASSET_LIST.filter((item) => item.category === category);
      if (!items.length) return;
      const title = document.createElement("div");
      title.className = "pet-debug-group";
      title.textContent = categoryLabel[category] + " · " + items.length;
      els.petDebugActions.appendChild(title);
      items.forEach((item) => {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = item.key;
        button.title = item.upstream;
        button.addEventListener("click", () => {
          if (player) player.preview(item.key, 6000);
          updateDebugPanel();
        });
        els.petDebugActions.appendChild(button);
      });
    });
    setInterval(updateDebugPanel, 200);
    updateDebugPanel();

    window.__petDebug = {
      play(name) {
        if (player) player.preview(name, 6000);
        updateDebugPanel();
      },
      jumpTo(x, y) {
        if (player) player.hold("debug");
        pet.setPosition(Number(x), Number(y));
        if (player) player.updateHitGuard();
        updateDebugPanel();
      },
      moveTo(x, y) {
        if (player) player.hold("debug");
        pet.moveToPoint(Number(x), Number(y), 700).then(updateDebugPanel);
      },
      pause() {
        if (player) player.hold("debug");
        updateDebugPanel();
      },
      resume() {
        if (player) player.release("debug");
        updateDebugPanel();
      },
      state() {
        const rect = els.petHit.getBoundingClientRect();
        return {
          action: player ? player.action : "",
          current: pet ? pet.current : "",
          facing: pet ? pet.facing : "",
          paused: Boolean(player && player.isPaused()),
          reasons: player ? Array.from(player.reasons) : [],
          x: Math.round(rect.left),
          y: Math.round(rect.top),
          width: Math.round(rect.width),
          height: Math.round(rect.height),
          hitPointerEvents: els.petHit.style.pointerEvents || "auto"
        };
      },
      switches() {
        return pet ? pet.switchLog.slice() : [];
      },
      interrupts() {
        return pet ? pet.interruptLog.slice() : [];
      },
      clearLogs() {
        if (!pet) return;
        pet.switchLog.length = 0;
        pet.interruptLog.length = 0;
      }
    };
  }

  /* ---------------- 实况对话 ---------------- */

  async function submitChat(text) {
    const value = String(text || "").trim();
    if (!value || state.busy) return;
    state.busy = true;
    els.composer.classList.add("is-busy");
    els.sendButton.disabled = true;
    armVoice();
    try {
      const data = await apiJSON("/api/desk/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: value,
          context: Object.assign({}, state.context, { role: state.role })
        })
      });
      if (data.context && data.context.title) {
        updateContext(data.context);
      }
      pet.say(data.bubble || data.reply, 12000);
      speak(data.bubble || data.reply);
      await performAction(data.action, data);
    } catch (error) {
      console.error(error);
      toast("指令执行失败：" + error.message);
      pet.say("这次请求出错了：" + error.message, 6000);
    } finally {
      state.busy = false;
      els.composer.classList.remove("is-busy");
      els.sendButton.disabled = false;
    }
  }

  async function performAction(action) {
    if (!action || !action.type) return;
    switch (action.type) {
      case "open_evidence":
        await openEvidence(action.signature, action.case_id);
        break;
      case "open_logs":
        await openLogs(action.query || {});
        break;
      case "open_risk":
        await openRisk(action.signature);
        break;
      case "open_strategy":
        await openStrategy();
        break;
      case "open_events":
        await openEvents();
        break;
      case "open_datasources":
        await openDatasources(Boolean(action.auto_test));
        break;
      case "sync_repos":
        await openDatasources(false);
        await runRepoSync(action.repo || "all");
        break;
      case "confirm_interval":
        openIntervalConfirm(action);
        break;
      case "deep_investigate":
        await triggerDeepInvestigate(action.signature || state.context.signature);
        break;
      case "track_case":
        state.activeCaseSource = "manual";
        if (studio && action.focus_prop) studio.pulseProp(action.focus_prop, 6500);
        subscribeCase(action.case_id, action.title, action.service, "");
        break;
      case "patrol_started":
        toast("已触发一轮实盘巡检");
        petStartInvestigating("我正在电脑前巡检 8 个服务和 6 条只读对账规则…", { focusProp: "kibana" });
        setTimeout(() => refreshLive(true), 2500);
        break;
      case "set_role": {
        const nextRole = action.role === "biz" ? "biz" : "dev";
        state.role = nextRole;
        localStorage.setItem("aio-studio-role", nextRole);
        updateContext({ role: nextRole });
        if (studio) await studio.setRole(nextRole);
        await Promise.all([refreshLive(true), checkinCompanion()]);
        updateCornerStatus();
        break;
      }
      case "toggle_props":
        if (studio) studio.setPropsVisible(Boolean(action.visible));
        break;
      case "refresh_live":
        await refreshLive(false);
        break;
      case "toggle_mute":
        toggleMute();
        break;
      case "show_help":
        openHelp();
        break;
      case "pet_react":
        if (action.state) applyCompanionState(action.state);
        if (typeof action.sleeping === "boolean" && player) {
          player.setSleeping(action.sleeping, { silent: true });
        }
        if (action.anim) {
          if (action.anim === "snack-bite" || action.anim === "eat-token") {
            playSfx("feed_crunch");
          } else if (["eat-bowl", "eat-rice", "crab", "hotpot", "ice-cream"].indexOf(action.anim) >= 0) {
            playSfx("feed_yum");
          }
          if (player) player.playReaction(action.anim, 4200);
        }
        if (action.thought) {
          setTimeout(() => {
            if (state.cardState !== "running") {
              pet.say(action.thought, 5200, { kind: "thought" });
            }
          }, 4300);
        }
        if (action.refresh_companion) refreshCompanionOverview();
        break;
      case "pet_sleep":
        if (action.state) applyCompanionState(action.state);
        playSfx(action.sleeping ? "sleep" : "wake");
        if (studio) {
          const isSleep = Boolean(action.sleeping);
          const hasClip = studio.setScene(isSleep ? "sleeping" : "room", { puff: true });
          if (!hasClip) {
            movePetToStudioAnchor(isSleep ? "bed" : "rug", "walk", isSleep ? "sleep-loop" : "idle", "sleep");
          }
        }
        if (player) {
          player.setSleeping(Boolean(action.sleeping), { playStart: Boolean(action.sleeping) });
        }
        updateCornerStatus();
        break;
      case "pet_balance":
        playSfx("coin");
        if (action.anim && player) {
          player.playReaction(action.anim, 5000);
        }
        break;
      case "open_companion":
        if (action.anim && player) {
          player.playReaction(action.anim, 3200);
        }
        await openCompanionConsole(action.tab || "diary");
        break;
      default:
        break;
    }
  }

  /* ---------------- 浮层基础 ---------------- */

  function openOverlay(options) {
    const opts = options || {};
    state.overlayOpen = true;
    if (player) player.hold("overlay");
    els.overlay.hidden = false;
    els.overlay.classList.toggle("is-modal", opts.kind === "modal");
    els.overlayKicker.textContent = opts.kicker || "实况值守";
    els.overlayTitle.textContent = opts.title || "";
    els.overlaySubtitle.textContent = opts.subtitle || "";
    els.overlayBody.innerHTML = opts.body || "";
    els.overlayBody.scrollTop = 0;
    requestAnimationFrame(() => {
      els.overlayClose.focus({ preventScroll: true });
    });
    bindOverlayActions();
  }

  function closeOverlay() {
    els.overlay.hidden = true;
    els.overlay.classList.remove("is-modal");
    els.overlayBody.innerHTML = "";
    state.overlayOpen = false;
    if (player) player.release("overlay");
    if (els.chatInput) els.chatInput.focus({ preventScroll: true });
  }

  function bindOverlayActions() {
    els.overlayBody.querySelectorAll("[data-overlay-action]").forEach((node) => {
      node.addEventListener("click", () => {
        const action = node.getAttribute("data-overlay-action");
        if (action === "open-logs") {
          openLogs({ level: "ERROR", range: "30m", service: state.context.service || "" });
        }
        if (action === "open-risk") openRisk();
        if (action === "open-evidence") openEvidence();
        if (action === "open-strategy") openStrategy();
        if (action === "open-events") openEvents();
        if (action === "open-datasources") openDatasources(false);
        if (action === "close") closeOverlay();
      });
    });
  }

  /* ---------------- 排查证据（支持告警签名 + 人工自由案卷） ---------------- */

  async function triggerDeepInvestigate(signature) {
    if (!signature) {
      toast("当前没有可重查的告警签名");
      return;
    }
    try {
      const res = await apiJSON("/api/platform/alerts/" + encodeURIComponent(signature) + "/deep-investigate", {
        method: "POST"
      });
      closeOverlay();
      toast("已启动深度排查（案卷 " + res.case_id + "）");
      state.activeCaseSource = "patrol";
      state.selectedSignature = signature;
      subscribeCase(res.case_id, state.context.title || signature, state.context.service, signature);
    } catch (error) {
      toast("启动深度排查失败：" + error.message);
    }
  }

  async function previewCodeSnippet(path, lines) {
    try {
      const params = new URLSearchParams({ path: path || "", lines: lines || "" });
      const res = await apiJSON("/api/platform/code-snippet?" + params.toString());
      openOverlay({
        kicker: "线上分支源码预览（只读镜像）",
        title: path,
        subtitle: "第 " + res.start_line + " ~ " + res.end_line + " 行（共 " + res.total_lines + " 行）",
        body:
          '<pre class="code-preview">' +
          escapeHtml(res.content || "") +
          '</pre><div class="toolbar-row" style="margin-top:18px"><button class="filter-chip" type="button" data-overlay-action="open-evidence">← 返回排查证据</button></div>'
      });
    } catch (error) {
      toast("代码预览失败：" + error.message);
    }
  }

  async function openManualCaseOverlay(caseId) {
    openOverlay({
      kicker: "人工排查案卷",
      title: "正在读取案卷 " + caseId + "…",
      subtitle: "GET /api/cases/" + caseId,
      body: '<div class="summary-banner"><div><strong>读取案卷数据中…</strong><span>正在加载四路取证与报告</span></div></div>'
    });
    let snap;
    try {
      snap = await apiJSON("/api/cases/" + encodeURIComponent(caseId));
    } catch (error) {
      els.overlayBody.innerHTML = '<div class="summary-banner"><div><strong>读取案卷失败</strong><span>' + escapeHtml(error.message) + "</span></div></div>";
      return;
    }
    const agentLabels = { logs: "日志", code: "代码", db: "数据库", knowledge: "知识库" };
    const evidenceHtml = (snap.evidence || [])
      .map((group) => {
        const facts = group.facts || [];
        return (
          '<div class="evidence-group"><div class="section-title">' +
          escapeHtml(agentLabels[group.agent] || group.agent) +
          '<span class="section-count">' +
          facts.length +
          '</span></div><p class="modal-note" style="margin:0 0 10px">' +
          escapeHtml(group.summary || "") +
          "</p>" +
          facts
            .map(
              (f) =>
                '<div class="evidence-card"><div class="evidence-title">' +
                escapeHtml(f.title || "") +
                '</div><div class="evidence-detail">' +
                escapeHtml(f.detail || "") +
                '</div><div class="evidence-source">来源：' +
                escapeHtml(f.source || "") +
                "</div></div>"
            )
            .join("") +
          "</div>"
        );
      })
      .join("");

    const verdictsHtml = (snap.verdicts || [])
      .map(
        (v) =>
          "<li><strong>[" +
          escapeHtml(v.verdict || "") +
          "]</strong> " +
          escapeHtml(v.note || "") +
          "</li>"
      )
      .join("");

    const reportHtml = snap.report
      ? '<div class="section-title">排查报告草稿</div><pre class="log-raw">' + escapeHtml(snap.report) + "</pre>"
      : "";

    const archiveBtn = snap.report && !snap.archive_path
      ? '<button class="btn-modal primary" type="button" id="archiveCaseBtn">写入智诊排查记录</button>'
      : (snap.archive_path ? '<span class="pill-tag is-ok">已归档</span>' : "");

    openOverlay({
      kicker: "实况排查案卷 · " + (snap.status || ""),
      title: snap.report_title || state.activeCaseTitle || ("案卷 " + snap.id),
      subtitle: "案卷 " + snap.id + " · 创建于 " + (snap.created_at || ""),
      body:
        '<div class="summary-banner"><div><strong>' +
        escapeHtml(snap.conclusion || "排查中或待补充") +
        "</strong><span>状态：" +
        escapeHtml(snap.status || "") +
        " · 问题：" +
        escapeHtml(String(snap.question || "").slice(0, 80)) +
        "</span></div></div>" +
        (verdictsHtml ? '<div class="section-title">验证结论</div><ul class="basis-list">' + verdictsHtml + "</ul>" : "") +
        '<div class="section-title">四路取证</div>' +
        (evidenceHtml || '<p class="modal-note">暂无结构化证据，请稍后刷新查看。</p>') +
        reportHtml +
        '<div class="modal-actions" style="justify-content:flex-start;margin-top:20px">' +
        archiveBtn +
        '<button class="btn-modal secondary" type="button" data-overlay-action="open-events">回到值守事件</button>' +
        "</div>"
    });

    const ab = $("archiveCaseBtn");
    if (ab) {
      ab.addEventListener("click", async () => {
        ab.disabled = true;
        try {
          const r = await apiJSON("/api/cases/" + encodeURIComponent(caseId) + "/archive", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ approved: true })
          });
          toast(r.written ? ("已归档：" + r.path) : (r.message || "未写入"));
          if (r.written) ab.textContent = "已归档";
        } catch (err) {
          ab.disabled = false;
          toast("归档失败：" + err.message);
        }
      });
    }
  }

  async function openEvidence(sigOverride, caseOverride) {
    const signature = sigOverride != null ? sigOverride : state.context.signature;
    const caseId = caseOverride != null ? caseOverride : state.context.case_id;

    if (!signature && caseId) {
      await openManualCaseOverlay(caseId);
      return;
    }
    if (!signature) {
      toast("当前没有选中的告警，可先打开事件列表。");
      await openEvents();
      return;
    }

    openOverlay({
      kicker: "实况排查证据",
      title: state.context.title || signature,
      subtitle: "正在读取真实告警详情与证据…",
      body: '<div class="summary-banner"><div><strong>读取中…</strong><span>GET /api/platform/alerts/' + escapeHtml(signature) + "</span></div></div>"
    });

    let alert;
    try {
      alert = await apiJSON("/api/platform/alerts/" + encodeURIComponent(signature));
    } catch (error) {
      els.overlayBody.innerHTML = '<div class="summary-banner"><div><strong>读取告警详情失败</strong><span>' + escapeHtml(error.message) + "</span></div></div>";
      return;
    }

    const ai = alert.ai || {};
    const event = alert.event || {};
    const risk = alert.risk || {};
    const info = alert.info || {};
    const evidence = ai.evidences || [];
    const timeline = (alert.timeline || []).slice(0, 12);
    const recommendations = ai.recommendations || [];
    const agentOrder = ["logs", "code", "db", "knowledge", "verify"];
    const agentLabels = { logs: "日志", code: "线上代码", db: "只读数据库", knowledge: "知识库", verify: "假设验证" };

    const timelineHtml = timeline
      .map((item) => {
        const tone = item.tone === "red" ? " is-red" : item.tone === "green" ? " is-green" : "";
        return (
          '<div class="timeline-item' +
          tone +
          '"><div class="timeline-time">' +
          escapeHtml(item.time || "") +
          " · " +
          escapeHtml(item.actor || "") +
          '</div><div class="timeline-label">' +
          escapeHtml(item.label || "") +
          '</div><div class="timeline-result">' +
          escapeHtml(item.result || "") +
          "</div></div>"
        );
      })
      .join("");

    const groupsHtml = agentOrder
      .map((agent) => {
        const items = evidence.filter((item) => (item.agent || item.kind) === agent);
        if (!items.length) return "";
        return (
          '<div class="evidence-group"><div class="section-title">' +
          escapeHtml(agentLabels[agent] || agent) +
          '<span class="section-count">' +
          items.length +
          "</span></div>" +
          items
            .map((item) => {
              const codeBtn = item.code_ref && item.code_ref.path
                ? '<button class="inline-link-btn" type="button" data-code-path="' +
                  escapeHtml(item.code_ref.path) +
                  '" data-code-lines="' +
                  escapeHtml(item.code_ref.lines || "") +
                  '">查看线上源码 ↗</button>'
                : "";
              return (
                '<div class="evidence-card">' +
                '<div class="evidence-top"><span class="evidence-agent">' +
                escapeHtml(item.kind_label || agentLabels[agent] || agent) +
                '</span><span class="evidence-time">' +
                escapeHtml(item.time || "") +
                "</span></div>" +
                '<div class="evidence-title">' +
                escapeHtml(item.title || "") +
                "</div>" +
                '<div class="evidence-detail">' +
                escapeHtml(item.detail || "") +
                "</div>" +
                '<div class="evidence-source">来源：' +
                escapeHtml(item.source || "") +
                " " +
                codeBtn +
                "</div></div>"
              );
            })
            .join("") +
          "</div>"
        );
      })
      .join("");

    const recHtml = recommendations.length
      ? '<ul class="basis-list">' + recommendations.map((item) => "<li>" + escapeHtml(item) + "</li>").join("") + "</ul>"
      : "";

    const body =
      '<div class="summary-banner">' +
      '<span class="summary-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l7 4v5c0 4.2-2.8 7.4-7 9-4.2-1.6-7-4.8-7-9V7l7-4z"/><path d="M8.8 12.2l2.1 2.1 4.3-4.4"/></svg></span>' +
      "<div><strong>" +
      escapeHtml(ai.tag || ai.status || "待深度排查") +
      (ai.duration_label ? " · " + escapeHtml(ai.duration_label) : "") +
      "</strong><span>" +
      escapeHtml(ai.summary || ai.headline || "点击下方「深度排查一次」即可联合最新线上代码、Kibana 与只读库排查。") +
      "</span></div></div>" +
      '<div class="meta-grid">' +
      '<div class="meta-card"><div class="meta-label">告警服务</div><div class="meta-value">' +
      escapeHtml(info.service || event.service || "—") +
      "</div></div>" +
      '<div class="meta-card"><div class="meta-label">最近触发</div><div class="meta-value">' +
      escapeHtml(info.last_seen || formatDateTime(event.last_seen)) +
      "</div></div>" +
      '<div class="meta-card"><div class="meta-label">风险等级</div><div class="meta-value">' +
      escapeHtml(risk.level || "待评估") +
      "</div></div>" +
      '<div class="meta-card"><div class="meta-label">案卷 / 通知</div><div class="meta-value">' +
      escapeHtml((ai.case_id || "未立案") + " · " + ((alert.notification || {}).status || "未配置")) +
      "</div></div></div>" +
      '<div class="modal-actions" style="justify-content:flex-start;margin:16px 0">' +
      '<button class="btn-modal primary" type="button" id="deepInvestigateBtn">深度排查一次（同步最新线上代码）</button>' +
      '<button class="btn-modal secondary" type="button" data-overlay-action="open-logs">查看线上日志</button>' +
      '<button class="btn-modal secondary" type="button" data-overlay-action="open-risk">风险依据</button>' +
      "</div>" +
      '<div class="section-title">排查时间线<span class="section-count">' +
      timeline.length +
      "</span></div>" +
      '<div class="timeline-list">' +
      (timelineHtml || '<p class="modal-note">暂无时间线记录</p>') +
      "</div>" +
      '<div class="section-title">排查证据<span class="section-count">' +
      evidence.length +
      "</span></div>" +
      (groupsHtml || '<p class="modal-note">尚未生成四路证据，可点击上方「深度排查一次」。</p>') +
      (recHtml ? '<div class="section-title">处置建议</div>' + recHtml : "");

    openOverlay({
      kicker: "实况排查证据 · " + (event.level || "线上告警"),
      title: event.display_title || event.title || signature,
      subtitle: "根因：" + (ai.headline || event.one_line_conclusion || "待排查确认"),
      body
    });

    const deepBtn = $("deepInvestigateBtn");
    if (deepBtn) {
      deepBtn.addEventListener("click", () => {
        deepBtn.disabled = true;
        deepBtn.textContent = "正在启动…";
        triggerDeepInvestigate(signature);
      });
    }
    els.overlayBody.querySelectorAll("[data-code-path]").forEach((btn) => {
      btn.addEventListener("click", () => {
        previewCodeSnippet(btn.getAttribute("data-code-path"), btn.getAttribute("data-code-lines"));
      });
    });
  }

  /* ---------------- 真实 Kibana 日志检索抽屉 ---------------- */

  async function openLogs(query) {
    const q = Object.assign(
      {
        level: "ERROR",
        range: "30m",
        keyword: "",
        service: state.context.service || ""
      },
      query || {}
    );
    openOverlay({
      kicker: "线上日志检索 · 内置 log-query",
      title: "实时 Kibana 与归档日志",
      subtitle: "直连公司 Kibana 只读查询代理，支持按服务、级别、时间窗与关键词检索。",
      body: '<div class="summary-banner"><div><strong>正在查询日志…</strong><span>' + escapeHtml((q.service || "全部服务") + " · " + (q.level || "全部级别") + " · 最近 " + q.range) + "</span></div></div>"
    });
    await loadLogsIntoOverlay(q);
  }

  async function loadLogsIntoOverlay(query) {
    const level = query.level == null ? "ERROR" : query.level;
    const range = query.range || "30m";
    const service = query.service || "";
    const keyword = query.keyword || "";
    const params = new URLSearchParams({ range, source: "auto", page_size: "25" });
    if (level) params.set("level", level);
    if (service) params.set("service", service);
    if (keyword) params.set("keyword", keyword);

    let data;
    try {
      data = await apiJSON("/api/platform/logs?" + params.toString());
    } catch (error) {
      els.overlayBody.innerHTML =
        '<div class="summary-banner"><div><strong>日志查询失败</strong><span>' + escapeHtml(error.message) + "</span></div></div>";
      return;
    }

    const services = (data.services && data.services.length)
      ? data.services
      : ["user", "article", "product", "cookbook", "ai", "service", "goods", "gateway"];
    const svcOptions =
      '<option value="">全部服务（归档）</option>' +
      services
        .map((s) => '<option value="' + escapeHtml(s) + '"' + (s === service ? " selected" : "") + ">" + escapeHtml(s) + "</option>")
        .join("");
    const rangeOptions = [
      ["15m", "近 15 分钟"],
      ["30m", "近 30 分钟"],
      ["1h", "近 1 小时"],
      ["4h", "近 4 小时"],
      ["24", "近 24 小时（归档）"]
    ]
      .map(([k, l]) => '<option value="' + k + '"' + (k === range ? " selected" : "") + ">" + l + "</option>")
      .join("");

    const tabs = [
      { key: "ERROR", label: "ERROR" },
      { key: "WARN", label: "WARN" },
      { key: "", label: "全部级别" }
    ];
    const toolbar = tabs
      .map(
        (tab) =>
          '<button class="filter-chip' +
          (String(tab.key) === String(level) ? " is-active" : "") +
          '" type="button" data-level="' +
          tab.key +
          '">' +
          tab.label +
          "</button>"
      )
      .join("");

    const rows =
      (data.items || [])
        .map((item) => {
          const lvl = String(item.level || "").toUpperCase();
          const cls = lvl === "ERROR" ? "is-error" : lvl === "WARN" ? "is-warn" : "";
          return (
            '<details class="log-row"><summary>' +
            '<span class="log-level ' +
            cls +
            '">' +
            escapeHtml(lvl) +
            "</span>" +
            '<span class="log-time">' +
            escapeHtml(item.time_hms_ms || "") +
            "</span>" +
            '<span class="log-main"><span class="log-line">' +
            escapeHtml(item.summary || "") +
            '</span><span class="log-meta">' +
            escapeHtml(item.service || "") +
            " · traceId=" +
            escapeHtml(item.trace_id || "—") +
            " · " +
            escapeHtml(item.request_path || "") +
            "</span></span></summary>" +
            '<pre class="log-raw">' +
            escapeHtml(item.raw_log || item.summary || "") +
            "</pre></details>"
          );
        })
        .join("") || '<div class="summary-banner"><div><strong>当前条件下没有命中日志</strong><span>尝试选具体服务查实时 Kibana，或放宽时间范围。</span></div></div>';

    const sourceLabel = data.source === "live" ? "实时 Kibana" : "本地 SQLite 归档";
    els.overlayBody.innerHTML =
      '<div class="summary-banner"><div><strong>命中 ' +
      formatNumber(data.total) +
      " 条（" +
      escapeHtml(sourceLabel) +
      "）</strong><span>" +
      escapeHtml(data.notice || ("服务 " + (service || "全部服务") + " · 窗口 " + range)) +
      "</span></div></div>" +
      '<form class="log-filter-bar" id="logFilterForm">' +
      '<select class="overlay-select" id="logSvcSelect">' +
      svcOptions +
      "</select>" +
      '<select class="overlay-select" id="logRangeSelect">' +
      rangeOptions +
      "</select>" +
      '<input class="overlay-input" id="logKwInput" type="text" value="' +
      escapeHtml(keyword) +
      '" placeholder="关键词 / TraceId">' +
      '<button class="btn-modal primary btn-compact" type="submit">查询</button></form>' +
      '<div class="toolbar-row" style="margin-top:12px">' +
      toolbar +
      '<span style="flex:1"></span><button class="filter-chip" type="button" data-overlay-action="open-evidence">回到证据</button></div>' +
      '<div class="log-summary"><span>来源：<strong>' +
      escapeHtml(sourceLabel) +
      "</strong></span><span>展示 " +
      formatNumber((data.items || []).length) +
      " / " +
      formatNumber(data.total) +
      " 条</span></div>" +
      '<div class="log-list">' +
      rows +
      "</div>";

    $("logFilterForm").addEventListener("submit", (e) => {
      e.preventDefault();
      loadLogsIntoOverlay({
        service: $("logSvcSelect").value,
        range: $("logRangeSelect").value,
        keyword: $("logKwInput").value.trim(),
        level
      });
    });
    els.overlayBody.querySelectorAll("[data-level]").forEach((node) => {
      node.addEventListener("click", () => {
        loadLogsIntoOverlay({
          service: $("logSvcSelect").value,
          range: $("logRangeSelect").value,
          keyword: $("logKwInput").value.trim(),
          level: node.getAttribute("data-level")
        });
      });
    });
    bindOverlayActions();
  }

  /* ---------------- 真实风险依据 ---------------- */

  async function openRisk(sigOverride) {
    const signature = sigOverride || state.context.signature;
    if (!signature) {
      toast("当前没有选中的告警事件。");
      return;
    }
    openOverlay({
      kicker: "实况风险评估",
      title: "风险判定依据",
      subtitle: "读取案卷结构化风险评估…",
      body: '<div class="summary-banner"><div><strong>读取中…</strong></div></div>'
    });
    let alert;
    try {
      alert = await apiJSON("/api/platform/alerts/" + encodeURIComponent(signature));
    } catch (error) {
      els.overlayBody.innerHTML = '<div class="summary-banner"><div><strong>读取失败</strong><span>' + escapeHtml(error.message) + "</span></div></div>";
      return;
    }
    const risk = alert.risk || {};
    const basis = risk.basis || [];
    const pending = risk.pending_confirmations || [];
    const body =
      '<div class="risk-hero"><span class="risk-badge">' +
      escapeHtml(risk.level || "待评估") +
      "</span><p>" +
      escapeHtml(risk.impact_scope || "暂无明确影响范围评估，可点下方发起深度排查。") +
      "</p></div>" +
      '<div class="section-title">判定依据<span class="section-count">' +
      basis.length +
      "</span></div>" +
      '<ul class="basis-list">' +
      (basis.length ? basis.map((item) => "<li>" + escapeHtml(item) + "</li>").join("") : "<li>暂无结构化依据</li>") +
      "</ul>" +
      '<div class="section-title">还待确认</div>' +
      '<ul class="pending-list">' +
      (pending.length ? pending.map((item) => "<li>" + escapeHtml(item) + "</li>").join("") : "<li>暂无</li>") +
      "</ul>" +
      '<div class="meta-grid" style="margin-top:18px">' +
      '<div class="meta-card"><div class="meta-label">判定来源</div><div class="meta-value">' +
      escapeHtml(risk.source_label || "案卷结构化风险评估") +
      "</div></div>" +
      '<div class="meta-card"><div class="meta-label">告警签名</div><div class="meta-value">' +
      escapeHtml(signature) +
      "</div></div></div>" +
      '<div class="toolbar-row" style="margin-top:20px">' +
      '<button class="filter-chip" type="button" data-overlay-action="open-evidence">回到排查证据</button>' +
      "</div>";
    openOverlay({
      kicker: "实况风险评估",
      title: (alert.event && (alert.event.display_title || alert.event.title)) || "风险依据",
      subtitle: "来自真实排查案卷结构化风险评估",
      body
    });
  }

  /* ---------------- 真实值守策略 ---------------- */

  function settingItem(key, value, note) {
    return (
      '<div class="setting-item"><div class="setting-key">' +
      escapeHtml(key) +
      '</div><div class="setting-value">' +
      escapeHtml(value) +
      '</div><div class="setting-note">' +
      escapeHtml(note || "") +
      "</div></div>"
    );
  }

  async function openStrategy() {
    openOverlay({
      kicker: "实况值守策略",
      title: "每 4 小时自动值守策略",
      subtitle: "修改后直接写入真实运行配置并同步调度器。",
      body: '<div class="summary-banner"><div><strong>正在读取运行配置…</strong><span>GET /api/platform/settings/general</span></div></div>'
    });
    let gen;
    try {
      gen = await apiJSON("/api/platform/settings/general");
    } catch (error) {
      els.overlayBody.innerHTML = '<div class="summary-banner"><div><strong>读取配置失败</strong><span>' + escapeHtml(error.message) + "</span></div></div>";
      return;
    }
    state.settings = gen;
    const rt = gen.runtime_effective || {};
    const slots = (rt.patrol_schedule_slots || []).join(" / ") || ("间隔每 " + gen.patrol_interval_min + " 分钟");
    const sliceText = (gen.patrol_log_slice_min || 0) > 0 ? ("每 " + gen.patrol_log_slice_min + " 分钟切片") : "不分片";
    const body =
      '<div class="summary-banner"><span class="summary-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l7 4v5c0 4.2-2.8 7.4-7 9-4.2-1.6-7-4.8-7-9V7l7-4z"/><path d="M8.8 12.2l2.1 2.1 4.3-4.4"/></svg></span><div><strong>' +
      (gen.patrol_enabled ? "值守运行中" : "值守已暂停") +
      " · " +
      escapeHtml(gen.env_label || "生产环境") +
      "</strong><span>调度器" +
      (rt.scheduler_active ? "运行中" : "未启动") +
      " · 下次巡检 " +
      escapeHtml(formatDateTime(rt.next_run_at)) +
      "</span></div></div>" +
      '<div class="settings-grid" style="margin-top:16px">' +
      settingItem("调度模式", gen.patrol_schedule_mode === "fixed_slots" ? "固定整点对齐" : "固定间隔", slots) +
      settingItem("巡检周期", gen.patrol_interval_min + " 分钟", "每 " + Math.round(gen.patrol_interval_min / 60 * 10) / 10 + " 小时一轮") +
      settingItem("单轮日志窗口", gen.patrol_log_window || "4h15m", sliceText) +
      settingItem("对账规则周期", gen.patrol_rule_interval_min + " 分钟", "已启用 " + (rt.sql_rules_enabled || 0) + "/" + (rt.sql_rules_total || 6) + " 条只读 SQL") +
      settingItem("自动深度排查", gen.patrol_auto_case ? "开启" : "关闭", "新告警类型全部安排排查") +
      settingItem("排查前同步代码", gen.patrol_auto_sync_repos !== false ? "开启" : "关闭", "5 分钟防抖自动拉 GitLab 线上分支") +
      settingItem("通知渠道", rt.notify_configured ? ("已就绪 " + rt.notify_channels_ready + " 个") : "未配置 Webhook", "同告警冷却 " + gen.notify_cooldown_hours + " 小时") +
      settingItem("监控服务（" + (gen.monitored_services || []).length + "）", (gen.monitored_services || []).join("、"), "内置 Kibana 只读采集") +
      "</div>" +
      '<div class="modal-actions" style="justify-content:flex-start;margin-top:20px">' +
      '<button class="btn-modal primary" type="button" id="strategyRunNowBtn">立即执行一轮巡检</button>' +
      '<button class="btn-modal secondary" type="button" id="strategyTogglePatrolBtn">' +
      (gen.patrol_enabled ? "暂停自动值守" : "开启自动值守") +
      "</button>" +
      '<button class="btn-modal secondary" type="button" id="strategyChangeBtn">修改巡检周期</button>' +
      '<button class="btn-modal secondary" type="button" data-overlay-action="open-datasources">查看数据源</button>' +
      "</div>";

    els.overlayBody.innerHTML = body;
    bindOverlayActions();

    $("strategyRunNowBtn").addEventListener("click", async () => {
      const btn = $("strategyRunNowBtn");
      btn.disabled = true;
      try {
        const res = await apiJSON("/api/patrol/run", { method: "POST" });
        toast(res.started ? "已触发一轮完整巡检" : (res.reason || "巡检进行中"));
        if (res.started) {
          closeOverlay();
          petStartInvestigating("收到，我立刻开始巡检 8 个服务和 6 条只读对账规则。");
        }
      } catch (err) {
        toast("触发失败：" + err.message);
      } finally {
        btn.disabled = false;
      }
    });

    $("strategyTogglePatrolBtn").addEventListener("click", async () => {
      const nextVal = !gen.patrol_enabled;
      try {
        await apiJSON("/api/platform/settings/general", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ patrol_enabled: nextVal })
        });
        toast(nextVal ? "已开启 4 小时自动值守" : "已暂停自动值守");
        await refreshLive(true);
        await openStrategy();
      } catch (err) {
        toast("更新失败：" + err.message);
      }
    });

    $("strategyChangeBtn").addEventListener("click", () => {
      const current = Number(gen.patrol_interval_min || 240);
      openIntervalConfirm({
        key: "patrol_interval_min",
        label: "巡检周期",
        unit: "分钟",
        current,
        target: current === 240 ? 120 : 240
      });
    });
  }

  function openIntervalConfirm(action) {
    const current = Number(action.current);
    const target = Number(action.target);
    const unit = action.unit || "分钟";
    const body =
      '<div class="modal-hero"><div class="change-row">' +
      '<div class="change-value"><div class="change-label">当前值</div><div class="change-number">' +
      escapeHtml(current) +
      '<span class="change-unit">' +
      escapeHtml(unit) +
      "</span></div></div>" +
      '<div class="change-arrow"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12h15"/><path d="M14 7l5 5-5 5"/></svg></div>' +
      '<div class="change-value is-target"><div class="change-label">目标值</div><div class="change-number">' +
      escapeHtml(target) +
      '<span class="change-unit">' +
      escapeHtml(unit) +
      "</span></div></div></div></div>" +
      '<p class="modal-note">确认后直接写入真实运行配置并同步刷新调度器。支持在对话框直接说“把巡检周期改成 4 小时”。</p>' +
      '<div class="modal-actions"><button class="btn-modal secondary" type="button" id="intervalCancel">取消</button><button class="btn-modal primary" type="button" id="intervalConfirm">确认修改</button></div>';
    openOverlay({
      kind: "modal",
      kicker: "值守配置确认",
      title: "把" + (action.label || "巡检周期") + "改为 " + target + " " + unit,
      subtitle: "确认后立即同步到后台调度器",
      body
    });
    $("intervalCancel").addEventListener("click", closeOverlay);
    $("intervalConfirm").addEventListener("click", async () => {
      const btn = $("intervalConfirm");
      btn.disabled = true;
      btn.textContent = "保存中…";
      try {
        await apiJSON("/api/platform/settings/general", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ patrol_interval_min: target, patrol_rule_interval_min: target })
        });
        await refreshLive(true);
        closeOverlay();
        pet.say("巡检周期已更新为每 " + target + " 分钟。", 10000);
        speak("巡检周期已更新为每 " + target + " 分钟。");
        toast("已保存并生效：每 " + target + " 分钟");
      } catch (err) {
        btn.disabled = false;
        btn.textContent = "确认修改";
        toast("保存失败：" + err.message);
      }
    });
  }

  /* ---------------- 真实高风险 / 最近告警事件列表 ---------------- */

  async function openEvents(filterKey) {
    const activeFilter = filterKey || "priority";
    if (!state.overview) await refreshLive(true);
    const allEvents = (state.overview && state.overview.events) || [];
    const filtered = allEvents.filter((e) => {
      if (activeFilter === "priority") {
        return e.needs_human || e.level === "紧急" || e.level === "严重" || e.risk_level === "高风险" || e.ai_stage === "concluded" || e.ai_stage === "running";
      }
      if (activeFilter === "concluded") {
        return e.ai_stage === "concluded" || e.ai_stage === "running";
      }
      return true;
    });

    const rows = filtered
      .slice(0, 30)
      .map((item) => {
        const riskText = item.risk_level || item.level || "待评估";
        const riskCls = riskText === "中风险" ? " is-medium" : riskText === "低风险" ? " is-low" : "";
        const isCurrent = state.context.signature && state.context.signature === item.signature;
        return (
          '<div class="event-item' +
          (isCurrent ? " is-current" : "") +
          riskCls +
          '"><div class="event-level">' +
          escapeHtml(item.level || "一般") +
          '</div><div class="event-main"><div class="event-title">' +
          escapeHtml(item.display_title || item.title) +
          '</div><div class="event-sub">' +
          escapeHtml(item.service || "—") +
          " · " +
          escapeHtml(item.ai_status_label || "未排查") +
          " · " +
          formatNumber(item.count) +
          " 条 · " +
          escapeHtml(formatShortTime(item.last_seen)) +
          '</div></div><span class="event-risk' +
          riskCls +
          '">' +
          escapeHtml(riskText) +
          '</span><button class="event-action" type="button" data-pick-sig="' +
          escapeHtml(item.signature) +
          '">聚焦</button></div>'
        );
      })
      .join("") || '<div class="summary-banner"><div><strong>该筛选下暂无告警事件</strong></div></div>';

    const tabs = [
      ["priority", "高优与已排查"],
      ["concluded", "AI 已出结论"],
      ["all", "全部 (" + allEvents.length + ")"]
    ]
      .map(
        ([k, label]) =>
          '<button class="filter-chip' +
          (k === activeFilter ? " is-active" : "") +
          '" type="button" data-ev-filter="' +
          k +
          '">' +
          label +
          "</button>"
      )
      .join("");

    openOverlay({
      kicker: "实况告警队列 · 近 24 小时",
      title: "线上告警与事件列表",
      subtitle: "点击「聚焦」把任意告警切到桌面主卡并查看其证据与日志。",
      body:
        '<div class="toolbar-row" style="margin-bottom:16px">' +
        tabs +
        '</div><div class="event-list">' +
        rows +
        "</div>"
    });

    els.overlayBody.querySelectorAll("[data-ev-filter]").forEach((btn) => {
      btn.addEventListener("click", () => openEvents(btn.getAttribute("data-ev-filter")));
    });
    els.overlayBody.querySelectorAll("[data-pick-sig]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const sig = btn.getAttribute("data-pick-sig");
        const picked = allEvents.find((e) => e.signature === sig);
        if (picked) {
          focusEvent(picked, { animate: true });
          closeOverlay();
          pet.say("已切到「" + (picked.display_title || picked.title) + "」。", 8000);
        }
      });
    });
  }

  /* ---------------- 真实数据源与代码镜像浮层 ---------------- */

  async function runDatasourceTest(target) {
    const banner = $("dsBanner");
    if (banner) {
      banner.innerHTML = "<div><strong>正在探测连通性…</strong><span>请稍候</span></div>";
    }
    try {
      const res = await apiJSON("/api/platform/settings/datasources/test?target=" + encodeURIComponent(target || "all"), {
        method: "POST"
      });
      const detail = res.results
        ? ["logs", "repos", "database"]
            .map((k) => {
              const r = res.results[k];
              return r ? (r.ok ? "✓ " : "✗ ") + r.message : "";
            })
            .filter(Boolean)
            .join(" ｜ ")
        : (res.message || "");
      if (banner) {
        banner.innerHTML =
          "<div><strong>" +
          escapeHtml(res.ok ? "连通测试通过" : "部分数据源异常") +
          "</strong><span>" +
          escapeHtml(detail) +
          "</span></div>";
      }
      toast(res.message || (res.ok ? "连通正常" : "连接异常"));
      pet.say(res.ok ? "日志、代码和数据库三路全通。" : "有数据源连接失败，看看抽屉里的提示。", 8000);
    } catch (err) {
      if (banner) {
        banner.innerHTML = "<div><strong>连通测试失败</strong><span>" + escapeHtml(err.message) + "</span></div>";
      }
      toast("测试失败：" + err.message);
    }
  }

  async function runRepoSync(repo) {
    const banner = $("dsBanner");
    if (banner) {
      banner.innerHTML = "<div><strong>正在同步内网 GitLab 线上分支…</strong><span>目标：" + escapeHtml(repo || "all") + "</span></div>";
    }
    try {
      const res = await apiJSON("/api/platform/settings/repos/sync?repo=" + encodeURIComponent(repo || "all"), {
        method: "POST"
      });
      const msg = repo && repo !== "all"
        ? (res.ok ? ("仓库 " + repo + " 已同步最新线上分支") : ("仓库 " + repo + " 同步失败"))
        : ("同步完成：成功 " + (res.succeeded || 0) + " / " + (res.total || 0));
      toast(msg);
      pet.say(msg + "。", 8000);
      await openDatasources(false);
      const b = $("dsBanner");
      if (b) {
        b.innerHTML = "<div><strong>" + escapeHtml(msg) + "</strong><span>全部代码来自线上运行分支只读镜像</span></div>";
      }
    } catch (err) {
      toast("同步失败：" + err.message);
    }
  }

  async function openDatasources(autoTest) {
    openOverlay({
      kicker: "内置只读能力",
      title: "数据源与线上代码镜像",
      subtitle: "完全独立内置：Kibana 日志 + 内网 GitLab 线上分支 + 生产只读 MySQL（不暴露明文凭证）。",
      body: '<div class="summary-banner"><div><strong>正在读取数据源状态…</strong></div></div>'
    });
    let data;
    try {
      data = await apiJSON("/api/platform/settings/datasources");
    } catch (error) {
      els.overlayBody.innerHTML = '<div class="summary-banner"><div><strong>读取失败</strong><span>' + escapeHtml(error.message) + "</span></div></div>";
      return;
    }
    const items = data.items || [];
    state.datasources = items;
    let repoItem = null;

    const cardsHtml = items
      .map((ds) => {
        if (ds.target === "repos") repoItem = ds;
        const lines = [];
        lines.push(["类型", ds.type || "—"]);
        if (ds.services) lines.push(["监控服务", ds.services.length + " 个（" + ds.services.join("、") + "）"]);
        if (ds.window) lines.push(["巡检窗口", ds.window + (ds.slice_min ? " · " + ds.slice_min + "m 分片" : "")]);
        if (ds.target === "repos") lines.push(["镜像进度", (ds.mirrored || 0) + " / " + (ds.total || 0) + " 个仓库"]);
        if (ds.target === "database") lines.push(["只读账号", (ds.user || "—") + " · 只读会话强制开启"]);
        if (ds.alerts != null) lines.push(["归档规模", "巡检 " + formatNumber(ds.runs) + " 轮 · 告警 " + formatNumber(ds.alerts) + " 条"]);
        if (ds.endpoint) lines.push(["地址 / 路径", ds.endpoint]);

        const testBtn = ds.target && ds.target !== "archive"
          ? '<button class="event-action" type="button" data-ds-test="' + escapeHtml(ds.target) + '">测试连通</button>'
          : "";
        return (
          '<div class="ds-overlay-card"><div class="ds-overlay-head"><strong>' +
          escapeHtml(ds.name) +
          '</strong><div class="ds-overlay-right"><span class="pill-tag is-ok">' +
          escapeHtml(ds.status || "已启用") +
          "</span>" +
          testBtn +
          "</div></div>" +
          lines
            .map((r) => '<div class="demo-panel-row"><span class="k">' + escapeHtml(r[0]) + '</span><span class="v">' + escapeHtml(r[1]) + "</span></div>")
            .join("") +
          "</div>"
        );
      })
      .join("");

    const reposHtml = repoItem && repoItem.repos && repoItem.repos.length
      ? '<div class="section-title">线上分支镜像清单<span class="section-count">' +
        (repoItem.mirrored || 0) +
        "/" +
        repoItem.repos.length +
        '</span></div><div class="event-list">' +
        repoItem.repos
          .map(
            (r) =>
              '<div class="event-item"><div class="event-level">' +
              escapeHtml(r.branch) +
              '</div><div class="event-main"><div class="event-title">' +
              escapeHtml(r.name) +
              " · " +
              escapeHtml(r.desc || "") +
              '</div><div class="event-sub">' +
              (r.mirrored
                ? ("已镜像 · " + escapeHtml(r.commit_short || "—") + " · " + escapeHtml(formatDateTime(r.synced_at)))
                : "未同步（排查该服务时自动拉取，也可点击右侧手动同步）") +
              '</div></div><button class="event-action" type="button" data-repo-sync="' +
              escapeHtml(r.name) +
              '">同步</button></div>'
          )
          .join("") +
        "</div>"
      : "";

    els.overlayBody.innerHTML =
      '<div class="summary-banner" id="dsBanner"><div><strong>三路只读能力已内置</strong><span>凭证保存在本地 config/secrets.yaml 或环境变量，页面不回显明文。</span></div></div>' +
      '<div class="modal-actions" style="justify-content:flex-start;margin:16px 0">' +
      '<button class="btn-modal primary" type="button" id="dsTestAllBtn">一键测试三路连通</button>' +
      '<button class="btn-modal secondary" type="button" id="dsSyncAllBtn">同步全部线上代码</button>' +
      "</div>" +
      cardsHtml +
      reposHtml;

    $("dsTestAllBtn").addEventListener("click", () => runDatasourceTest("all"));
    $("dsSyncAllBtn").addEventListener("click", () => runRepoSync("all"));
    els.overlayBody.querySelectorAll("[data-ds-test]").forEach((btn) => {
      btn.addEventListener("click", () => runDatasourceTest(btn.getAttribute("data-ds-test")));
    });
    els.overlayBody.querySelectorAll("[data-repo-sync]").forEach((btn) => {
      btn.addEventListener("click", () => runRepoSync(btn.getAttribute("data-repo-sync")));
    });

    if (autoTest) {
      await runDatasourceTest("all");
    }
  }

  /* ---------------- 帮助面板 ---------------- */

  function openHelp() {
    const rows = [
      ["和鱼鱼日常聊天 / 问线上近况", "如「鱼鱼早上好」「今天线上稳不稳」，知情秒回且绝不误建故障案卷。"],
      ["拖拽 / 摸头戳尾 / 右键投喂哄睡", "按住可拎起鱼鱼挪位置；摸头、戳肚子、碰尾巴各有反应；右键打开投喂吧台与哄睡免打扰。"],
      ["设待办提醒 / 叮嘱小本本", "输入「16:30 提醒我看对账」或「记住周五发版重点盯 goods」，到点准时冒泡喊你。"],
      ["值班手账 / 算力小金库", "每晚 23:30 自动写《大肥鱼值班手账》，也可随时点顶栏状态胶囊查看或查 DeepSeek 余额。"],
      ["自由提问（任意具体线上故障）", "如「查一下为什么用户领不到生日积分」，直接启动四路多 Agent 只读取证排查。"],
      ["搜最近 30 分钟的 ERROR 日志 / 立即巡检", "实时检索公司 Kibana 日志，或手动触发 4h15m 日志分片巡检与 6 条对账。"],
      ["测试三路数据源 / 同步代码", "探测 Kibana、GitLab 与生产只读库连通性，增量同步线上分支镜像。"]
    ];
    openOverlay({
      kicker: "大肥鱼监控助理指南",
      title: "鱼鱼能为你做什么",
      subtitle: "线上零幻觉盯盘，平时像好朋友一样有作息、会记事、能陪聊。",
      body:
        '<div class="demo-panel-list">' +
        rows
          .map(
            (r) =>
              '<div class="demo-panel-row"><span class="k">' +
              escapeHtml(r[0]) +
              '</span><span class="v" style="font-weight:400;color:#5e6d83">' +
              escapeHtml(r[1]) +
              "</span></div>"
          )
          .join("") +
        "</div>"
    });
  }

  /* ---------------- 大肥鱼陪伴层：交接班、部位互动、右键胶囊菜单、主动搭话与手账控制台 ---------------- */

  function markUserActivity() {
    state.lastUserActivityAt = Date.now();
  }

  function sendBrowserNotification(title, body) {
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    if (!document.hidden) return;
    try {
      new Notification(title, { body: String(body || "").slice(0, 120), icon: "/static/pet/assets/avatar.png" });
    } catch (_) {}
  }

  function applyCompanionState(st, situation) {
    if (st && typeof st === "object") {
      state.companion.state = Object.assign({}, state.companion.state, st);
    }
    if (situation && typeof situation === "object") {
      state.companion.situation = situation;
    }
    const cur = state.companion.state;
    if (els.petMoodLabel) {
      els.petMoodLabel.textContent = (cur.mood_label || "鱼鱼值守中") + " · " + (cur.mood || 88) + "%";
    }
    if (els.petMoodDot) {
      els.petMoodDot.className =
        "pet-mood-dot" +
        (cur.status_tone === "alert"
          ? " is-alert"
          : cur.status_tone === "sleep"
          ? " is-sleep"
          : cur.status_tone === "hungry"
          ? " is-hungry"
          : "");
    }
    if (player) {
      const tctx = (state.companion.situation && state.companion.situation.time) || {};
      player.setContext({
        period: tctx.period || "",
        season: tctx.season || "",
        festival: tctx.festival || "",
        alertTension: (state.companion.situation && state.companion.situation.alert_tension) || "calm",
        satiety: cur.satiety,
        mood: cur.mood,
        energy: cur.energy,
        sleeping: Boolean(cur.sleeping)
      });
    }
    updateCornerStatus();
  }

  async function checkinCompanion() {
    try {
      const data = await apiJSON("/api/pet/companion/checkin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ client_tz: "Asia/Shanghai", role: state.role })
      });
      state.companion.food_menu = data.food_menu || [];
      state.companion.voice_presets = data.voice_presets || [];
      if (sfx && data.custom_sounds) sfx.setCustomSounds(data.custom_sounds);
      state.companion.todos = data.todos || [];
      state.companion.notes = data.notes || [];
      state.companion.diaries = data.diaries || [];
      state.companion.recent_chats = data.recent_chats || [];
      applyCompanionState(data.state, data.situation);

      if (data.state && typeof data.state.pos_x === "number" && typeof data.state.pos_y === "number" && player) {
        const b = player.bounds();
        const px = Math.max(b.minX, Math.min(b.maxX, data.state.pos_x));
        const py = Math.max(b.minY, Math.min(b.maxY, data.state.pos_y));
        pet.setPosition(px, py);
      }

      const w = data.welcome;
      if (w && w.text) {
        setTimeout(() => {
          if (state.cardState === "running") return;
          if (w.anim && w.anim !== "sleep-loop" && player) {
            player.playReaction(w.anim, w.ceremony ? 4600 : 3400);
          }
          pet.say(w.text, w.ceremony ? 10500 : 7200, { kind: w.kind || "speech" });
          if (w.kind !== "thought") speak(w.text);
        }, 480);
      }
    } catch (err) {
      console.warn("大肥鱼签到降级:", err);
      setTimeout(() => pet.say("值守中，我在每 4 小时盯着线上。", 3800), 420);
    }
  }

  async function refreshCompanionOverview() {
    try {
      const data = await apiJSON("/api/pet/companion/overview");
      state.companion.todos = data.todos || [];
      state.companion.notes = data.notes || [];
      state.companion.diaries = data.diaries || [];
      state.companion.recent_chats = data.recent_chats || [];
      if (data.food_menu) state.companion.food_menu = data.food_menu;
      if (data.voice_presets) state.companion.voice_presets = data.voice_presets;
      applyCompanionState(data.state, data.situation);
      return data;
    } catch (_) {
      return null;
    }
  }

  async function savePetPosition(x, y) {
    try {
      await apiJSON("/api/pet/companion/settings", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pos_x: x, pos_y: y })
      });
    } catch (_) {}
  }

  async function handleUrgentAlarmWake(ev) {
    try {
      const res = await apiJSON("/api/pet/companion/interact", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: "sleep", target: "alarm_wake" })
      });
      applyCompanionState(res.state);
      if (studio) studio.setScene("room", { puff: true });
      if (player) player.setSleeping(false, { alarmWake: true });
      chime("alert");
      const msg = res.bubble || ((ev.service || "线上") + " 冒高风险告警了，我立刻醒来开查！");
      pet.say(msg, 10000);
      speak(msg);
      sendBrowserNotification("大肥鱼惊醒报警！", msg);
    } catch (_) {}
  }

  async function onPetZoneClick(zone) {
    armVoice();
    markUserActivity();
    closePetContextMenu();
    state.activityLockUntil = Date.now() + 3800;
    const z = zone || "body";
    if (state.companion.state.sleeping) {
      playSfx("wake");
    } else if (z === "head") {
      playSfx("pat_head");
    } else if (z === "tail") {
      playSfx("pat_tail");
    } else if (z === "dizzy") {
      playSfx("pat_dizzy");
    } else {
      playSfx("pat_body");
    }
    try {
      const res = await apiJSON("/api/pet/companion/interact", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: "pat", target: zone || "body" })
      });
      applyCompanionState(res.state);
      if (res.was_sleeping && player) {
        player.setSleeping(false, { silent: false });
      } else if (player) {
        player.playReaction(res.anim, 3800);
      }
      pet.say(res.bubble, 8000);
      speak(res.bubble);
    } catch (_) {
      if (player) player.click();
      pet.say("在盯着线上呢，有事直接喊我。", 7000);
    }
  }

  async function feedPet(foodKey) {
    armVoice();
    markUserActivity();
    closePetContextMenu();
    state.activityLockUntil = Date.now() + 5200;
    try {
      const res = await apiJSON("/api/pet/companion/interact", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: "feed", target: foodKey })
      });
      applyCompanionState(res.state);
      if (player) {
        if (player.sleeping) player.setSleeping(false, { silent: true });
        player.playReaction(res.anim, 5200);
      }
      playSfx(foodKey === "fish" || foodKey === "token" ? "feed_crunch" : "feed_yum");
      pet.say(res.bubble, 9000);
      speak(res.bubble);
      toast("已投喂「" + (res.food_name || "美味") + "」，饱食度 " + res.state.satiety + "%");
    } catch (err) {
      toast("投喂失败：" + err.message);
    }
  }

  async function togglePetSleep() {
    armVoice();
    markUserActivity();
    closePetContextMenu();
    const target = state.companion.state.sleeping ? "wake" : "sleep";
    try {
      const res = await apiJSON("/api/pet/companion/interact", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: "sleep", target: target })
      });
      applyCompanionState(res.state);
      if (studio) {
        const isSleep = Boolean(res.sleeping);
        const hasClip = studio.setScene(isSleep ? "sleeping" : "room", { puff: true });
        if (!hasClip) {
          movePetToStudioAnchor(isSleep ? "bed" : "rug", "walk", isSleep ? "sleep-loop" : "idle", "sleep");
        }
      }
      if (player) {
        player.setSleeping(Boolean(res.sleeping), { playStart: Boolean(res.sleeping) });
      }
      updateCornerStatus();
      playSfx(res.sleeping ? "sleep" : "wake");
      pet.say(res.bubble, 8500);
      if (!res.sleeping) speak(res.bubble);
      toast(res.sleeping ? "鱼鱼已进入趴睡免打扰（仅高危告警会惊醒她）" : "鱼鱼已醒来恢复活泼值守");
    } catch (err) {
      toast("操作失败：" + err.message);
    }
  }

  async function checkPetBalance() {
    armVoice();
    markUserActivity();
    closePetContextMenu();
    try {
      const bal = await apiJSON("/api/pet/companion/balance");
      playSfx("coin");
      if (player && bal.anim) player.playReaction(bal.anim, 5000);
      pet.say(bal.bubble, 10000);
      speak(bal.bubble);
      const tok = (bal.today_tokens && bal.today_tokens.total_tokens) || 0;
      toast(
        bal.official_balance
          ? ("余额 " + bal.symbol + Number(bal.total_balance).toFixed(2) + " · 今日消耗 " + formatNumber(tok) + " Token")
          : ("今日智诊累计消耗 " + formatNumber(tok) + " Token")
      );
    } catch (err) {
      toast("查询小金库失败：" + err.message);
    }
  }

  async function triggerProactiveTick(manualSpeech) {
    if (state.busy || state.cardState === "running") return;
    if (!manualSpeech && state.overlayOpen) return;

    const now = Date.now();
    const idleSec = Math.round((now - state.lastUserActivityAt) / 1000);
    const mode = state.companion.state.proactive_mode || "normal";
    const minCooldownMs = state.companion.state.sleeping
      ? 110000
      : (mode === "lively" ? 52000 : 98000);

    if (!manualSpeech) {
      /* 即使未满足闲聊冷却，每轮也允许安静检查是否有到期值守待办；但若刚操作过且未到冷却，传 quiet 仅查待办 */
      const allowChat = idleSec >= 35 && (now - state.lastProactiveAt) >= minCooldownMs;
      if (!allowChat) {
        try {
          const tdData = await apiJSON("/api/pet/companion/todos");
          const pendingDue = (tdData.items || []).some(
            (item) => !item.done && item.due_at && !item.reminded_at
          );
          if (!pendingDue) return;
        } catch (_) {
          return;
        }
      }
    }

    try {
      const res = await apiJSON("/api/pet/companion/proactive", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          idle_seconds: idleSec,
          prefer_kind: manualSpeech ? "speech" : "",
          role: state.role
        })
      });
      if (!res || !res.emit || !res.text) return;
      state.lastProactiveAt = Date.now();

      if (res.kind === "todo") {
        if (state.companion.state.sleeping && player) {
          player.setSleeping(false, { silent: false });
        } else if (player && res.anim) {
          player.playReaction(res.anim, 4200);
        }
        playSfx("todo");
        pet.say(res.text, 12000, { kind: "todo" });
        speak(res.text);
        toast(res.text, 6000);
        if (res.notify_browser) sendBrowserNotification("大肥鱼待办提醒", res.text);
        return;
      }

      if (res.kind === "thought") {
        if (!state.companion.state.sleeping && res.anim && player && !document.hidden) {
          player.playReaction(res.anim, 3600);
        }
        pet.say(res.text, 6800, { kind: "thought" });
      } else {
        if (res.anim && player && !document.hidden) {
          player.playReaction(res.anim, 4200);
        }
        pet.say(res.text, 9200, { kind: "speech" });
        if (manualSpeech) speak(res.text);
      }
    } catch (_) {}
  }

  function closePetContextMenu() {
    if (els.petContextMenu && !els.petContextMenu.hidden) {
      els.petContextMenu.hidden = true;
      els.petContextMenu.innerHTML = "";
    }
  }

  function openPetContextMenu(clientX, clientY) {
    if (!els.petContextMenu) return;
    markUserActivity();
    const st = state.companion.state;
    const foods = [
      ["fish", "🐟 小鱼干"],
      ["rice", "🍚 大白饭"],
      ["token", "🪙 Token"],
      ["crab", "🦀 大闸蟹"],
      ["hotpot", "🍲 小火锅"],
      ["icecream", "🍦 冰淇淋"]
    ];

    els.petContextMenu.innerHTML =
      '<div class="pcm-head">' +
      '<img class="pcm-avatar" src="/static/pet/assets/avatar.png" alt="鱼鱼">' +
      '<div class="pcm-title-wrap"><div class="pcm-title">蓝色大肥鱼 · 鱼鱼</div>' +
      '<div class="pcm-sub">' + escapeHtml(st.mood_label || "元气值守中") + "</div></div></div>" +
      '<div class="pcm-bars">' +
      '<div class="pcm-stat"><div class="pcm-stat-row"><span>心情</span><b>' + st.mood + '%</b></div><div class="pcm-bar-track"><div class="pcm-bar-fill" style="width:' + st.mood + '%"></div></div></div>' +
      '<div class="pcm-stat"><div class="pcm-stat-row"><span>元气</span><b>' + st.energy + '%</b></div><div class="pcm-bar-track"><div class="pcm-bar-fill" style="width:' + st.energy + '%"></div></div></div>' +
      '<div class="pcm-stat"><div class="pcm-stat-row"><span>饱食</span><b>' + st.satiety + '%</b></div><div class="pcm-bar-track"><div class="pcm-bar-fill" style="width:' + st.satiety + '%"></div></div></div>' +
      "</div>" +
      '<div class="pcm-section-label">投喂吧台（点击立刻投喂）</div>' +
      '<div class="pcm-foods">' +
      foods.map((f) => '<button class="pcm-food-btn" type="button" data-pcm-feed="' + f[0] + '">' + f[1] + "</button>").join("") +
      "</div>" +
      '<div class="pcm-actions">' +
      '<button class="pcm-item" type="button" data-pcm-act="chat"><span>💬 找鱼鱼搭句话</span><span class="pcm-hint">实时态势</span></button>' +
      '<button class="pcm-item" type="button" data-pcm-act="diary"><span>📔 值班手账与心情</span><span class="pcm-hint">每日日记</span></button>' +
      '<button class="pcm-item" type="button" data-pcm-act="todos"><span>📌 叮嘱与值守待办</span><span class="pcm-hint">准点提醒</span></button>' +
      '<button class="pcm-item" type="button" data-pcm-act="balance"><span>💰 看看算力小金库</span><span class="pcm-hint">钱袋演出</span></button>' +
      '<button class="pcm-item" type="button" data-pcm-act="sleep"><span>' +
      (st.sleeping ? "🌞 叫醒鱼鱼继续活泼值班" : "😴 哄去趴睡（免打扰）") +
      '</span><span class="pcm-hint">快捷键 Z</span></button>' +
      "</div>";

    els.petContextMenu.hidden = false;
    const menuW = 294;
    const menuH = els.petContextMenu.offsetHeight || 350;
    const left = Math.max(12, Math.min(window.innerWidth - menuW - 12, clientX + 12));
    const top = Math.max(84, Math.min(window.innerHeight - menuH - 12, clientY - 30));
    els.petContextMenu.style.left = left + "px";
    els.petContextMenu.style.top = top + "px";

    els.petContextMenu.querySelectorAll("[data-pcm-feed]").forEach((btn) => {
      btn.addEventListener("click", () => feedPet(btn.getAttribute("data-pcm-feed")));
    });
    els.petContextMenu.querySelectorAll("[data-pcm-act]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const act = btn.getAttribute("data-pcm-act");
        closePetContextMenu();
        if (act === "chat") triggerProactiveTick(true);
        if (act === "diary") openCompanionConsole("diary");
        if (act === "todos") openCompanionConsole("todos");
        if (act === "balance") checkPetBalance();
        if (act === "sleep") togglePetSleep();
      });
    });
  }

  async function openCompanionConsole(activeTab) {
    closePetContextMenu();
    const tab = activeTab || "diary";
    openOverlay({
      kicker: "24h AI 监控助理搭子",
      title: "大肥鱼值班手账与生活控制台",
      subtitle: "这里记录每一天的值守日记、你的叮嘱待办和咱们平时的聊天回忆。",
      body: '<div class="summary-banner"><div><strong>正在翻开鱼鱼的小本本…</strong></div></div>'
    });

    const data = await refreshCompanionOverview();
    if (!data) {
      els.overlayBody.innerHTML = '<div class="summary-banner"><div><strong>读取失败</strong><span>请确认后端已加载陪伴接口。</span></div></div>';
      return;
    }
    const st = data.state;
    const sit = data.situation || {};
    const tctx = sit.time || {};

    const tabsHtml = [
      ["diary", "📔 值班手账 (" + (data.diaries || []).length + ")"],
      ["todos", "📌 待办与叮嘱 (" + (data.todos || []).filter((i) => !i.done).length + ")"],
      ["memory", "💬 陪伴记录 & 设置"]
    ]
      .map(
        ([k, label]) =>
          '<button class="filter-chip' +
          (k === tab ? " is-active" : "") +
          '" type="button" data-comp-tab="' +
          k +
          '">' +
          label +
          "</button>"
      )
      .join("");

    const gaugesHtml =
      '<div class="companion-gauges">' +
      '<div class="companion-gauge-card"><div class="cg-top"><span>心情 · ' + escapeHtml(st.mood_label) + "</span><strong>" + st.mood + '%</strong></div><div class="pcm-bar-track"><div class="pcm-bar-fill" style="width:' + st.mood + '%"></div></div></div>' +
      '<div class="companion-gauge-card"><div class="cg-top"><span>元气值</span><strong>' + st.energy + '%</strong></div><div class="pcm-bar-track"><div class="pcm-bar-fill" style="width:' + st.energy + '%"></div></div></div>' +
      '<div class="companion-gauge-card"><div class="cg-top"><span>饱食度</span><strong>' + st.satiety + '%</strong></div><div class="pcm-bar-track"><div class="pcm-bar-fill" style="width:' + st.satiety + '%"></div></div></div>' +
      "</div>";

    let panelHtml = "";
    if (tab === "diary") {
      const diaries = data.diaries || [];
      const listHtml = diaries.length
        ? diaries
            .map(
              (d) =>
                '<div class="diary-card">' +
                '<div class="diary-head"><strong>' + escapeHtml(d.title) + '</strong><span class="pill-tag is-ok">' + escapeHtml(d.mood_tag) + "</span></div>" +
                '<div class="diary-meta">' +
                escapeHtml(d.day) +
                " · 巡检 " + formatNumber(d.patrol_runs) + " 轮 · 告警签名 " + formatNumber(d.alert_count) +
                " 个 · 案卷 " + formatNumber(d.case_count) + " 个 · " + formatNumber(d.token_total) + " Token</div>" +
                '<div class="diary-content">' + escapeHtml(d.content) + "</div>" +
                (d.feeling ? '<div class="diary-feeling">💭 鱼鱼心绪：' + escapeHtml(d.feeling) + "</div>" : "") +
                "</div>"
            )
            .join("")
        : '<div class="summary-banner"><div><strong>还没有值班手账</strong><span>鱼鱼每晚 23:30 会自动回顾一天写手账，也可以点上方按钮让她现在动笔写一篇！</span></div></div>';

      panelHtml =
        '<div class="summary-banner" style="margin-bottom:14px"><div><strong>此刻节律：' +
        escapeHtml((tctx.weekday_zh || "") + " · " + (tctx.period_zh || "") + (tctx.festival ? " · " + tctx.festival : "")) +
        "</strong><span>今日已巡检 " + formatNumber(sit.today_runs) + " 轮，消耗 " + formatNumber((sit.today_tokens && sit.today_tokens.total_tokens) || 0) +
        " Token，累计投喂 " + formatNumber(st.feed_count) + " 次、摸摸 " + formatNumber(st.pat_count) + " 次。</span></div></div>" +
        '<div class="modal-actions" style="justify-content:flex-start;margin-bottom:16px">' +
        '<button class="btn-modal primary" type="button" id="genDiaryBtn">✍️ 让鱼鱼写/更新今日值班手账</button>' +
        '<button class="btn-modal secondary" type="button" id="feedQuickBtn">🍚 奖励一碗大白饭</button>' +
        '<button class="btn-modal secondary" type="button" id="checkBalBtn">💰 查小金库</button>' +
        "</div>" +
        listHtml;
    } else if (tab === "todos") {
      const todos = data.todos || [];
      const notes = data.notes || [];
      const todoRows = todos.length
        ? todos
            .map(
              (td) =>
                '<div class="event-item"><div class="event-level">' +
                (td.done ? "已完成" : (td.due_at ? escapeHtml(formatShortTime(td.due_at)) : "待办")) +
                '</div><div class="event-main"><div class="event-title" style="' +
                (td.done ? "text-decoration:line-through;color:#8c9bb0" : "") +
                '">' +
                escapeHtml(td.title) +
                '</div><div class="event-sub">' +
                (td.due_at ? ("提醒时间：" + escapeHtml(formatDateTime(td.due_at))) : "未设具体钟点，挂在鱼鱼备忘单上") +
                '</div></div><button class="event-action" type="button" data-todo-toggle="' + td.id + '" data-todo-done="' + (td.done ? "1" : "0") + '">' +
                (td.done ? "重开" : "完成") +
                '</button><button class="event-action" type="button" data-todo-del="' + td.id + '">删除</button></div>'
            )
            .join("")
        : '<div class="summary-banner"><div><strong>暂无值守待办</strong><span>支持自然语言钟点，如「16:30 核对订单对账」或「15分钟后看网关日志」。</span></div></div>';

      const noteRows = notes.length
        ? notes
            .map(
              (n) =>
                '<div class="event-item"><div class="event-level">' +
                (n.source === "auto" ? "鱼鱼记" : "你交代") +
                '</div><div class="event-main"><div class="event-title">' +
                escapeHtml(n.content) +
                '</div><div class="event-sub">' + escapeHtml(formatDateTime(n.created_at)) +
                '</div></div><button class="event-action" type="button" data-note-del="' + n.id + '">删</button></div>'
            )
            .join("")
        : '<div class="summary-banner"><div><strong>暂无长期叮嘱笔记</strong><span>告诉鱼鱼你的关注重点或习惯，她每次聊天都会放在心上。</span></div></div>';

      panelHtml =
        '<div class="section-title">值守待办提醒</div>' +
        '<form class="inline-add-form" id="addTodoForm"><input id="todoInput" type="text" placeholder="如：16:30 提醒我核对积分补偿 / 20分钟后看发版日志"><button class="btn-modal primary" type="submit">添加待办</button></form>' +
        '<div class="event-list" style="margin-bottom:20px">' + todoRows + "</div>" +
        '<div class="section-title">鱼鱼的小本本（长期叮嘱与记忆）</div>' +
        '<form class="inline-add-form" id="addNoteForm"><input id="noteInput" type="text" placeholder="如：周五下午发版前重点盯紧 goods 和 user 服务"><button class="btn-modal secondary" type="submit">记入小本本</button></form>' +
        '<div class="event-list">' + noteRows + "</div>";
    } else {
      const chats = data.recent_chats || [];
      const modeOpts = [
        ["lively", "活泼常聊（约 1 分钟空闲搭话）"],
        ["normal", "标准陪伴（约 2 分钟空闲搭话）"],
        ["quiet", "安静专注（仅到期提醒与告警冒泡）"]
      ];
      const chatHtml = chats.length
        ? chats
            .slice()
            .reverse()
            .map(
              (c) =>
                '<div class="chat-log-item ' + (c.role === "user" ? "is-user" : "is-pet") + '">' +
                "<strong>" + (c.role === "user" ? "我" : "🐟 鱼鱼") + "</strong> · <span style=\"font-size:11.5px;color:#7b8ca5\">" + escapeHtml(formatDateTime(c.created_at)) + "</span>" +
                "<div>" + escapeHtml(c.content) + "</div>" +
                (c.thought ? '<div class="chat-log-thought">' + escapeHtml(c.thought) + "</div>" : "") +
                "</div>"
            )
            .join("")
        : '<div class="summary-banner"><div><strong>还没有闲聊记录</strong><span>直接在底部输入框跟鱼鱼打个招呼吧！</span></div></div>';

      panelHtml =
        '<div class="ds-overlay-card" style="margin-bottom:16px"><div class="ds-overlay-head"><strong>陪伴偏好与通知开关</strong></div>' +
        '<div class="demo-panel-row"><span class="k">空闲主动搭话频率</span><span class="v">' +
        modeOpts
          .map(
            ([m, label]) =>
              '<button class="filter-chip' + (st.proactive_mode === m ? " is-active" : "") + '" type="button" data-pro-mode="' + m + '" style="margin-left:6px">' + label.split("（")[0] + "</button>"
          )
          .join("") +
        "</span></div>" +
        '<div class="demo-panel-row"><span class="k">每晚手账同步发钉钉</span><span class="v"><button class="filter-chip' +
        (st.dingtalk_persona ? " is-active" : "") +
        '" type="button" id="toggleDingPersonaBtn">' +
        (st.dingtalk_persona ? "已开启（鱼鱼口吻）" : "未开启") +
        "</button></span></div>" +
        '<div class="demo-panel-row"><span class="k">浏览器后台桌面通知</span><span class="v"><button class="filter-chip" type="button" id="reqBrowserNotifyBtn">' +
        (("Notification" in window && Notification.permission === "granted") ? "已授权开启" : "点击授权开启") +
        "</button></span></div></div>" +
        '<div class="section-title">最近陪伴对话记忆</div>' +
        chatHtml;
    }

    els.overlayBody.innerHTML =
      gaugesHtml +
      '<div class="toolbar-row" style="margin-bottom:16px">' + tabsHtml + "</div>" +
      panelHtml;

    els.overlayBody.querySelectorAll("[data-comp-tab]").forEach((btn) => {
      btn.addEventListener("click", () => openCompanionConsole(btn.getAttribute("data-comp-tab")));
    });

    const genBtn = $("genDiaryBtn");
    if (genBtn) {
      genBtn.addEventListener("click", async () => {
        genBtn.disabled = true;
        genBtn.textContent = "鱼鱼正在奋笔疾书…";
        try {
          await apiJSON("/api/pet/companion/diaries/generate", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ push_dingtalk: false })
          });
          toast("今日《大肥鱼值班手账》已写好！");
          await openCompanionConsole("diary");
        } catch (err) {
          toast("写手账失败：" + err.message);
          genBtn.disabled = false;
        }
      });
    }
    const feedBtn = $("feedQuickBtn");
    if (feedBtn) {
      feedBtn.addEventListener("click", async () => {
        await feedPet("rice");
        await openCompanionConsole("diary");
      });
    }
    const balBtn = $("checkBalBtn");
    if (balBtn) {
      balBtn.addEventListener("click", () => {
        closeOverlay();
        checkPetBalance();
      });
    }

    const todoForm = $("addTodoForm");
    if (todoForm) {
      todoForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const val = ($("todoInput").value || "").trim();
        if (!val) return;
        await apiJSON("/api/pet/companion/todos", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: val })
        });
        toast("鱼鱼已记下待办提醒");
        await openCompanionConsole("todos");
      });
    }
    els.overlayBody.querySelectorAll("[data-todo-toggle]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.getAttribute("data-todo-toggle");
        const curDone = btn.getAttribute("data-todo-done") === "1";
        await apiJSON("/api/pet/companion/todos/" + id, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ done: !curDone })
        });
        await openCompanionConsole("todos");
      });
    });
    els.overlayBody.querySelectorAll("[data-todo-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await apiJSON("/api/pet/companion/todos/" + btn.getAttribute("data-todo-del"), { method: "DELETE" });
        await openCompanionConsole("todos");
      });
    });

    const noteForm = $("addNoteForm");
    if (noteForm) {
      noteForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const val = ($("noteInput").value || "").trim();
        if (!val) return;
        await apiJSON("/api/pet/companion/notes", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content: val })
        });
        toast("已记入鱼鱼的小本本");
        await openCompanionConsole("todos");
      });
    }
    els.overlayBody.querySelectorAll("[data-note-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await apiJSON("/api/pet/companion/notes/" + btn.getAttribute("data-note-del"), { method: "DELETE" });
        await openCompanionConsole("todos");
      });
    });

    els.overlayBody.querySelectorAll("[data-pro-mode]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await apiJSON("/api/pet/companion/settings", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ proactive_mode: btn.getAttribute("data-pro-mode") })
        });
        toast("已更新鱼鱼主动搭话节奏");
        await openCompanionConsole("memory");
      });
    });
    const dingBtn = $("toggleDingPersonaBtn");
    if (dingBtn) {
      dingBtn.addEventListener("click", async () => {
        await apiJSON("/api/pet/companion/settings", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ dingtalk_persona: !st.dingtalk_persona })
        });
        await openCompanionConsole("memory");
      });
    }
    const notifyBtn = $("reqBrowserNotifyBtn");
    if (notifyBtn) {
      notifyBtn.addEventListener("click", async () => {
        if (!("Notification" in window)) {
          toast("当前浏览器不支持桌面通知");
          return;
        }
        const perm = await Notification.requestPermission();
        toast(perm === "granted" ? "已开启浏览器后台通知" : "未授予桌面通知权限");
        await openCompanionConsole("memory");
      });
    }
  }

  /* ---------------- 事件绑定 ---------------- */

  function bindUi() {
    if (els.muteButton) els.muteButton.addEventListener("click", () => toggleMute());
    if (els.dutyButton) els.dutyButton.addEventListener("click", () => openStrategy());
    if (els.envButton) els.envButton.addEventListener("click", () => openDatasources(false));
    if (els.petMoodBtn) els.petMoodBtn.addEventListener("click", () => openCompanionConsole("diary"));
    if (els.avatarButton) els.avatarButton.addEventListener("click", () => openCompanionConsole("diary"));
    if (els.studioCornerPill) els.studioCornerPill.addEventListener("click", () => openCompanionConsole("diary"));
    if (els.evidenceButton) els.evidenceButton.addEventListener("click", () => openEvidence());
    if (els.logsButton) {
      els.logsButton.addEventListener("click", () =>
        openLogs({ level: "ERROR", range: "30m", service: state.context.service || "" })
      );
    }
    if (els.quickRow) {
      els.quickRow.addEventListener("click", (event) => {
        const chip = event.target.closest("[data-command]");
        if (!chip) return;
        submitChat(chip.getAttribute("data-command"));
      });
    }
    els.composer.addEventListener("submit", (event) => {
      event.preventDefault();
      const value = els.chatInput.value;
      els.chatInput.value = "";
      submitChat(value);
    });
    els.micButton.addEventListener("click", startVoiceInput);
    els.overlayClose.addEventListener("click", closeOverlay);
    els.overlayScrim.addEventListener("click", closeOverlay);
    document.addEventListener("pointerdown", (event) => {
      markUserActivity();
      if (els.petContextMenu && !els.petContextMenu.hidden && !event.target.closest("#petContextMenu")) {
        closePetContextMenu();
      }
    });
    document.addEventListener("keydown", (event) => {
      markUserActivity();
      if (event.key === "Escape") {
        closePetContextMenu();
        if (state.overlayOpen) closeOverlay();
        return;
      }
      const tag = (event.target && event.target.tagName) || "";
      if ((event.key === "z" || event.key === "Z") && !/INPUT|TEXTAREA|SELECT/.test(tag) && !event.metaKey && !event.ctrlKey) {
        togglePetSleep();
      }
    });
    document.addEventListener("visibilitychange", () => {
      if (!player) return;
      if (document.hidden) {
        player.hold("hidden");
      } else {
        player.release("hidden");
        refreshLive(true);
        checkinCompanion();
      }
    });
    document.addEventListener(
      "pointerdown",
      () => {
        armVoice();
      },
      { once: true }
    );
    applyMuteUi();
  }

  function startVoiceInput() {
    armVoice();
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      toast("当前浏览器不支持语音输入，可以直接打字。");
      return;
    }
    if (recognition) {
      try {
        recognition.stop();
      } catch (_) {}
      recognition = null;
      return;
    }
    recognition = new SR();
    recognition.lang = "zh-CN";
    recognition.interimResults = false;
    recognition.maxAlternatives = 1;
    recognition.onresult = (event) => {
      const text = event.results && event.results[0] && event.results[0][0]
        ? event.results[0][0].transcript
        : "";
      recognition = null;
      if (text) {
        els.chatInput.value = text;
        submitChat(text);
      }
    };
    recognition.onerror = () => {
      recognition = null;
      toast("语音识别没有结果，可以打字。");
    };
    recognition.onend = () => {
      recognition = null;
    };
    try {
      recognition.start();
      toast("正在听…");
    } catch (_) {
      recognition = null;
      toast("语音输入启动失败，可以打字。");
    }
  }

  /* ---------------- 初始化 ---------------- */

  function setupBrowserScope() {
    const ua = navigator.userAgent;
    const isSafari = /Safari\//.test(ua) && !/Chrome\/|Chromium\/|CriOS\/|Edg\//.test(ua);
    if (!isSafari) return;
    document.documentElement.classList.add("is-safari");
    els.browserTip.hidden = false;
  }

  async function init() {
    setupBrowserScope();
    if (AUDIO_ENABLED && window.PetSfx) {
      sfx = new window.PetSfx({
        getAudioContext: ensureAudio,
        isMuted: () => state.muted
      });
    }
    bindUi();
    if (window.PetStudio && els.studioViewport) {
      studio = new window.PetStudio({
        viewport: els.studioViewport,
        stage: els.studioStage,
        bgImg: els.studioBgImg,
        sceneVideo: els.studioSceneVideo,
        sceneImg: els.studioSceneImg,
        propsLayer: els.studioPropsLayer,
        bubbleCanvas: els.bubbleCanvas,
        petLayer: els.petLayer,
        onPropClick: (prop) => {
          if (prop && prop.prompt) submitChat(prop.prompt);
        }
      });
      window.__petStudio = studio;
    }
    pet = new window.PetRuntime({
      anchor: els.petAnchor,
      stage: els.petStage,
      videoA: els.petVideoA,
      videoB: els.petVideoB,
      bubble: els.petBubble,
      bubbleText: els.petBubbleText,
      bubbleLayer: els.petLayer,
      bubbleObstacles: () => (els.alertCard ? [els.alertCard] : []),
      onEnded: () => {
        updateDebugPanel();
      }
    });
    player = buildPlayer();
    if (player) player.start();
    buildDebugPanel();
    window.__petRuntime = pet;
    window.__petPlayer = player;

    if (studio) {
      await studio.load(state.role);
    }
    await Promise.all([refreshLive(false), checkinCompanion()]);
    updateCornerStatus();

    state.pollTimer = setInterval(() => {
      if (!document.hidden && !state.overlayOpen) {
        refreshLive(true);
      }
    }, POLL_INTERVAL_MS);

    state.proactiveTimer = setInterval(() => {
      triggerProactiveTick(false);
    }, 24000);
  }

  init();
})();
