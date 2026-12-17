/* AIO 智诊 /pet 角色自主生活与桌宠物理交互调度器。
 * 能力覆盖：
 * 1. 作息 × 三餐饭点 × 四季 × 节日 × 线上告警紧张度 动态动作权重引擎（盘活全部 115 段素材）。
 * 2. 睡眠免打扰模式（sleep-loop 持续趴睡 + 高风险告警 doze-startle 瞬间惊醒）。
 * 3. 鼠标拖拽悬空（drag-hold.webm）+ 弹簧阻尼落地 + 位置保存回调。
 * 4. 头部 / 身体 / 尾巴 分部位点击识别 + 连续快戳眩晕彩蛋（bump-dizzy）。
 * 5. 精准指针穿透保护：鼠标指向底层按钮、输入框、卡片或右键菜单时零阻挡穿透。
 */
(function () {
  "use strict";

  /* 日常好朋友气泡与思维链心声（嘴上干脆不卖萌，动作刻意多做可爱表现）。 */
  const PLAY_BUBBLES = [
    { text: "8 个服务都在视线里，先活动一下筋骨。", thought: false },
    { text: "转个圈活动一下，省得盯盘盯僵了。", thought: false },
    { text: "你忙你的，线上风吹草动我帮你看着。", thought: false },
    { text: "吹几个泡泡放松一下，大盘状态我都盯着。", thought: false },
    { text: "右键点我可以投喂、记待办或者翻值班手账。", thought: false },
    { text: "走两步巡逻一下桌面边界。", thought: false },
    { text: "今天算力也省得挺到位。", thought: false },
    { text: "（风平浪静的时段，顺便偷偷伸个懒腰。）", thought: true },
    { text: "（盯盘笔记：日志流速还算稳，没见新慢查询。）", thought: true },
    { text: "（不知道今天能不能混到一顿大白饭或者大闸蟹。）", thought: true },
    { text: "（嘴上不说，其实还挺喜欢在这儿陪着一起上班。）", thought: true }
  ];

  const ACTION_SPECIFIC_BUBBLES = {
    "brush-teeth": { text: "早班先把牙刷干净，准备盯早高峰。", thought: false },
    "breakfast": { text: "吃饱早饭才有力气盯早高峰日志。", thought: false },
    "lunch": { text: "到午饭点了，你也别光顾着敲代码，记得按时吃。", thought: false },
    "dinner": { text: "晚饭时间到，干完这碗继续值晚班。", thought: false },
    "wait-meal": { text: "（到饭点了，有点馋大白饭。）", thought: true },
    "eat-rice": { text: "干一碗大白饭，吃饱干活不迷糊。", thought: false },
    "eat-token": { text: "补一颗 Token，推理状态拉满。", thought: false },
    "crab": { text: "加个餐吃只大闸蟹，线上继续稳住。", thought: false },
    "hotpot": { text: "天冷涮个小火锅，边吃边盯大盘。", thought: false },
    "yawn": { text: "有点犯困，揉揉眼睛接着看日志。", thought: false },
    "nap": { text: "（原地眯三秒，耳朵还竖着听告警。）", thought: true },
    "coding": { text: "（敲两下键盘，顺手复盘一下线上代码分支。）", thought: true },
    "note-taking": { text: "把刚才巡检的小细节记到值班本上。", thought: false },
    "deep-think": { text: "（思考中：怎么能更快抓出隐藏异常。）", thought: true },
    "cute-dance": { text: "活动一下四肢，别总盯着屏幕发呆。", thought: false },
    "swing-dance": { text: "趁没新告警跳两步放松一下。", thought: false },
    "bubbles": { text: "吐几个泡泡解解闷，监控没漏。", thought: false },
    "bloom": { text: "给枯燥的监控面板添点绿色。", thought: false },
    "butterfly": { text: "今天桌面上居然挺热闹。", thought: false },
    "cat": { text: "趁空隙撸两把猫，立马回血。", thought: false },
    "sneak-snack": { text: "顺手垫口零食，没耽误盯盘。", thought: false },
    "snowman": { text: "冬天就该顺手堆个雪人。", thought: false },
    "christmas-tree": { text: "给值守桌面摆棵圣诞树应个景。", thought: false },
    "leaves": { text: "秋天落叶有点多，差点被埋住。", thought: false }
  };

  /* 基础玩耍动作池：专门抽出高萌动作池 cuteShow，提高卖萌反差出场率 */
  const BASE_GROUPS = {
    cuteShow: [
      "cute-dance", "swing-dance", "maid-dance", "spin", "bubbles",
      "butterfly", "bloom", "cat", "animals", "balloon",
      "swing", "hobby-horse", "sneak-snack", "mirror", "dress-up",
      "hum", "stretch", "click-joy", "click-shy", "click-tickle", "click-pout", "wave"
    ],
    mini: [
      "hum", "stretch", "desk-tap", "squat", "spin",
      "sneak-snack", "tail-slap", "mirror", "dress-up", "note-taking", "coding"
    ],
    fun: [
      "rubik", "toy-car", "bubbles", "jump-grab", "game-rage", "violin", "whale",
      "maid-dance", "swing-dance", "cute-dance", "balloon", "animals", "gift", "dove",
      "card-magic", "spinning-top", "flute", "cat", "hobby-horse",
      "juggle", "shuttlecock", "gomoku", "swing"
    ],
    morning: ["brush-teeth", "stretch", "yawn", "breakfast", "mirror", "spin"],
    meal: [
      "wait-meal", "eat-rice", "eat-bowl", "eat-ball", "snack-bite", "eat-token",
      "lunch", "dinner", "crab", "candied-fruit", "noodles", "hotpot", "what-to-eat"
    ],
    night: ["yawn", "nap", "doze-startle", "deep-think", "hum", "stretch", "bubbles"],
    alertFocus: ["note-taking", "coding", "deep-think", "desk-tap", "pace", "whisper-screen"],
    spring: ["kite", "bloom", "butterfly", "qingtuan"],
    summer: ["fan", "water-gun", "ice-cream", "watermelon", "zongzi"],
    autumn: ["leaves", "crab", "mooncake", "chrysanthemum", "chongyang-cake"],
    winter: ["snowman", "hotpot", "tangyuan", "dumpling", "candied-fruit"]
  };

  const FESTIVAL_ACTIONS = {
    "春节": ["fu-char", "red-envelope", "fireworks", "lion-dance", "dumpling", "rice-cake"],
    "除夕": ["fu-char", "red-envelope", "fireworks", "dumpling"],
    "元宵节": ["tangyuan", "sky-lantern", "fireworks", "lion-dance"],
    "清明": ["qingtuan", "kite", "bloom"],
    "端午节": ["zongzi", "river-lantern"],
    "七夕": ["needle", "river-lantern", "sky-lantern", "bloom"],
    "中秋节": ["mooncake", "sky-lantern", "river-lantern"],
    "重阳节": ["chongyang-cake", "chrysanthemum"],
    "万圣节": ["pumpkin", "ghost", "candied-fruit"],
    "腊八节": ["porridge", "dumpling"],
    "冬至": ["dumpling", "tangyuan", "snowman", "hotpot"],
    "平安夜": ["christmas-tree", "gift", "snowman"],
    "圣诞节": ["christmas-tree", "gift", "snowman", "fireworks"],
    "元旦": ["fireworks", "red-envelope", "gift"]
  };

  const MOVE_ACTIONS = [
    { name: "walk", weight: 50 },
    { name: "trot", weight: 18 },
    { name: "dash", weight: 14 },
    { name: "float-step", weight: 12 },
    { name: "turn-run", weight: 6 }
  ];

  const NIGHT_MOVE_ACTIONS = [
    { name: "walk", weight: 58 },
    { name: "float-step", weight: 32 },
    { name: "trot", weight: 10 }
  ];

  const TURN_MS = 1600;
  const TURN_FLIP_MS = 800;

  const POSE_EDGE_ACTIONS = new Set([
    "snack-bite", "leaves", "dinner", "bloom", "spinning-top", "game-rage"
  ]);
  const POSE_EDGE_PAUSE_MS = 200;

  const CLICK_ACTIONS = [
    "wave", "click-joy", "click-shy", "click-pout", "click-tickle", "bump-dizzy", "drag-hold"
  ];

  const KINDS = [
    { id: "perform", weight: 48 },
    { id: "wander", weight: 28 },
    { id: "wanderPlay", weight: 24 }
  ];

  const OBSTACLE_SELECTOR =
    "button, input, textarea, select, a, .alert-card, .composer, .studio-prop, .studio-corner-pill, #petDebugPanel, #petContextMenu";

  function pickWeighted(items) {
    const total = items.reduce((sum, item) => sum + item.weight, 0);
    let roll = Math.random() * total;
    for (const item of items) {
      if (roll <= item.weight) return item;
      roll -= item.weight;
    }
    return items[items.length - 1];
  }

  function pickOne(list, avoid) {
    if (!list || !list.length) return "idle";
    const pool = list.length > 1 ? list.filter((item) => item !== avoid) : list;
    return pool[Math.floor(Math.random() * pool.length)];
  }

  function inferLocalTimeContext() {
    const now = new Date();
    const hm = now.getHours() * 60 + now.getMinutes();
    let period = "afternoon";
    if (hm >= 420 && hm < 570) period = "morning";
    else if (hm >= 680 && hm <= 810) period = "lunch";
    else if (hm >= 1040 && hm <= 1170) period = "dinner";
    else if (hm >= 1170 && hm < 1380) period = "evening";
    else if (hm >= 1380 || hm < 420) period = "night";

    const m = now.getMonth() + 1;
    let season = "winter";
    if (m >= 3 && m <= 5) season = "spring";
    else if (m >= 6 && m <= 8) season = "summer";
    else if (m >= 9 && m <= 11) season = "autumn";

    return { period: period, season: season };
  }

  class PetPlay {
    constructor(options) {
      this.runtime = options.runtime;
      this.hit = options.hit;
      this.topbar = options.topbar || document.querySelector(".topbar");
      this.isBlocked = options.isBlocked || function () { return false; };
      this.onChange = options.onChange || null;
      this.onZoneClick = options.onZoneClick || null;
      this.onContextMenu = options.onContextMenu || null;
      this.onDragStart = options.onDragStart || null;
      this.onDragEnd = options.onDragEnd || null;

      this.reasons = new Set();
      this.running = false;
      this.sleeping = false;
      this.dragging = false;
      this.context = {
        period: "",
        season: "",
        festival: "",
        alertTension: "calm",
        satiety: 82,
        mood: 88,
        energy: 90
      };

      this.token = 0;
      this.timer = null;
      this.clickTimer = null;
      this.previewTimer = null;
      this.hitTimer = null;
      this.lastKind = "";
      this.lastPlay = "";
      this.lastMove = "";
      this.lastClick = "";
      this.lastBubble = "";
      this.action = "idle";

      this.pointerX = -1;
      this.pointerY = -1;
      this.clickStamps = [];
      this._dragState = null;

      this._bindPointerTracking();
      this._bindDragAndZones();
    }

    setContext(patch) {
      if (!patch || typeof patch !== "object") return;
      Object.assign(this.context, patch);
      if (typeof patch.sleeping === "boolean" && patch.sleeping !== this.sleeping) {
        this.setSleeping(patch.sleeping, { silent: true });
      }
    }

    setSleeping(flag, opts) {
      const options = opts || {};
      const next = Boolean(flag);
      this.sleeping = next;
      if (next) {
        this.hold("sleep");
        this.action = "sleep-loop";
        if (options.playStart) {
          this.runtime.play("sleep-start", { restart: true, loop: false, autoIdle: false, reason: "sleep" })
            .then(() => this.runtime.whenEnded("sleep-start", 4200))
            .then(() => {
              if (this.sleeping) {
                this.runtime.play("sleep-loop", { restart: true, loop: true, reason: "sleep" });
              }
            });
        } else {
          this.runtime.play("sleep-loop", { restart: !options.silent, loop: true, reason: "sleep" });
        }
      } else {
        const wasSleeping = this.reasons.has("sleep");
        this.reasons.delete("sleep");
        if (options.alarmWake) {
          this.hold("wake-anim");
          this.action = "doze-startle";
          this.runtime.play("doze-startle", { restart: true, loop: false, autoIdle: true, reason: "business" });
          setTimeout(() => this.release("wake-anim"), 3400);
        } else if (wasSleeping && !options.silent) {
          this.hold("wake-anim");
          this.action = "sleep-end";
          this.runtime.play("sleep-end", { restart: true, loop: false, autoIdle: true, reason: "sleep" });
          setTimeout(() => this.release("wake-anim"), 2800);
        } else if (this.running && this.reasons.size === 0) {
          this.runtime.play("idle", { reason: "wake" });
          this.schedule(1600);
        }
      }
      this.notify();
    }

    isPaused() {
      return this.reasons.size > 0;
    }

    start() {
      if (this.running) return;
      this.running = true;
      this.schedule(this.nextDelay());
      this.startHitGuard();
    }

    stop() {
      this.running = false;
      this.token += 1;
      if (this.timer) clearTimeout(this.timer);
      this.timer = null;
      this.runtime.stopMove();
      if (this.hitTimer) clearInterval(this.hitTimer);
      this.hitTimer = null;
    }

    reset() {
      this.reasons.clear();
      this.sleeping = false;
      this.token += 1;
      if (this.timer) clearTimeout(this.timer);
      this.timer = null;
      if (this.clickTimer) clearTimeout(this.clickTimer);
      this.clickTimer = null;
      if (this.previewTimer) clearTimeout(this.previewTimer);
      this.previewTimer = null;
      this.action = "idle";
      this.notify();
      if (this.running) this.schedule(this.nextDelay());
    }

    hold(reason) {
      const why = reason || "manual";
      this.reasons.add(why);
      this.stopCurrent(why);
      this.notify();
    }

    release(reason) {
      this.reasons.delete(reason || "manual");
      this.notify();
      if (this.running && this.reasons.size === 0) {
        if (this.sleeping) {
          this.setSleeping(true, { silent: true });
        } else {
          this.schedule(1400 + Math.random() * 1800);
        }
      }
    }

    nextDelay() {
      const local = inferLocalTimeContext();
      const period = this.context.period || local.period;
      if (period === "night") {
        return 7500 + Math.random() * 8000;
      }
      return 3200 + Math.random() * 4600;
    }

    schedule(delay) {
      if (!this.running) return;
      if (this.timer) clearTimeout(this.timer);
      this.timer = setTimeout(() => this.tick(), Math.max(200, delay));
    }

    notify() {
      if (typeof this.onChange === "function") this.onChange();
    }

    tick() {
      this.timer = null;
      if (!this.running) return;
      if (this.sleeping || this.isPaused() || document.hidden || this.isBlocked()) {
        this.schedule(1500 + Math.random() * 1600);
        return;
      }
      const kind = this.pickKind();
      this.lastKind = kind;
      this.exec(kind);
    }

    pickKind() {
      const local = inferLocalTimeContext();
      const period = this.context.period || local.period;
      let weights = KINDS;
      if (period === "night" || this.context.alertTension === "high") {
        weights = [
          { id: "perform", weight: 68 },
          { id: "wander", weight: 18 },
          { id: "wanderPlay", weight: 14 }
        ];
      }
      const pool = weights.filter((item) => item.id !== this.lastKind);
      return pickWeighted(pool).id;
    }

    /* 动态权重池：日常刻意高占比展示可爱卖萌动作，只在真正跑案卷排查时切工作动作。 */
    pickPlay() {
      const local = inferLocalTimeContext();
      const period = this.context.period || local.period;
      const season = this.context.season || local.season;
      const festival = this.context.festival || "";
      const tension = this.context.alertTension || "calm";
      const hungry = Number(this.context.satiety || 80) < 46;

      if (tension === "high") {
        const tenseGroups = [
          { weight: 56, actions: BASE_GROUPS.cuteShow },
          { weight: 24, actions: BASE_GROUPS.alertFocus },
          { weight: 20, actions: hungry ? BASE_GROUPS.meal : BASE_GROUPS.fun }
        ];
        return pickOne(pickWeighted(tenseGroups).actions, this.lastPlay);
      }

      const groups = [
        { weight: period === "night" ? 28 : 54, actions: BASE_GROUPS.cuteShow },
        { weight: 14, actions: BASE_GROUPS.mini },
        { weight: period === "night" ? 10 : 20, actions: BASE_GROUPS.fun }
      ];

      if (period === "morning") {
        groups.push({ weight: 26, actions: BASE_GROUPS.morning });
      } else if (period === "lunch" || period === "dinner" || hungry) {
        groups.push({ weight: 32, actions: BASE_GROUPS.meal });
      } else if (period === "night") {
        groups.push({ weight: 38, actions: BASE_GROUPS.night });
      } else {
        groups.push({ weight: 10, actions: BASE_GROUPS.meal });
      }

      if (BASE_GROUPS[season]) {
        groups.push({ weight: 14, actions: BASE_GROUPS[season] });
      }
      if (festival && FESTIVAL_ACTIONS[festival]) {
        groups.push({ weight: 28, actions: FESTIVAL_ACTIONS[festival] });
      }

      const chosenGroup = pickWeighted(groups);
      return pickOne(chosenGroup.actions, this.lastPlay);
    }

    pickMove() {
      const local = inferLocalTimeContext();
      const period = this.context.period || local.period;
      const base = period === "night" ? NIGHT_MOVE_ACTIONS : MOVE_ACTIONS;
      const pool = base.length > 1 ? base.filter((item) => item.name !== this.lastMove) : base;
      return pickWeighted(pool).name;
    }

    pickClick() {
      return pickOne(CLICK_ACTIONS, this.lastClick);
    }

    pickBubble(actionName) {
      if (actionName && ACTION_SPECIFIC_BUBBLES[actionName] && Math.random() < 0.72) {
        return ACTION_SPECIFIC_BUBBLES[actionName];
      }
      const pool = PLAY_BUBBLES.filter((item) => item.text !== this.lastBubble);
      return pool[Math.floor(Math.random() * pool.length)] || PLAY_BUBBLES[0];
    }

    bounds() {
      const rect = this.hit.getBoundingClientRect();
      const width = rect.width || 300;
      const height = rect.height || 380;
      const studioMode = document.body.classList.contains("studio-mode");
      if (studioMode) {
        const minX = Math.max(12, Math.round(window.innerWidth * 0.10));
        const maxX = Math.max(minX, Math.round(window.innerWidth * 0.88 - width));
        const deskTop = Math.round(window.innerHeight * 0.80);
        const minY = Math.max(36, Math.round(window.innerHeight * 0.24));
        const maxY = Math.max(minY, Math.min(window.innerHeight - height - 28, deskTop - height + 40));
        return { minX: minX, maxX: maxX, minY: minY, maxY: maxY, width: width, height: height };
      }
      const topbarBottom = this.topbar ? this.topbar.getBoundingClientRect().bottom : 76;
      const minX = 6;
      const maxX = Math.max(minX, window.innerWidth - width - 6);
      const minY = Math.min(topbarBottom + 8, Math.max(0, window.innerHeight - height - 6));
      const maxY = Math.max(minY, window.innerHeight - height - 6);
      return { minX: minX, maxX: maxX, minY: minY, maxY: maxY, width: width, height: height };
    }

    /* 自主漫游目标点：在工作室地毯与开阔地板区间内活动，不挡前景书桌与右上墙面图标。 */
    randomTarget() {
      const b = this.bounds();
      if (document.body.classList.contains("studio-mode")) {
        const rugMinX = Math.max(b.minX, Math.round(window.innerWidth * 0.24));
        const rugMaxX = Math.min(b.maxX, Math.round(window.innerWidth * 0.72 - b.width * 0.4));
        const spanX = Math.max(40, rugMaxX - rugMinX);
        const rugMinY = Math.max(b.minY, Math.round(b.minY + (b.maxY - b.minY) * 0.45));
        return {
          x: rugMinX + Math.random() * spanX,
          y: rugMinY + Math.random() * Math.max(20, b.maxY - rugMinY)
        };
      }
      const card = document.getElementById("alertCard");
      const cardRect = card && card.getAttribute("aria-hidden") !== "true" ? card.getBoundingClientRect() : null;
      for (let attempt = 0; attempt < 6; attempt += 1) {
        const candidate = {
          x: b.minX + Math.random() * (b.maxX - b.minX),
          y: b.minY + Math.random() * (b.maxY - b.minY)
        };
        if (!cardRect || !cardRect.width) return candidate;
        const centerX = candidate.x + b.width * 0.5;
        if (centerX < cardRect.left + 40 || centerX > cardRect.right - 20) {
          return candidate;
        }
      }
      return {
        x: b.minX + Math.random() * Math.max(40, (b.maxX - b.minX) * 0.45),
        y: b.minY + Math.random() * (b.maxY - b.minY)
      };
    }

    async exec(kind) {
      const token = ++this.token;
      if (kind === "perform") {
        const name = this.pickPlay();
        await this.performPlay(name, token);
      } else if (kind === "wander") {
        const ok = await this.walkTo(this.randomTarget(), token);
        if (ok) this.afterAction(token);
      } else {
        const ok = await this.walkTo(this.randomTarget(), token);
        if (ok && token === this.token) {
          const name = this.pickPlay();
          await this.performPlay(name, token);
        }
      }
      if (token !== this.token) return;
      this.schedule(this.nextDelay());
    }

    afterAction(token) {
      if (token !== this.token) return;
      this.runtime.play("idle");
      this.action = "idle";
      this.notify();
    }

    sleep(ms) {
      return new Promise((resolve) => setTimeout(resolve, ms));
    }

    async walkTo(target, token) {
      const fromX = this.runtime.visibleX;
      const fromY = this.runtime.visibleY;
      const dx = target.x - fromX;
      const dy = target.y - fromY;
      const distance = Math.sqrt(dx * dx + dy * dy);
      if (distance < 24) return true;

      const direction = Math.abs(dx) < 12 ? this.runtime.facing : dx > 0 ? "right" : "left";
      if (direction !== this.runtime.facing) {
        this.action = "turn";
        this.notify();
        await this.runtime.play("turn", {
          restart: true,
          loop: false,
          autoIdle: false,
          reason: "turn"
        });
        if (token !== this.token) return false;
        await this.sleep(TURN_FLIP_MS);
        if (token !== this.token) return false;
        this.runtime.setFacing(direction);
        await this.sleep(TURN_MS - TURN_FLIP_MS);
        if (token !== this.token) return false;
      }

      const move = this.pickMove();
      this.lastMove = move;
      this.action = move;
      this.notify();
      const started = await this.runtime.play(move, {
        restart: true,
        loop: true,
        reason: "walk"
      });
      if (token !== this.token) return false;
      if (!started) {
        this.action = "idle";
        this.notify();
        return false;
      }

      const leadIn = this.runtime.leadInOf(move) - this.runtime.currentTime * 1000;
      if (leadIn > 0) await this.sleep(leadIn);
      if (token !== this.token) return false;

      const speed = this.runtime.speedOf(move);
      return this.runtime.moveToAtSpeed(target.x, target.y, speed);
    }

    async performPlay(name, token) {
      this.lastPlay = name;
      this.action = name;
      this.notify();
      if (Math.random() < 0.34) {
        const picked = this.pickBubble(name);
        this.lastBubble = picked.text;
        this.runtime.say(picked.text, 4000 + Math.random() * 1800, {
          kind: picked.thought ? "thought" : "speech"
        });
      }
      if (POSE_EDGE_ACTIONS.has(name)) {
        await this.runtime.play("idle", { reason: "play-edge" });
        await this.sleep(POSE_EDGE_PAUSE_MS);
        if (token !== this.token) return;
      }
      const started = await this.runtime.play(name, {
        restart: true,
        loop: false,
        autoIdle: false,
        reason: "play"
      });
      if (token !== this.token) return;
      if (!started) {
        this.action = "idle";
        this.notify();
        return;
      }
      const runtimeToken = this.runtime.token;
      const durationMs = this.runtime.currentDuration > 0
        ? Math.max(1000, this.runtime.currentDuration * 1000)
        : 12000;
      const ended = await this.runtime.whenEnded(name, durationMs + 2000);
      if (token !== this.token) return;
      if (!ended && this.runtime.token !== runtimeToken) return;
      if (!ended && this.runtime.current !== name) return;
      if (POSE_EDGE_ACTIONS.has(name)) {
        await this.runtime.play("idle", { reason: "play-edge" });
        await this.sleep(POSE_EDGE_PAUSE_MS);
        if (token !== this.token) return;
      }
      await this.runtime.play(this.sleeping ? "sleep-loop" : "idle", { reason: "scheduler" });
      this.action = this.sleeping ? "sleep-loop" : "idle";
      this.notify();
    }

    playReaction(name, holdMs) {
      const target = name || this.pickClick();
      this.lastClick = target;
      this.hold("click");
      this.action = target;
      this.runtime.play(target, { restart: true, loop: false, autoIdle: false, reason: "click" });
      this.notify();
      if (this.clickTimer) clearTimeout(this.clickTimer);
      this.clickTimer = setTimeout(() => {
        if (this.runtime.current === target) {
          const back = this.sleeping ? "sleep-loop" : "idle";
          this.runtime.play(back, { loop: this.sleeping, reason: "click" });
          this.action = back;
        }
        this.release("click");
      }, Math.max(1800, Number(holdMs) || 3600));
    }

    /* 兼容既有直接 click() 调用 */
    click(preferredAnim) {
      this.playReaction(preferredAnim || this.pickClick(), 3600);
    }

    preview(name, ms) {
      this.hold("debug");
      this.action = name;
      this.runtime.play(name, { restart: true, loop: false, autoIdle: false, reason: "user" });
      this.notify();
      if (this.previewTimer) clearTimeout(this.previewTimer);
      this.previewTimer = setTimeout(() => {
        if (this.runtime.current === name) {
          const back = this.sleeping ? "sleep-loop" : "idle";
          this.runtime.play(back, { loop: this.sleeping, reason: "user" });
          this.action = back;
        }
        this.release("debug");
      }, Math.max(1200, Number(ms) || 6000));
    }

    stopCurrent(reason) {
      this.token += 1;
      if (this.timer) clearTimeout(this.timer);
      this.timer = null;
      this.runtime.stopMove();
      const asset = this.runtime.currentAsset;
      if (asset && (asset.category === "move" || asset.category === "play")) {
        if (!this.sleeping && reason !== "drag") {
          this.runtime.play("idle", { reason: reason || "business" });
        }
      }
      if (!this.sleeping && reason !== "drag") {
        this.action = "idle";
      }
      this.notify();
    }

    /* ---------------- 鼠标拖拽悬空、分部位点击与右键菜单 ---------------- */

    _bindPointerTracking() {
      window.addEventListener(
        "pointermove",
        (ev) => {
          this.pointerX = ev.clientX;
          this.pointerY = ev.clientY;
        },
        { passive: true }
      );
    }

    _detectBodyZone(clientX, clientY) {
      const now = Date.now();
      this.clickStamps = this.clickStamps.filter((t) => now - t < 4500);
      this.clickStamps.push(now);
      if (this.clickStamps.length >= 5) {
        this.clickStamps.length = 0;
        return "dizzy";
      }
      const rect = this.hit.getBoundingClientRect();
      if (!rect.width || !rect.height) return "body";
      const relX = (clientX - rect.left) / rect.width;
      const relY = (clientY - rect.top) / rect.height;
      if (relY < 0.36) return "head";
      const isTailSide = this.runtime.facing === "right" ? relX < 0.44 : relX > 0.56;
      if (relY > 0.64 && isTailSide) return "tail";
      return "body";
    }

    _bindDragAndZones() {
      if (!this.hit) return;

      this.hit.addEventListener("contextmenu", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        if (typeof this.onContextMenu === "function") {
          this.onContextMenu(ev.clientX, ev.clientY);
        }
      });

      this.hit.addEventListener("pointerdown", (ev) => {
        if (ev.button !== 0) return;
        this._dragState = {
          pointerId: ev.pointerId,
          startX: ev.clientX,
          startY: ev.clientY,
          originX: this.runtime.visibleX,
          originY: this.runtime.visibleY,
          moved: false
        };
      });

      window.addEventListener("pointermove", (ev) => {
        const st = this._dragState;
        if (!st || ev.pointerId !== st.pointerId) return;
        const dx = ev.clientX - st.startX;
        const dy = ev.clientY - st.startY;
        if (!st.moved && Math.hypot(dx, dy) > 8) {
          st.moved = true;
          this.dragging = true;
          this.hit.classList.add("is-dragging");
          this.hold("drag");
          this.action = "drag-hold";
          this.runtime.play("drag-hold", { restart: true, loop: true, autoIdle: false, reason: "drag" });
          this.runtime.say("被你拎起来了，打算给我换个视野更好的工位吗？", 3200);
          if (typeof this.onDragStart === "function") this.onDragStart();
        }
        if (st.moved) {
          const b = this.bounds();
          const nextX = Math.max(b.minX, Math.min(b.maxX, st.originX + dx));
          const nextY = Math.max(b.minY, Math.min(b.maxY, st.originY + dy));
          if (Math.abs(dx) > 10) {
            this.runtime.setFacing(dx > 0 ? "right" : "left");
          }
          this.runtime.setPosition(nextX, nextY);
          this.runtime.layoutBubble();
          this.notify();
        }
      });

      const finishPointer = (ev) => {
        const st = this._dragState;
        if (!st || (ev && ev.pointerId !== undefined && ev.pointerId !== st.pointerId)) return;
        this._dragState = null;
        if (st.moved) {
          this.dragging = false;
          this.hit.classList.remove("is-dragging");
          this.runtime.bounceLanding();
          const back = this.sleeping ? "sleep-loop" : "idle";
          this.runtime.play(back, { restart: true, loop: this.sleeping, reason: "drag-end" });
          this.action = back;
          this.release("drag");
          if (typeof this.onDragEnd === "function") {
            this.onDragEnd(Math.round(this.runtime.visibleX), Math.round(this.runtime.visibleY));
          }
          return;
        }
        /* 未触发拖拽阈值：按部位点击处理 */
        const cx = ev ? ev.clientX : st.startX;
        const cy = ev ? ev.clientY : st.startY;
        const zone = this._detectBodyZone(cx, cy);
        if (typeof this.onZoneClick === "function") {
          this.onZoneClick(zone, cx, cy);
        } else {
          this.click();
        }
      };

      window.addEventListener("pointerup", finishPointer);
      window.addEventListener("pointercancel", finishPointer);
    }

    /* 命中区穿透：
     * - 有真实指针坐标时，仅当指针正落在底层交互控件（按钮/输入框/卡片/菜单）上方才穿透，避免角色靠近卡片时全身点不到；
     * - 尚未收到指针移动（如无头自动化测试直接调 element click）时，沿用矩形重叠穿透兜底，保持 100% 兼容。
     */
    startHitGuard() {
      if (this.hitTimer) clearInterval(this.hitTimer);
      this.updateHitGuard();
      this.hitTimer = setInterval(() => this.updateHitGuard(), 70);
      window.addEventListener("resize", () => this.updateHitGuard());
    }

    updateHitGuard() {
      if (this.dragging) {
        if (this.hit.style.pointerEvents !== "") {
          this.hit.style.pointerEvents = "";
          this.hit.classList.remove("is-blocked");
        }
        return;
      }
      const hitRect = this.hit.getBoundingClientRect();
      let blocked = false;
      const hasPointer = this.pointerX >= 0 && this.pointerY >= 0;

      if (hitRect.width && hitRect.height) {
        const nodes = document.querySelectorAll(OBSTACLE_SELECTOR);
        for (let i = 0; i < nodes.length; i += 1) {
          const node = nodes[i];
          if (node === this.hit || node.hidden) continue;
          if (node.closest("#petLayer")) continue;
          if (!node.getClientRects().length) continue;
          const style = getComputedStyle(node);
          if (style.visibility === "hidden" || style.pointerEvents === "none") continue;
          const rect = node.getBoundingClientRect();
          if (!rect.width || !rect.height) continue;

          if (hasPointer) {
            if (
              this.pointerX >= rect.left &&
              this.pointerX <= rect.right &&
              this.pointerY >= rect.top &&
              this.pointerY <= rect.bottom
            ) {
              blocked = true;
              break;
            }
          } else {
            const overlaps =
              hitRect.left < rect.right &&
              hitRect.right > rect.left &&
              hitRect.top < rect.bottom &&
              hitRect.bottom > rect.top;
            if (overlaps) {
              blocked = true;
              break;
            }
          }
        }
      }
      const next = blocked ? "none" : "";
      if (this.hit.style.pointerEvents !== next) {
        this.hit.style.pointerEvents = next;
        this.hit.classList.toggle("is-blocked", blocked);
        this.notify();
      }
    }
  }

  PetPlay.PLAY_BUBBLES = PLAY_BUBBLES;
  window.PetPlay = PetPlay;
})();
