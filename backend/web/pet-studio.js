/* 大肥鱼海蓝 POV 工作室引擎：
 * 1. 自动加载 /api/studio/manifest：支持热替换空房间底图（room-base.jpg/svg）、固定机位循环视频（scenes/*.mp4）与可插拔 ROBAM 拟物小图标（props/*.png）。
 * 2. 蓝白发光泡泡云团转场（Canvas），丝滑切换「空椅日常态 <-> 右椅排查敲电脑态 / 床上睡觉态」。
 * 3. 按当前角色启用模块（auto_patrol / online_qa）自动过滤可见的 ROBAM 小图标，并实时映射微服务告警脉冲与 SSE 工具调用光晕。
 */
(function () {
  "use strict";

  const ROOM_ANCHORS = {
    rug: { x: 50, y: 65 },
    front: { x: 50, y: 71 },
    desk: { x: 76, y: 54 },
    bed: { x: 22, y: 59 }
  };

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  class PetStudio {
    constructor(options) {
      this.viewport = options.viewport;
      this.stage = options.stage;
      this.bgImg = options.bgImg;
      this.sceneVideo = options.sceneVideo;
      this.sceneImg = options.sceneImg;
      this.propsLayer = options.propsLayer;
      this.bubbleCanvas = options.bubbleCanvas;
      this.petLayer = options.petLayer;
      this.onPropClick = options.onPropClick || function () {};
      this.onSceneModeChange = options.onSceneModeChange || function () {};

      this.role = "dev";
      this.manifest = null;
      this.healthMap = {};
      this.propsVisible = localStorage.getItem("aio-studio-props-hidden") !== "1";
      this.activeScene = "room";
      this.fullscreenSceneActive = false;
      this.propNodes = {};
      this.pulseTimers = {};
      this.bubbleRaf = null;
    }

    async load(role) {
      if (role) this.role = role;
      try {
        const resp = await fetch("/api/studio/manifest?role=" + encodeURIComponent(this.role));
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        this.manifest = await resp.json();
      } catch (err) {
        console.warn("工作室清单加载降级:", err);
        this.manifest = {
          role: this.role,
          enabled_modules: this.role === "biz" ? ["companion", "online_qa"] : ["companion", "auto_patrol", "online_qa"],
          room_image: "/static/pet/studio/room-base.svg",
          scenes: {},
          props: []
        };
      }
      if (this.bgImg && this.manifest.room_image) {
        this.bgImg.src = this.manifest.room_image + "?t=" + Date.now();
      }
      this.renderProps();
      await this.refreshHealth();
      return this.manifest;
    }

    async refreshHealth() {
      try {
        const resp = await fetch("/api/studio/health?role=" + encodeURIComponent(this.role));
        if (!resp.ok) return;
        const data = await resp.json();
        this.healthMap = (data && data.services) || {};
        this.applyHealthToProps();
      } catch (_) {}
    }

    setRole(role) {
      this.role = role === "biz" ? "biz" : "dev";
      return this.load(this.role);
    }

    setPropsVisible(flag) {
      this.propsVisible = Boolean(flag);
      localStorage.setItem("aio-studio-props-hidden", this.propsVisible ? "0" : "1");
      if (this.propsLayer) {
        this.propsLayer.classList.toggle("is-hidden", !this.propsVisible);
      }
    }

    renderProps() {
      if (!this.propsLayer) return;
      this.propsLayer.innerHTML = "";
      this.propNodes = {};
      this.propsLayer.classList.toggle("is-hidden", !this.propsVisible);

      const enabled = new Set((this.manifest && this.manifest.enabled_modules) || ["companion", "auto_patrol", "online_qa"]);
      const list = (this.manifest && this.manifest.props) || [];

      list.forEach((prop) => {
        if (prop.module && !enabled.has(prop.module)) return;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "studio-prop is-zone-" + (prop.zone || "wall") + (prop.icon_url ? " has-custom-icon" : "");
        btn.style.left = Number(prop.x || 50) + "%";
        btn.style.top = Number(prop.y || 50) + "%";
        btn.style.setProperty("--prop-size", (Number(prop.size) || 44) + "px");
        btn.style.setProperty("--prop-accent", prop.accent || "#38bdf8");
        btn.setAttribute("data-prop-id", prop.id || "");
        btn.title = (prop.label || "") + (prop.subtitle ? " · " + prop.subtitle : "") + "（点击让大肥鱼查这里）";

        const visualHtml = prop.icon_url
          ? '<img class="studio-prop-img" src="' + escapeHtml(prop.icon_url) + '" alt="' + escapeHtml(prop.label || "") + '">'
          : '<span class="studio-prop-token">' + escapeHtml(prop.glyph || (prop.label || "?").slice(0, 1)) + "</span>";

        btn.innerHTML =
          '<span class="studio-prop-halo" aria-hidden="true"></span>' +
          visualHtml +
          '<span class="studio-prop-dot" aria-hidden="true"></span>' +
          '<span class="studio-prop-tag">' + escapeHtml(prop.label || prop.id) + "</span>";

        btn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          this.pulseProp(prop.id, 3200);
          this.onPropClick(prop);
        });

        this.propsLayer.appendChild(btn);
        if (prop.id) this.propNodes[prop.id] = { node: btn, prop: prop };
      });
      this.applyHealthToProps();
    }

    applyHealthToProps() {
      Object.keys(this.propNodes).forEach((id) => {
        const entry = this.propNodes[id];
        const svc = entry.prop.service;
        if (!svc) return;
        const info = this.healthMap[svc];
        const isAlert = Boolean(info && info.status === "alert");
        const isWarn = Boolean(info && info.status === "warn");
        entry.node.classList.toggle("is-alert", isAlert);
        entry.node.classList.toggle("is-warn", !isAlert && isWarn);
        if (info && info.urgent > 0) {
          entry.node.title =
            entry.prop.label +
            " · " +
            info.urgent +
            " 条高优告警" +
            (info.top_title ? "（" + info.top_title + "）" : "") +
            "（点击让大肥鱼深查）";
        }
      });
    }

    pulseProp(propId, durationMs) {
      const key = String(propId || "").trim().toLowerCase();
      const entry = this.propNodes[key];
      if (!entry) return;
      entry.node.classList.add("is-pulsing");
      if (this.pulseTimers[key]) clearTimeout(this.pulseTimers[key]);
      this.pulseTimers[key] = setTimeout(() => {
        entry.node.classList.remove("is-pulsing");
      }, durationMs || 4500);
    }

    pulseTool(toolName, serviceHint) {
      const tool = String(toolName || "").trim();
      if (tool === "query_logs") this.pulseProp("kibana", 5500);
      else if (tool === "db_query" || tool === "db_tables" || tool === "db_desc") this.pulseProp("mysql", 5500);
      else if (tool === "search_code" || tool === "read_file") this.pulseProp("gitlab", 5500);
      if (serviceHint) this.pulseProp(serviceHint, 5500);
    }

    /* 把房间百分比坐标转成当前视口中的页面像素坐标，保证大肥鱼准确走到电脑椅、床边或地毯。 */
    getAnchorPoint(zoneName) {
      const anchor = ROOM_ANCHORS[zoneName] || ROOM_ANCHORS.rug;
      const rect = (this.stage || this.viewport || document.body).getBoundingClientRect();
      return {
        x: Math.round(rect.left + (rect.width * anchor.x) / 100),
        y: Math.round(rect.top + (rect.height * anchor.y) / 100)
      };
    }

    /* 蓝白发光泡泡云团转场（还原参考视频状态切换的魔幻泡影动效） */
    playBubbleTransition(onMidpoint, originZone) {
      const canvas = this.bubbleCanvas;
      if (!canvas) {
        if (typeof onMidpoint === "function") onMidpoint();
        return;
      }
      if (this.bubbleRaf) cancelAnimationFrame(this.bubbleRaf);
      const rect = canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(1, Math.round(rect.width * dpr));
      canvas.height = Math.max(1, Math.round(rect.height * dpr));
      const ctx = canvas.getContext("2d");
      if (!ctx) {
        if (typeof onMidpoint === "function") onMidpoint();
        return;
      }

      const pt = originZone ? this.getAnchorPoint(originZone) : { x: rect.width * 0.5, y: rect.height * 0.54 };
      const cx = (pt.x - rect.left) * dpr;
      const cy = (pt.y - rect.top) * dpr;

      const puffs = [];
      for (let i = 0; i < 34; i += 1) {
        const angle = (Math.PI * 2 * i) / 34 + (Math.random() - 0.5) * 0.35;
        const speed = (60 + Math.random() * 210) * dpr;
        puffs.push({
          x: cx + (Math.random() - 0.5) * 90 * dpr,
          y: cy + (Math.random() - 0.5) * 90 * dpr,
          vx: Math.cos(angle) * speed,
          vy: Math.sin(angle) * speed - 40 * dpr,
          r: (14 + Math.random() * 44) * dpr,
          hue: Math.random() > 0.42 ? "224,244,255" : "96,184,255"
        });
      }

      const start = performance.now();
      const duration = 740;
      let fired = false;

      const tick = (now) => {
        const t = Math.min(1, (now - start) / duration);
        if (!fired && t >= 0.36) {
          fired = true;
          if (typeof onMidpoint === "function") onMidpoint();
        }
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        const env = t < 0.36 ? t / 0.36 : 1 - (t - 0.36) / 0.64;

        for (let i = 0; i < puffs.length; i += 1) {
          const p = puffs[i];
          const px = p.x + p.vx * t * 0.82;
          const py = p.y + p.vy * t * 0.82;
          const rad = p.r * (0.45 + Math.sin(Math.min(1, t * 1.35) * Math.PI) * 0.85);
          const alpha = Math.max(0, Math.min(0.92, env * 0.92));
          const grad = ctx.createRadialGradient(px, py, rad * 0.12, px, py, rad);
          grad.addColorStop(0, "rgba(255,255,255," + alpha + ")");
          grad.addColorStop(0.58, "rgba(" + p.hue + "," + (alpha * 0.78) + ")");
          grad.addColorStop(1, "rgba(56,189,248,0)");
          ctx.fillStyle = grad;
          ctx.beginPath();
          ctx.arc(px, py, rad, 0, Math.PI * 2);
          ctx.fill();
        }

        if (t < 1) {
          this.bubbleRaf = requestAnimationFrame(tick);
        } else {
          ctx.clearRect(0, 0, canvas.width, canvas.height);
          this.bubbleRaf = null;
        }
      };

      this.bubbleRaf = requestAnimationFrame(tick);
    }

    hasSceneClip(sceneKey) {
      return Boolean(this.manifest && this.manifest.scenes && this.manifest.scenes[sceneKey]);
    }

    /* 切换工作室状态场景：
     * - 若用户放入了对应 scenes/<key>.mp4（如 coding.mp4），通过泡泡云团转场切到固定机位全屏短片，并隐藏 2D 透明角色避免重影；
     * - 否则切回空椅子房间，触发泡泡粒子，并让 2D 角色自己走到对应家具位置（右桌椅/左床/中地毯）。
     */
    setScene(sceneKey, opts) {
      const key = String(sceneKey || "room").toLowerCase();
      const options = opts || {};
      const clip = key !== "room" && this.manifest && this.manifest.scenes ? this.manifest.scenes[key] : null;
      const shouldPuff = options.puff !== false && key !== this.activeScene;
      const originZone = key === "coding" ? "desk" : (key === "sleeping" ? "bed" : "rug");

      const applyNow = () => {
        this.activeScene = key;
        if (clip && clip.type === "video" && this.sceneVideo) {
          this.fullscreenSceneActive = true;
          if (this.sceneImg) this.sceneImg.hidden = true;
          if (this.sceneVideo.getAttribute("src") !== clip.url) {
            this.sceneVideo.src = clip.url;
          }
          this.sceneVideo.hidden = false;
          this.sceneVideo.play().catch(() => {});
          if (this.petLayer) this.petLayer.classList.add("is-scene-hidden");
        } else if (clip && clip.type === "image" && this.sceneImg) {
          this.fullscreenSceneActive = true;
          if (this.sceneVideo) {
            this.sceneVideo.pause();
            this.sceneVideo.hidden = true;
          }
          this.sceneImg.src = clip.url;
          this.sceneImg.hidden = false;
          if (this.petLayer) this.petLayer.classList.add("is-scene-hidden");
        } else {
          this.fullscreenSceneActive = false;
          if (this.sceneVideo) {
            this.sceneVideo.pause();
            this.sceneVideo.hidden = true;
          }
          if (this.sceneImg) this.sceneImg.hidden = true;
          if (this.petLayer) this.petLayer.classList.remove("is-scene-hidden");
        }
        this.onSceneModeChange(key, this.fullscreenSceneActive);
      };

      if (shouldPuff) {
        this.playBubbleTransition(applyNow, originZone);
      } else {
        applyNow();
      }
      return Boolean(clip);
    }
  }

  window.PetStudio = PetStudio;
})();
