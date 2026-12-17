/* AIO 智诊 /pet 角色运行时。
 * 适配自 dsh-pet 的双视频切换、VP9-alpha 与按播放时间平移走位思路。
 * 上游：https://github.com/PC2005-cloud/dsh-pet @ 403ace1c6c0ccede536a9212ac925288940c5839
 * 代码 MIT；角色素材 CC BY-NC-SA 4.0，仅用于本次个人本地预览。
 *
 * 素材全部来自上游固定 commit 的 dsh-pet/assets/webm（115 个 WebM）。
 * 每个素材只在第一次播放时换源加载，之后由浏览器缓存复用。
 * 首屏预热 idle、turn 与全部走动类素材，走动前等第一帧画出再开始位移。
 */
(function () {
  "use strict";

  /* 素材表：[本地短名, 上游文件名, 用途分类, 是否循环]
   * 用途分类只有四种：business 业务 / play 玩耍 / click 点击回应 / move 走动类。
   */
  const ASSET_TABLE = [
    ["idle", "待机呼吸休闲", "business", true],
    ["turn", "东张西望", "move", false],
    ["think", "工作状态-思考冒泡", "business", true],
    ["busy", "工作状态-忙碌点按", "business", false],
    ["tidy", "工作状态-清点归档", "business", false],
    ["pace", "工作状态-原地踱步张望", "business", false],
    ["celebrate", "工作状态-雀跃庆祝", "business", false],
    ["sigh", "工作状态-垂头叹气冒汗", "business", false],
    ["balance-full", "余额-钱袋满溢", "business", false],
    ["balance-jingle", "余额-金袋叮当", "business", false],
    ["balance-normal", "余额-钱袋如常", "business", false],
    ["balance-frown", "余额-数金皱眉", "business", false],
    ["balance-empty", "余额-袋空如洗", "business", false],
    ["balance-broke", "余额-分文不剩", "business", false],
    ["whisper-wipe", "碎碎念-擦桌碎碎念", "business", false],
    ["whisper-daze", "碎碎念-发呆碎碎念", "business", false],
    ["whisper-screen", "碎碎念-对屏碎碎念", "business", false],
    ["sleep-start", "睡觉-开始", "business", false],
    ["sleep-loop", "睡觉-循环", "business", true],
    ["sleep-end", "睡觉-起来", "business", false],
    ["walk", "螃蟹走路", "move", false],
    ["float-step", "原地漂浮踏步", "move", false],
    ["turn-run", "原地左转奔跑", "move", false],
    ["trot", "开心小跑", "move", false],
    ["dash", "侧身急躁跑", "move", false],
    ["wave", "点击回应-元气挥手", "click", false],
    ["click-joy", "点击回应-开心跃动", "click", false],
    ["click-shy", "点击回应-害羞惊讶", "click", false],
    ["click-pout", "点击回应-傲娇生气", "click", false],
    ["click-tickle", "点击回应-挠痒咯咯笑", "click", false],
    ["bump-dizzy", "碰撞回应-眩晕扶额", "click", false],
    ["drag-hold", "被鼠标拖拽悬空反馈", "click", false],
    ["hum", "悠闲哼歌", "play", false],
    ["stretch", "超大伸懒腰", "play", false],
    ["desk-tap", "原地敲击桌面互动", "play", false],
    ["squat", "原地重力下蹲压缩", "play", false],
    ["yawn", "哈欠连天", "play", false],
    ["nap", "原地小憩沉眠", "play", false],
    ["curtsy", "女仆屈膝礼仪", "play", false],
    ["startled", "被吓一跳", "play", false],
    ["spin", "小幅度原地360度旋转展示", "play", false],
    ["sneak-snack", "偷吃零食被抓住", "play", false],
    ["tail-slap", "用鲸鱼尾巴拍打地面", "play", false],
    ["doze-startle", "打瞌睡被惊醒", "play", false],
    ["mirror", "照镜子", "play", false],
    ["dress-up", "整体换装试色", "play", false],
    ["note-taking", "轻快记录", "play", false],
    ["coding", "写代码", "play", false],
    ["fan", "摇扇纳凉", "play", false],
    ["brush-teeth", "晨间刷牙", "play", false],
    ["rubik", "原地专心玩魔方", "play", false],
    ["toy-car", "原地蹲下玩玩具汽车", "play", false],
    ["bubbles", "鲸鱼吐泡泡特效", "play", false],
    ["jump-grab", "原地跳跃抓碎头顶物品", "play", false],
    ["game-rage", "玩游戏气急败坏", "play", false],
    ["water-gun", "玩水枪", "play", false],
    ["violin", "小提琴演奏", "play", false],
    ["whale", "蓝鲸现世", "play", false],
    ["maid-dance", "优雅女仆舞", "play", false],
    ["swing-dance", "轻快摇摆舞", "play", false],
    ["cute-dance", "可爱宅舞", "play", false],
    ["balloon", "吹气球", "play", false],
    ["animals", "动物环绕", "play", false],
    ["kite", "放风筝", "play", false],
    ["gift", "拆礼物", "play", false],
    ["dove", "变鸽子", "play", false],
    ["card-magic", "扑克魔术", "play", false],
    ["spinning-top", "抽陀螺", "play", false],
    ["flute", "吹笛子", "play", false],
    ["butterfly", "蝴蝶蜜蜂环绕头顶开花", "play", false],
    ["cat", "撸猫", "play", false],
    ["bloom", "凭空生花", "play", false],
    ["hobby-horse", "骑木马", "play", false],
    ["juggle", "三球抛接", "play", false],
    ["shuttlecock", "踢毽子", "play", false],
    ["gomoku", "下五子棋", "play", false],
    ["swing", "荡秋千", "play", false],
    ["eat-rice", "吃白饭", "play", false],
    ["snack-bite", "大口吃零食", "play", false],
    ["eat-token", "吃Token", "play", false],
    ["breakfast", "吃早餐", "play", false],
    ["lunch", "吃午餐", "play", false],
    ["dinner", "吃晚餐", "play", false],
    ["ice-cream", "吃冰淇淋融化", "play", false],
    ["crab", "吃大闸蟹", "play", false],
    ["candied-fruit", "吃糖葫芦", "play", false],
    ["noodles", "吃长寿面", "play", false],
    ["watermelon", "吃西瓜", "play", false],
    ["hotpot", "涮火锅", "play", false],
    ["leaves", "被落叶淹没", "play", false],
    ["mooncake", "中秋赏月吃月饼", "play", false],
    ["snowman", "堆雪人", "play", false],
    ["fireworks", "放烟花", "play", false],
    ["zongzi", "吃粽子", "play", false],
    ["rice-cake", "吃年糕", "play", false],
    ["qingtuan", "吃青团", "play", false],
    ["porridge", "吃腊八粥", "play", false],
    ["chongyang-cake", "吃重阳糕", "play", false],
    ["red-envelope", "收红包", "play", false],
    ["fu-char", "写福字", "play", false],
    ["needle", "穿针乞巧", "play", false],
    ["lion-dance", "舞狮头", "play", false],
    ["pumpkin", "讨糖南瓜灯", "play", false],
    ["chrysanthemum", "插茱萸赏菊", "play", false],
    ["river-lantern", "放河灯", "play", false],
    ["ghost", "萌化小幽灵", "play", false],
    ["christmas-tree", "装点圣诞树", "play", false],
    ["sky-lantern", "放孔明灯", "play", false],
    ["tangyuan", "吃汤圆", "play", false],
    ["dumpling", "吃饺子", "play", false],
    ["what-to-eat", "是啊，吃什么", "play", false],
    ["deep-think", "深度思考碎碎念", "play", false],
    ["wait-meal", "期待开饭", "play", false],
    ["eat-bowl", "吃饭·碗饭", "play", false],
    ["eat-ball", "吃饭团", "play", false],
  ];

  /* 走动类素材实测参数（2026-12-11 用 ffmpeg 抽帧测量，见交付说明第一节）：
   * speed        页面匀速速度 px/s（--pet-scale 为 1 时的值，运行时按角色缩放换算）
   * leadIn       片头静止段毫秒数，位移要等这段过去再开始，避免原地滑行
   * activeStart  片内脚步真正开始的时间（秒）
   * activeEnd    片内脚步停止的时间（秒），超过它会进入片尾静止段
   * turn 不用于位移，speed 为 0。
   */
  const MOVE_PROFILE = {
    walk: { speed: 280, leadIn: 420, activeStart: 0.42, activeEnd: 8.75 },
    trot: { speed: 330, leadIn: 170, activeStart: 0.17, activeEnd: 9.58 },
    dash: { speed: 400, leadIn: 40, activeStart: 0.04, activeEnd: 10 },
    "float-step": { speed: 170, leadIn: 540, activeStart: 0.54, activeEnd: 9.08 },
    "turn-run": { speed: 320, leadIn: 40, activeStart: 0.04, activeEnd: 9.83 },
    turn: { speed: 0, leadIn: 0, activeStart: 0, activeEnd: 10 }
  };

  /* 双视频切换与走位的公共参数。 */
  const FADE_MS = 150;
  const SWITCH_TIMEOUT_MS = 1500;
  const MOVE_RAMP_S = 0.15;
  /* 单帧位移上限（页面像素）：按当前动作的峰值速度换算成单帧时间上限，
   * 保证任何帧率下每帧位移都不超过 11.5 px，同时不在 30 fps 时把速度压慢。 */
  const MAX_FRAME_PX = 11.5;
  const MAX_FRAME_STEP_S = 0.05;

  const CATEGORY_LABEL = {
    business: "业务",
    play: "玩耍",
    click: "点击回应",
    move: "走动类"
  };

  const ASSETS = {};
  const ASSET_LIST = [];
  ASSET_TABLE.forEach((row) => {
    const key = row[0];
    ASSETS[key] = {
      key: key,
      src: "/static/pet/assets/" + key + ".webm",
      upstream: row[1],
      category: row[2],
      loop: row[3] === true,
      move: MOVE_PROFILE[key] || null
    };
    ASSET_LIST.push(ASSETS[key]);
  });

  /** 预热：只把指定的素材提前拉进浏览器缓存，不切换当前画面。 */
  function warmUp(names) {
    const keep = [];
    (names || []).forEach((name) => {
      const asset = ASSETS[name];
      if (!asset) return;
      const video = document.createElement("video");
      video.preload = "auto";
      video.muted = true;
      video.playsInline = true;
      video.src = asset.src;
      keep.push(video);
      try {
        video.load();
      } catch (_) {
        /* 预热失败不影响正式播放。 */
      }
    });
    return keep;
  }

  class PetRuntime {
    constructor(options) {
      this.anchor = options.anchor;
      this.stage = options.stage || (options.videoA && options.videoA.parentElement);
      this.videoA = options.videoA;
      this.videoB = options.videoB;
      this.bubble = options.bubble;
      this.bubbleText = options.bubbleText;
      this.bubbleLayer = options.bubbleLayer || null;
      this.bubbleObstacles = options.bubbleObstacles || function () { return []; };
      this.onEnded = options.onEnded || function () {};

      this.front = this.videoA;
      this.back = this.videoB;
      this.current = "";
      this.token = 0;
      this.offsetX = 0;
      this.offsetY = 0;
      this.baseLeft = 0;
      this.baseTop = 0;
      this.facing = "left";
      this.moveFrame = null;
      this.moveResolve = null;
      this.bubbleTimer = null;
      this.typeTimer = null;
      this.landingTimer = null;
      this.lastBubbleLayout = 0;
      this.stageScale = 1;
      this.currentEnded = true;
      this.playStartedAt = 0;
      this.currentDuration = 0;
      /* 验证用记录：A/B 切换与玩耍动作被打断。只在内存里保留最近 200 条。 */
      this.switchLog = [];
      this.interruptLog = [];
      this.endWaiters = [];

      this.videoA.muted = true;
      this.videoB.muted = true;

      this._measure();
      window.addEventListener("resize", () => {
        this._measure();
        this.layoutBubble();
      });
      /* 首屏预热全部走动类素材与 turn，避免第一次走动时角色保持旧姿势平移。 */
      this.warmers = warmUp(["idle", "turn", "walk", "float-step", "turn-run", "trot", "dash"]);
      this.play("idle");
    }

    _measure() {
      const rect = this.anchor.getBoundingClientRect();
      this.baseLeft = rect.left - this.offsetX;
      this.baseTop = rect.top - this.offsetY;
      this.stageScale = this._readStageScale();
    }

    /* 角色整体缩放（--pet-scale）：走位速度按它换算，缩放后步幅与位移同步。 */
    _readStageScale() {
      const rig = this.stage && this.stage.parentElement;
      if (!rig) return 1;
      const transform = getComputedStyle(rig).transform;
      if (!transform || transform === "none") return 1;
      const match = /matrix\(([^)]+)\)/.exec(transform);
      if (!match) return 1;
      const first = parseFloat(match[1].split(",")[0]);
      return first > 0 ? first : 1;
    }

    speedOf(name) {
      const asset = ASSETS[name];
      if (!asset || !asset.move) return 0;
      return asset.move.speed * this.stageScale;
    }

    leadInOf(name) {
      const asset = ASSETS[name];
      if (!asset || !asset.move) return 0;
      return asset.move.leadIn;
    }

    get currentTime() {
      return this.front ? Number(this.front.currentTime) || 0 : 0;
    }

    get visibleX() {
      return this.baseLeft + this.offsetX;
    }

    get visibleY() {
      return this.baseTop + this.offsetY;
    }

    get currentAsset() {
      return ASSETS[this.current] || null;
    }

    setPosition(x, y) {
      if (typeof x === "number" && Number.isFinite(x)) this.offsetX = x - this.baseLeft;
      if (typeof y === "number" && Number.isFinite(y)) this.offsetY = y - this.baseTop;
      this.anchor.style.transform =
        "translate3d(" + this.offsetX + "px, " + this.offsetY + "px, 0)";
    }

    /** 朝向：素材原样朝左；朝右时给视频加 scaleX(-1)。 */
    setFacing(direction) {
      const next = direction === "right" ? "right" : "left";
      this.facing = next;
      if (this.stage) this.stage.classList.toggle("is-flipped", next === "right");
    }

    stopMove() {
      if (this.moveFrame) {
        cancelAnimationFrame(this.moveFrame);
        this.moveFrame = null;
      }
      if (this.moveResolve) {
        const resolve = this.moveResolve;
        this.moveResolve = null;
        resolve(false);
      }
    }

    /* 按给定总时长走到目标点：匀速为主，起步和停下各留 MOVE_RAMP_S 的缓冲。 */
    moveTo(x, duration) {
      return this._moveTo(x, null, duration, null);
    }

    moveToPoint(x, y, duration) {
      return this._moveTo(x, y, duration, null);
    }

    /* 按固定速度走到目标点：距离决定时长，不再有 6000 ms 上限。 */
    moveToAtSpeed(x, y, speed) {
      return this._moveTo(x, y, null, { speed: speed });
    }

    _moveTo(x, y, duration, options) {
      const opts = options || {};
      const targetX = Math.max(0, Number(x) || 0);
      const targetY = typeof y === "number" && Number.isFinite(y) ? Math.max(0, y) : null;
      const fromX = this.visibleX;
      const fromY = this.visibleY;
      const dx = targetX - fromX;
      const dy = targetY == null ? 0 : targetY - fromY;
      const distance = Math.sqrt(dx * dx + dy * dy);
      if (distance < 1) {
        this.setPosition(targetX, targetY == null ? undefined : targetY);
        return Promise.resolve(true);
      }
      this.stopMove();

      const speedOpt = Number(opts.speed) || 0;
      const fixedSpeed = speedOpt > 0 ? speedOpt : 0;
      const requestedMs = fixedSpeed ? 0 : Math.max(180, Number(duration) || 1000);

      /* 速度曲线：三角形（短距离，没有匀速段）或梯形（加速 150 ms + 匀速 + 减速 150 ms）。 */
      let rampT;
      let cruiseT;
      let peak;
      let total;
      if (fixedSpeed) {
        const cruiseDistance = distance - fixedSpeed * MOVE_RAMP_S;
        if (cruiseDistance > 0) {
          rampT = MOVE_RAMP_S;
          peak = fixedSpeed;
          cruiseT = cruiseDistance / fixedSpeed;
        } else {
          rampT = MOVE_RAMP_S;
          peak = distance / rampT;
          cruiseT = 0;
        }
      } else {
        const targetS = requestedMs / 1000;
        if (targetS > MOVE_RAMP_S * 2) {
          rampT = MOVE_RAMP_S;
          peak = distance / (targetS - MOVE_RAMP_S);
          cruiseT = targetS - MOVE_RAMP_S * 2;
        } else {
          rampT = targetS / 2;
          peak = distance / rampT;
          cruiseT = 0;
        }
      }
      total = rampT * 2 + cruiseT;
      const accel = peak / rampT;
      const rampDistance = 0.5 * peak * rampT;
      const maxStepS = Math.min(MAX_FRAME_STEP_S, MAX_FRAME_PX / peak);
      const unitX = dx / distance;
      const unitY = dy / distance;
      const positionAt = (t) => {
        if (t <= 0) return 0;
        if (t >= total) return distance;
        if (t < rampT) return 0.5 * accel * t * t;
        if (t < rampT + cruiseT) return rampDistance + peak * (t - rampT);
        const rest = total - t;
        return distance - 0.5 * accel * rest * rest;
      };

      const start = performance.now();
      let last = start;
      let elapsed = 0;
      return new Promise((resolve) => {
        this.moveResolve = resolve;
        const step = (now) => {
          this.moveFrame = null;
          /* 限制单帧步长：掉帧时放慢整体节奏，不让人物瞬移。 */
          elapsed += Math.min(maxStepS, Math.max(0, (now - last) / 1000));
          last = now;
          const t = Math.min(elapsed, total);
          const covered = positionAt(t);
          this.setPosition(
            fromX + unitX * covered,
            targetY == null ? undefined : fromY + unitY * covered
          );
          if (now - this.lastBubbleLayout > 100) {
            this.lastBubbleLayout = now;
            this.layoutBubble();
          }
          if (t < total) {
            this.moveFrame = requestAnimationFrame(step);
          } else {
            this.moveResolve = null;
            this.setPosition(targetX, targetY == null ? undefined : targetY);
            this.layoutBubble();
            resolve(true);
          }
        };
        this.moveFrame = requestAnimationFrame(step);
      });
    }

    layoutBubble() {
      if (!this.bubble || this.bubble.hidden) return;
      const rig = this.bubble.parentElement;
      let scale = 1;
      if (rig) {
        const transform = getComputedStyle(rig).transform;
        const match = transform && transform !== "none" ? /matrix\(([^)]+)\)/.exec(transform) : null;
        if (match) {
          const first = parseFloat(match[1].split(",")[0]);
          if (first > 0) scale = first;
        }
      }
      const anchorRect = this.anchor.getBoundingClientRect();
      const baseLeft = parseFloat(getComputedStyle(this.bubble).left) || 0;
      const baseTop = parseFloat(getComputedStyle(this.bubble).top) || 0;
      const width = this.bubble.offsetWidth * scale;
      const height = this.bubble.offsetHeight * scale;
      if (!width || !height) return;
      const baseX = anchorRect.left + baseLeft * scale;
      const baseY = anchorRect.top + baseTop * scale;

      const layer = this.bubbleLayer
        ? this.bubbleLayer.getBoundingClientRect()
        : { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight };
      const edge = 10;
      const gap = 24;
      const minLeft = layer.left + edge;
      const minTop = layer.top + edge;
      const maxLeft = Math.max(minLeft, layer.right - edge - width);
      const maxTop = Math.max(minTop, layer.bottom - edge - height);
      let x = Math.min(Math.max(baseX, minLeft), maxLeft);
      let y = Math.min(Math.max(baseY, minTop), maxTop);

      (this.bubbleObstacles() || []).forEach((node) => {
        if (!node || node.hidden) return;
        const obstacle = node.getBoundingClientRect();
        if (!obstacle.width || !obstacle.height) return;
        if (x + width <= obstacle.left - gap || x >= obstacle.right + gap) return;
        if (y + height <= obstacle.top - gap || y >= obstacle.bottom + gap) return;
        const above = obstacle.top - gap - height;
        const leftSide = obstacle.left - gap - width;
        const below = obstacle.bottom + gap;
        const rightSide = obstacle.right + gap;
        if (above >= minTop) {
          y = above;
        } else if (leftSide >= minLeft) {
          x = leftSide;
        } else if (below + height <= layer.bottom - edge) {
          y = below;
        } else if (rightSide + width <= layer.right - edge) {
          x = rightSide;
        } else {
          y = Math.max(minTop, Math.min(y, above));
        }
      });

      this.bubble.style.left = baseLeft + (x - baseX) / scale + "px";
      this.bubble.style.top = baseTop + (y - baseY) / scale + "px";
    }

    async play(name, options) {
      const key = ASSETS[name] ? name : "idle";
      const asset = ASSETS[key];
      const opts = options || {};
      if (this.current === key && !opts.restart) {
        return true;
      }

      /* 只有待机与走动类保留镜像朝向；其余素材面向原方向，避免文字被镜像。 */
      if (key !== "idle" && asset.category !== "move") {
        this.setFacing("left");
      }

      const token = ++this.token;
      const incoming = this.back;
      const outgoing = this.front;
      const shouldLoop = typeof opts.loop === "boolean" ? opts.loop : asset.loop;
      const fromKey = this.current;
      const fromAsset = this.currentAsset;
      const fromStartedAt = this.playStartedAt;
      const fromDuration = this.currentDuration;
      const wasEnded = this.currentEnded;
      this._resolveEnded(fromKey, false);
      this.currentEnded = false;

      incoming.loop = shouldLoop;
      /* 复用视频元素前先摘掉上一个素材的 ended 监听，避免监听器堆积。 */
      if (incoming._petEnded) {
        incoming.removeEventListener("ended", incoming._petEnded);
        incoming._petEnded = null;
      }
      /* 同一个视频元素已经载入过这个素材时直接复用，不再发请求。 */
      if (incoming.getAttribute("src") !== asset.src) {
        incoming.src = asset.src;
        try {
          incoming.load();
        } catch (_) {
          /* 某些浏览器对已缓存资源不触发 load，可忽略。 */
        }
      }
      incoming.currentTime = 0;

      try {
        await incoming.play();
      } catch (_) {
        /* 自动播放被拦截时保留首帧，不抛错。 */
      }
      if (token !== this.token) {
        return false;
      }

      /* 等新视频第一帧真正画出来，再开始淡入；1500 ms 内没出来就放弃这次切换。 */
      const firstFrame = await this._waitFirstFrame(incoming, SWITCH_TIMEOUT_MS);
      if (token !== this.token) {
        return false;
      }
      if (!firstFrame) {
        try {
          incoming.pause();
        } catch (_) {
          /* 忽略暂停失败。 */
        }
        this.currentEnded = wasEnded;
        this._log(this.switchLog, {
          from: fromKey,
          to: key,
          fade: false,
          firstFrame: false,
          abandoned: true,
          loop: shouldLoop
        });
        return false;
      }

      /* 上一个玩耍动作没播完就被换掉时记一条，验证「玩耍动作不中途打断」用。 */
      if (!wasEnded && fromAsset && fromAsset.category === "play") {
        const videoTime = Number(outgoing.currentTime) || 0;
        const videoDuration = Number.isFinite(outgoing.duration) ? outgoing.duration : 0;
        const atEnd = outgoing.ended || (videoDuration > 0 && videoTime >= videoDuration - 0.5);
        this._log(this.interruptLog, {
          key: fromKey,
          next: key,
          playedMs: Math.round(performance.now() - fromStartedAt),
          durationMs: Math.round(fromDuration * 1000),
          videoTimeMs: Math.round(videoTime * 1000),
          atEnd: atEnd,
          reason: opts.reason || "auto"
        });
      }

      this._log(this.switchLog, {
        from: fromKey,
        to: key,
        fade: true,
        firstFrame: true,
        abandoned: false,
        loop: shouldLoop
      });
      incoming.classList.add("is-front");
      outgoing.classList.remove("is-front");
      this.front = incoming;
      this.back = outgoing;
      this.current = key;
      this.playStartedAt = performance.now();
      this.currentDuration = Number.isFinite(incoming.duration) ? incoming.duration : 0;

      /* 淡出结束后暂停被换下的视频，避免两个 10 s 素材同时空转。 */
      const fadedOut = outgoing;
      setTimeout(() => {
        if (this.front === fadedOut) return;
        try {
          fadedOut.pause();
        } catch (_) {
          /* 忽略暂停失败。 */
        }
      }, FADE_MS + 60);

      if (!shouldLoop) {
        const front = incoming;
        const onEnded = () => {
          front.removeEventListener("ended", onEnded);
          front._petEnded = null;
          if (this.current !== key) return;
          this.currentEnded = true;
          this._resolveEnded(key, true);
          if (opts.autoIdle !== false) {
            this.current = "";
            this.play("idle", { reason: "ended" });
          }
          this.onEnded(key);
        };
        front._petEnded = onEnded;
        front.addEventListener("ended", onEnded);
      }
      return true;
    }

    async playOnce(name, options) {
      return this.play(name, Object.assign({ restart: true }, options || {}));
    }

    /* 等某个动作播完。切到别的动作或超时都返回 false。 */
    whenEnded(key, timeoutMs) {
      if (this.current !== key) return Promise.resolve(false);
      if (this.currentEnded) return Promise.resolve(true);
      return new Promise((resolve) => {
        const waiter = { key: key, resolve: resolve, timer: null };
        if (timeoutMs) {
          waiter.timer = setTimeout(() => {
            const index = this.endWaiters.indexOf(waiter);
            if (index >= 0) this.endWaiters.splice(index, 1);
            resolve(false);
          }, Math.max(200, timeoutMs));
        }
        this.endWaiters.push(waiter);
      });
    }

    _resolveEnded(key, ok) {
      if (!key) return;
      const keep = [];
      this.endWaiters.forEach((waiter) => {
        if (waiter.key === key) {
          if (waiter.timer) clearTimeout(waiter.timer);
          waiter.resolve(ok);
        } else {
          keep.push(waiter);
        }
      });
      this.endWaiters = keep;
    }

    _log(list, entry) {
      entry.t = Math.round(performance.now());
      list.push(entry);
      if (list.length > 200) list.shift();
    }

    /* 等视频把第一帧真正画出来。支持 requestVideoFrameCallback 时用它，否则退回 playing 事件。 */
    _waitFirstFrame(video, timeoutMs) {
      return new Promise((resolve) => {
        let settled = false;
        let timer = null;
        let frameId = null;
        const finish = (ok) => {
          if (settled) return;
          settled = true;
          if (timer) clearTimeout(timer);
          if (frameId !== null && typeof video.cancelVideoFrameCallback === "function") {
            try {
              video.cancelVideoFrameCallback(frameId);
            } catch (_) {
              /* 忽略取消失败。 */
            }
          }
          video.removeEventListener("playing", onPlaying);
          resolve(ok);
        };
        const onPlaying = () => {
          if (typeof video.requestVideoFrameCallback !== "function") finish(true);
        };
        video.addEventListener("playing", onPlaying);
        if (typeof video.requestVideoFrameCallback === "function") {
          frameId = video.requestVideoFrameCallback(() => finish(true));
        } else if (video.readyState >= 2 && !video.paused) {
          finish(true);
        }
        timer = setTimeout(() => finish(false), Math.max(200, timeoutMs));
      });
    }

    bounceLanding() {
      if (!this.stage) return;
      this.stage.classList.remove("is-landing");
      void this.stage.offsetWidth;
      this.stage.classList.add("is-landing");
      if (this.landingTimer) clearTimeout(this.landingTimer);
      this.landingTimer = setTimeout(() => {
        if (this.stage) this.stage.classList.remove("is-landing");
      }, 420);
    }

    say(text, duration, options) {
      if (!text) return;
      const opts = options || {};
      const kind = opts.kind || "speech";
      const useTypewriter = opts.typewriter !== false && kind !== "thought" && String(text).length > 2;

      if (this.typeTimer) {
        clearInterval(this.typeTimer);
        this.typeTimer = null;
      }
      this.bubble.classList.toggle("is-thought", kind === "thought");
      this.bubble.classList.toggle("is-todo", kind === "todo");

      const fullText = String(text);
      if (useTypewriter) {
        const chars = Array.from(fullText);
        let idx = Math.min(2, chars.length);
        this.bubbleText.textContent = chars.slice(0, idx).join("");
        this.typeTimer = setInterval(() => {
          idx += 1;
          this.bubbleText.textContent = chars.slice(0, idx).join("");
          if (idx % 5 === 0 || idx >= chars.length) {
            this.layoutBubble();
          }
          if (idx >= chars.length) {
            clearInterval(this.typeTimer);
            this.typeTimer = null;
          }
        }, 24);
      } else {
        this.bubbleText.textContent = fullText;
      }

      this.bubble.hidden = false;
      this.bubble.style.left = "";
      this.bubble.style.top = "";
      this.layoutBubble();
      requestAnimationFrame(() => {
        this.bubble.classList.add("is-on");
        this.layoutBubble();
      });
      if (this.bubbleTimer) {
        clearTimeout(this.bubbleTimer);
        this.bubbleTimer = null;
      }
      const ms = Math.max(1800, Number(duration) || 12000);
      this.bubbleTimer = setTimeout(() => this.hideBubble(), ms);
    }

    hideBubble() {
      if (this.typeTimer) {
        clearInterval(this.typeTimer);
        this.typeTimer = null;
      }
      if (this.bubbleTimer) {
        clearTimeout(this.bubbleTimer);
        this.bubbleTimer = null;
      }
      this.bubble.classList.remove("is-on");
      setTimeout(() => {
        if (!this.bubble.classList.contains("is-on")) {
          this.bubble.hidden = true;
          this.bubble.classList.remove("is-thought", "is-todo");
        }
      }, 240);
    }
  }

  PetRuntime.ASSETS = ASSETS;
  PetRuntime.ASSET_LIST = ASSET_LIST;
  PetRuntime.CATEGORY_LABEL = CATEGORY_LABEL;
  PetRuntime.MOVE_PROFILE = MOVE_PROFILE;
  PetRuntime.FADE_MS = FADE_MS;
  window.PetRuntime = PetRuntime;
})();
