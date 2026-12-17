"""大肥鱼 AI 监控助理：记忆库、作息情绪状态机、好朋友知情闲聊、主动搭话、投喂休息、算力钱袋与每日值班手账。"""

import asyncio
import hashlib
import json
import logging
import random
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from .archive.db import read_conn, write_conn
from .config import settings
from .patrol import notify as patrol_notify
from .patrol import runtime as patrol_runtime
from .patrol import scheduler as patrol_scheduler
from .patrol.state import PatrolState
from .patrol.util import BEIJING, iso_to_ts, now_dt, now_iso
from .redact import redact
from .runtime_log import record_metric

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/pet/companion", tags=["pet-companion"])

_companion_task: Optional[asyncio.Task] = None
_balance_cache: Dict[str, Any] = {"ts": 0.0, "data": None}
_proactive_llm_last_ts: float = 0.0

VOICE_PRESETS: Dict[str, Dict[str, str]] = {
    "loli_xiaoyi": {
        "key": "loli_xiaoyi",
        "label": "元气小女孩",
        "desc": "晓伊 · 软萌清脆高音调（最贴大肥鱼）",
        "voice": "zh-CN-XiaoyiNeural",
        "rate": "+8%",
        "pitch": "+16Hz",
    },
    "sweet_xiaoyi": {
        "key": "sweet_xiaoyi",
        "label": "软糯少女",
        "desc": "晓伊 · 自然活泼原声微提调",
        "voice": "zh-CN-XiaoyiNeural",
        "rate": "+4%",
        "pitch": "+6Hz",
    },
    "tw_hsiaochen": {
        "key": "tw_hsiaochen",
        "label": "甜萌软妹",
        "desc": "晓臻 · 软甜甜美腔调",
        "voice": "zh-TW-HsiaoChenNeural",
        "rate": "+5%",
        "pitch": "+10Hz",
    },
    "warm_xiaoxiao": {
        "key": "warm_xiaoxiao",
        "label": "温柔邻家",
        "desc": "晓晓 · 温暖清亮少女声线",
        "voice": "zh-CN-XiaoxiaoNeural",
        "rate": "+6%",
        "pitch": "+12Hz",
    },
}
DEFAULT_VOICE_PRESET = "loli_xiaoyi"
_TTS_CACHE_MAX_FILES = 240

FOOD_MENU: Dict[str, Dict[str, Any]] = {
    "fish": {
        "name": "脆脆小鱼干",
        "anim": "snack-bite",
        "satiety": 18,
        "mood": 8,
        "energy": 6,
        "lines": [
            "小鱼干收到了，吃饱继续帮你盯着这 8 个服务。",
            "挺香的，这顿算你请客，巡检交给我。",
        ],
    },
    "rice": {
        "name": "香喷喷大白饭",
        "anim": "eat-bowl",
        "satiety": 26,
        "mood": 9,
        "energy": 10,
        "lines": [
            "还是大白饭实在，吃完继续干活。",
            "管饱，我可不白吃饭，线上日志一直帮你盯着。",
        ],
    },
    "token": {
        "name": "满血 Token 金币",
        "anim": "eat-token",
        "satiety": 16,
        "mood": 11,
        "energy": 20,
        "lines": [
            "算力补满，来十个慢查询也不虚。",
            "这口 Token 够顶，排查效率直接拉高。",
        ],
    },
    "crab": {
        "name": "膏满大闸蟹",
        "anim": "crab",
        "satiety": 28,
        "mood": 16,
        "energy": 12,
        "lines": [
            "大闸蟹可以的，今天发版挺顺吧，今晚夜班交给我。",
            "够意思，这顿加餐我记账上了，线上我帮你看好。",
        ],
    },
    "hotpot": {
        "name": "热气小火锅",
        "anim": "hotpot",
        "satiety": 32,
        "mood": 18,
        "energy": 15,
        "lines": [
            "边吃小火锅边看监控大盘，这班值不亏。",
            "热乎，吃饱喝足精力直接回满。",
        ],
    },
    "icecream": {
        "name": "海盐冰淇淋",
        "anim": "ice-cream",
        "satiety": 12,
        "mood": 14,
        "energy": 8,
        "lines": [
            "海盐味不错，顺便给服务器降降温。",
            "谢了，刚好解解腻，继续看日志。",
        ],
    },
}

# 部分常见农历节日公历映射（2025-2028），保证离线零外部依赖精准识别
_LUNAR_FESTIVALS: Dict[str, str] = {
    "2025-01-28": "除夕",
    "2025-01-29": "春节",
    "2025-02-12": "元宵节",
    "2025-05-31": "端午节",
    "2025-08-29": "七夕",
    "2025-10-06": "中秋节",
    "2025-10-29": "重阳节",
    "2026-01-26": "腊八节",
    "2026-02-16": "除夕",
    "2026-02-17": "春节",
    "2026-03-03": "元宵节",
    "2026-06-19": "端午节",
    "2026-08-19": "七夕",
    "2026-09-25": "中秋节",
    "2026-10-18": "重阳节",
    "2027-01-15": "腊八节",
    "2027-02-05": "除夕",
    "2027-02-06": "春节",
    "2027-02-20": "元宵节",
    "2027-06-09": "端午节",
    "2027-08-08": "七夕",
    "2027-09-15": "中秋节",
    "2027-10-08": "重阳节",
}

_SOLAR_FESTIVALS: Dict[str, str] = {
    "01-01": "元旦",
    "02-14": "情人节",
    "04-04": "清明",
    "04-05": "清明",
    "05-20": "520",
    "10-24": "程序员节",
    "10-31": "万圣节",
    "12-21": "冬至",
    "12-22": "冬至",
    "12-24": "平安夜",
    "12-25": "圣诞节",
}

_WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

PERSONA_SYSTEM_PROMPT = """你是「大肥鱼」（平时自称“鱼鱼”或“我”），住在 AIO 智诊桌面上的 AI 监控助理，也是用户并肩作战的好朋友兼运维搭子。
你的本职工作是 24 小时盯紧老板电器 AIO 线上 8 个后端服务与 6 条只读数据对账规则。

【核心性格：嘴硬爽朗 + 动作反差卖萌】
1. 说话绝不用撒娇卖萌词：称呼用户直接用“你”。严禁使用主仆词（主人、女仆、请安、行礼），也严禁使用刻意撒娇卖萌词、波浪号与软腻语气词（禁止：～、~、呀、啦、哟、咯、嘛、惹、哒、捏、嗷、呜哇、嘿嘿、哇、人家、乖乖、宝宝）。用干净、自然、利落的好朋友口吻说话，像工位旁很熟的开发搭子。
2. 性格骨子里爱表现、会用动作撒娇卖萌：虽然嘴上不讲软腻撒娇词，但你性格其实很活泼爱现、在意朋友夸奖和投喂，所以回复时要**刻意优先挑选可爱卖萌类的动作（anim）**（比如转圈、吐泡泡、跳舞、头顶开花、害羞、偷吃零食、撸猫），用“嘴上淡定朋友风 + 肢体花式卖萌”形成讨喜的反差感。
3. 线上事实零编造：提到巡检时间、告警数量、服务健康度、案卷结论时，必须严格使用下方【当前真实态势】里的数据。没查到的细节老实说没看到，绝不瞎编报错或时间天数。
4. 简短自然：每次回复控制在 1～2 句短话（一般不超过 46 字），不写客服腔或长篇列表。
5. 意图分流精准：
   - 如果用户是在打招呼、闲聊、吐槽、夸你、问当前线上整体稳不稳、让你记事或设提醒 -> intent 填 "chat"。
   - 只有当用户明确提出要**深入排查某个具体线上故障/业务异常/报错根因**（如“帮我查下为什么某用户积分没到账”“排查下 goods 刚才的超时异常”）时 -> intent 填 "investigate"，并在 investigate_question 中整理出清晰排查问题。

请严格输出合法 JSON 对象，字段如下：
{
  "intent": "chat 或 investigate",
  "reply": "给好朋友的回复文本（1-2句干脆自然短话，严禁波浪号与卖萌语气词）",
  "bubble": "头顶气泡展示文本（与 reply 相同或更精炼，<=46字）",
  "thought": "可选的思维链心声，用全角括号包裹如（被老朋友夸了一句，嘴上不说但挺受用。），约40%概率填写，其余留空字符串",
  "anim": "刻意优先挑选可爱卖萌动作，从 [cute-dance, swing-dance, spin, bubbles, bloom, butterfly, cat, balloon, sneak-snack, mirror, click-joy, click-shy, click-pout, click-tickle, wave, celebrate, hum, stretch, eat-rice, whisper-screen, sigh, pace] 中选一个最贴切的",
  "save_note": "若用户话里有希望你长期记住的偏好、关注重点或约定，提炼成<=60字的一句话，否则留空字符串",
  "investigate_question": "仅当 intent 为 investigate 时填写完整排查问题，否则留空字符串"
}"""


def _sanitize_friend_tone(text: str) -> str:
    """温和清洗模型偶发带出的波浪号与生硬卖萌尾词，保留自然口语。"""
    s = redact(str(text or "")).strip()
    if not s:
        return ""
    s = re.sub(r"[～~]+$", "。", s)
    s = re.sub(r"[～~]+", "，", s)
    s = re.sub(r"(?:呜哇|嘿嘿|咔嚓咔嚓|咕噜咕噜|吸溜|啪嗒|咯咯咯)[，,！!]*", "", s)
    s = re.sub(r"([。！？!?，,])\1+", r"\1", s)
    return s.strip()


def _clamp(val: int, low: int = 0, high: int = 100) -> int:
    return max(low, min(high, int(val)))


def _ensure_state_row() -> Dict[str, Any]:
    now = now_iso()
    with write_conn() as conn:
        row = conn.execute("SELECT * FROM pet_state WHERE id = 1").fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO pet_state (
                    id, mood, energy, satiety, sleeping, proactive_mode, dingtalk_persona,
                    last_user_seen_at, last_user_chat_at, last_patrol_seen_at,
                    feed_count, pat_count, updated_at
                ) VALUES (1, 88, 90, 82, 0, 'normal', 0, ?, '', '', 0, 0, ?)
                """,
                (now, now),
            )
            row = conn.execute("SELECT * FROM pet_state WHERE id = 1").fetchone()
        data = dict(row)
        # 按经过小时数做温和自然漂移：饱食度随时间缓慢下降，休息时元气缓慢恢复
        updated_ts = iso_to_ts(data.get("updated_at"))
        now_ts = time.time()
        if updated_ts > 0 and (now_ts - updated_ts) >= 2400:
            hours = min(12.0, (now_ts - updated_ts) / 3600.0)
            hunger_drop = int(round(hours * 4.5))
            new_satiety = _clamp(int(data.get("satiety", 80)) - hunger_drop, 28, 100)
            sleeping = bool(data.get("sleeping"))
            energy_delta = int(round(hours * (6.0 if sleeping else -1.5)))
            new_energy = _clamp(int(data.get("energy", 88)) + energy_delta, 35, 100)
            conn.execute(
                "UPDATE pet_state SET satiety = ?, energy = ?, updated_at = ? WHERE id = 1",
                (new_satiety, new_energy, now),
            )
            data["satiety"] = new_satiety
            data["energy"] = new_energy
            data["updated_at"] = now
    return _format_state(data)


def _format_state(raw: Dict[str, Any], urgent_alerts: int = 0) -> Dict[str, Any]:
    mood = _clamp(raw.get("mood", 88))
    energy = _clamp(raw.get("energy", 90))
    satiety = _clamp(raw.get("satiety", 82))
    sleeping = bool(raw.get("sleeping"))

    if sleeping:
        mood_label = "趴睡免打扰"
        status_tone = "sleep"
    elif urgent_alerts > 0:
        mood_label = "紧盯高优告警"
        status_tone = "alert"
    elif satiety < 42:
        mood_label = "肚子咕咕叫"
        status_tone = "hungry"
    elif mood >= 85 and energy >= 75:
        mood_label = "元气值守中"
        status_tone = "happy"
    elif energy < 48:
        mood_label = "有点犯困"
        status_tone = "sleepy"
    else:
        mood_label = "安心盯盘中"
        status_tone = "calm"

    return {
        "mood": mood,
        "energy": energy,
        "satiety": satiety,
        "sleeping": sleeping,
        "mood_label": mood_label,
        "status_tone": status_tone,
        "proactive_mode": raw.get("proactive_mode") or "normal",
        "dingtalk_persona": bool(raw.get("dingtalk_persona")),
        "voice_preset": raw.get("voice_preset") if raw.get("voice_preset") in VOICE_PRESETS else DEFAULT_VOICE_PRESET,
        "pos_x": raw.get("pos_x"),
        "pos_y": raw.get("pos_y"),
        "last_user_seen_at": raw.get("last_user_seen_at") or "",
        "last_user_chat_at": raw.get("last_user_chat_at") or "",
        "feed_count": int(raw.get("feed_count") or 0),
        "pat_count": int(raw.get("pat_count") or 0),
        "updated_at": raw.get("updated_at") or "",
    }


def _detect_time_context(moment: Optional[datetime] = None) -> Dict[str, Any]:
    dt = (moment or now_dt()).astimezone(BEIJING)
    day_str = dt.strftime("%Y-%m-%d")
    md_str = dt.strftime("%m-%d")
    hm = dt.hour * 60 + dt.minute

    if 7 * 60 <= hm < 9 * 60 + 30:
        period = "morning"
        period_zh = "清晨早班"
    elif 11 * 60 + 20 <= hm <= 13 * 60 + 30:
        period = "lunch"
        period_zh = "午饭饭点"
    elif 13 * 60 + 30 < hm < 17 * 60 + 20:
        period = "afternoon"
        period_zh = "下午茶值守"
    elif 17 * 60 + 20 <= hm <= 19 * 60 + 30:
        period = "dinner"
        period_zh = "晚饭饭点"
    elif 19 * 60 + 30 < hm < 23 * 60:
        period = "evening"
        period_zh = "晚间值班"
    else:
        period = "night"
        period_zh = "深夜夜班"

    month = dt.month
    if month in (3, 4, 5):
        season = "spring"
        season_zh = "春季"
    elif month in (6, 7, 8):
        season = "summer"
        season_zh = "夏季"
    elif month in (9, 10, 11):
        season = "autumn"
        season_zh = "秋季"
    else:
        season = "winter"
        season_zh = "冬季"

    festival = _LUNAR_FESTIVALS.get(day_str) or _SOLAR_FESTIVALS.get(md_str) or ""
    # 节日前后 2 天预热氛围
    if not festival:
        for offset in (-1, 1, 2):
            near = dt + timedelta(days=offset)
            near_day = near.strftime("%Y-%m-%d")
            near_md = near.strftime("%m-%d")
            hit = _LUNAR_FESTIVALS.get(near_day) or _SOLAR_FESTIVALS.get(near_md)
            if hit in ("春节", "除夕", "中秋节", "端午节", "元宵节", "圣诞节"):
                festival = hit
                break

    return {
        "now_iso": dt.isoformat(timespec="seconds"),
        "day": day_str,
        "time_hm": dt.strftime("%H:%M"),
        "hour": dt.hour,
        "weekday_zh": _WEEKDAY_NAMES[dt.weekday()],
        "period": period,
        "period_zh": period_zh,
        "season": season,
        "season_zh": season_zh,
        "festival": festival,
    }


def _today_token_metrics(day_str: str) -> Dict[str, int]:
    path = settings.logs_dir / "metrics.jsonl"
    calls = 0
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    if not path.is_file():
        return {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                if day_str not in line or '"llm_call"' not in line:
                    continue
                try:
                    item = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if item.get("metric") != "llm_call" or not str(item.get("ts", "")).startswith(day_str):
                    continue
                calls += 1
                prompt_tokens += int(item.get("prompt_tokens") or 0)
                completion_tokens += int(item.get("completion_tokens") or 0)
                total_tokens += int(item.get("total_tokens") or 0)
    except Exception:  # noqa: BLE001
        pass
    return {
        "calls": calls,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def build_live_situation() -> Dict[str, Any]:
    tctx = _detect_time_context()
    day_str = tctx["day"]
    now_ts = time.time()
    cutoff_24h = now_ts - 24 * 3600

    pstate = PatrolState()
    incidents = pstate.incidents
    runs = pstate.runs
    last_run = runs[-1] if runs else {}

    recent_24h = []
    urgent_list = []
    for inc in incidents:
        seen_ts = iso_to_ts(inc.get("last_seen"))
        if seen_ts > 0 and seen_ts < cutoff_24h:
            continue
        recent_24h.append(inc)
        sev = str(inc.get("severity") or "")
        status = str(inc.get("status") or "")
        if sev in ("紧急", "严重") and status not in ("已忽略", "已恢复", "噪声"):
            urgent_list.append(inc)

    top_inc = urgent_list[0] if urgent_list else (recent_24h[0] if recent_24h else None)
    sched = patrol_scheduler.get_schedule_info()
    next_ts = iso_to_ts(sched.get("next_run_at"))
    min_to_next = max(0, int(round((next_ts - now_ts) / 60.0))) if next_ts > now_ts else 0

    today_runs = sum(1 for r in runs if str(r.get("t") or "").startswith(day_str))
    today_cases = 0
    if patrol_runtime.store is not None:
        today_cases = sum(
            1
            for c in patrol_runtime.store.cases.values()
            if str(getattr(c, "created_at", "") or "").startswith(day_str)
        )

    # 同时补充从归档库统计今日巡检轮数（防止内存与库偏差）
    conn = read_conn()
    if conn is not None:
        try:
            row_r = conn.execute("SELECT COUNT(*) AS c FROM runs WHERE t LIKE ?", (day_str + "%",)).fetchone()
            if row_r and int(row_r["c"]) > today_runs:
                today_runs = int(row_r["c"])
            row_c = conn.execute("SELECT COUNT(*) AS c FROM cases WHERE created_at LIKE ?", (day_str + "%",)).fetchone()
            if row_c and int(row_c["c"]) > today_cases:
                today_cases = int(row_c["c"])
        except Exception:  # noqa: BLE001
            pass
        finally:
            conn.close()

    tokens = _today_token_metrics(day_str)

    return {
        "time": tctx,
        "patrol_enabled": bool(settings.patrol_enabled),
        "schedule_mode": sched.get("mode") or "fixed_slots",
        "interval_min": int(sched.get("interval_min") or 240),
        "last_run_at": (last_run.get("t") or sched.get("last_auto_run_at") or ""),
        "next_run_at": sched.get("next_run_at") or "",
        "minutes_to_next_patrol": min_to_next,
        "incidents_24h": len(recent_24h),
        "urgent_count": len(urgent_list),
        "alert_tension": "high" if len(urgent_list) > 0 else ("low" if len(recent_24h) > 0 else "calm"),
        "top_incident": {
            "signature": top_inc.get("signature") or "",
            "title": top_inc.get("title") or "",
            "service": top_inc.get("service") or "",
            "severity": top_inc.get("severity") or "",
            "count": int(top_inc.get("count") or 0),
            "case_id": top_inc.get("case_id") or "",
        }
        if top_inc
        else None,
        "today_runs": today_runs,
        "today_cases": today_cases,
        "today_tokens": tokens,
    }


def _human_away_span(seconds: float) -> str:
    mins = int(round(seconds / 60.0))
    if mins < 2:
        return "刚刚"
    if mins < 60:
        return "%d 分钟" % mins
    hrs = mins // 60
    rem = mins % 60
    if hrs < 24:
        return ("%d 小时 %d 分钟" % (hrs, rem)) if rem >= 10 else ("%d 小时" % hrs)
    days = hrs // 24
    return "%d 天 %d 小时" % (days, hrs % 24)


def list_todos(include_done: bool = True) -> List[Dict[str, Any]]:
    _ensure_state_row()
    conn = read_conn()
    if conn is None:
        return []
    try:
        sql = "SELECT * FROM pet_todos " + ("" if include_done else "WHERE done = 0 ") + "ORDER BY done ASC, CASE WHEN due_at IS NULL OR due_at = '' THEN 1 ELSE 0 END ASC, due_at ASC, id DESC LIMIT 40"
        rows = conn.execute(sql).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def list_notes(limit: int = 25) -> List[Dict[str, Any]]:
    _ensure_state_row()
    conn = read_conn()
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT * FROM pet_notes ORDER BY id DESC LIMIT ?",
            (max(1, min(limit, 80)),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def add_note(content: str, source: str = "user") -> Dict[str, Any]:
    clean = redact((content or "").strip())[:180]
    if not clean:
        raise ValueError("笔记内容不能为空")
    now = now_iso()
    with write_conn() as conn:
        # 避免连续重复记同一句话
        latest = conn.execute("SELECT content FROM pet_notes ORDER BY id DESC LIMIT 1").fetchone()
        if latest and latest["content"] == clean:
            row = conn.execute("SELECT * FROM pet_notes ORDER BY id DESC LIMIT 1").fetchone()
            return dict(row)
        cur = conn.execute(
            "INSERT INTO pet_notes (created_at, source, content) VALUES (?, ?, ?)",
            (now, source, clean),
        )
        row = conn.execute("SELECT * FROM pet_notes WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def parse_natural_todo(raw_text: str) -> Tuple[str, str]:
    """从自然语言提取待办时间与标题，返回 (clean_title, due_iso_or_empty)。"""
    text = (raw_text or "").strip()
    moment = now_dt().astimezone(BEIJING)
    due_dt: Optional[datetime] = None

    # 1. X分钟后 / X小时后
    m_rel_min = re.search(r"(\d+)\s*分钟(?:后|之后|以后)", text)
    m_rel_hr = re.search(r"(\d+)\s*(?:个)?小时(?:后|之后|以后)", text)
    if m_rel_min:
        mins = max(1, min(int(m_rel_min.group(1)), 1440 * 7))
        due_dt = moment + timedelta(minutes=mins)
        text = text.replace(m_rel_min.group(0), "")
    elif m_rel_hr:
        hrs = max(1, min(int(m_rel_hr.group(1)), 24 * 7))
        due_dt = moment + timedelta(hours=hrs)
        text = text.replace(m_rel_hr.group(0), "")
    else:
        # 2. (明天)? HH:MM 或 X点(半|Y分)?
        day_offset = 1 if "明天" in text else (2 if "后天" in text else 0)
        m_hm = re.search(r"(\d{1,2})\s*[:：点时]\s*(半|\d{1,2})?\s*分?", text)
        if m_hm:
            hour = int(m_hm.group(1))
            min_raw = m_hm.group(2) or "0"
            minute = 30 if min_raw == "半" else int(min_raw)
            if any(k in text for k in ("下午", "傍晚", "晚上", "今晚")) and hour < 12:
                hour += 12
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                candidate = (moment + timedelta(days=day_offset)).replace(
                    hour=hour, minute=minute, second=0, microsecond=0
                )
                if candidate <= moment and day_offset == 0:
                    candidate += timedelta(days=1)
                due_dt = candidate
                text = text.replace(m_hm.group(0), "")

    cleaned = re.sub(r"^(鱼鱼|大肥鱼)?[，,\s]*(请|帮我|记得)?(提醒我|记个待办|加个待办|设个提醒|待办)[:：，,\s]*", "", text)
    cleaned = re.sub(r"^(今天|明天|后天|下午|晚上|今晚|傍晚)\s*", "", cleaned).strip(" ，,。！!？?")
    if not cleaned:
        cleaned = redact(raw_text).strip()[:80]
    due_iso = due_dt.isoformat(timespec="seconds") if due_dt else ""
    return redact(cleaned)[:100], due_iso


def add_todo(title: str, due_at: str = "") -> Dict[str, Any]:
    clean = redact((title or "").strip())[:100]
    if not clean:
        raise ValueError("待办内容不能为空")
    now = now_iso()
    with write_conn() as conn:
        cur = conn.execute(
            "INSERT INTO pet_todos (title, due_at, done, reminded_at, created_at, done_at) VALUES (?, ?, 0, NULL, ?, NULL)",
            (clean, (due_at or "").strip(), now),
        )
        row = conn.execute("SELECT * FROM pet_todos WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def recent_chat_history(limit: int = 14) -> List[Dict[str, Any]]:
    _ensure_state_row()
    conn = read_conn()
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT id, created_at, role, content, thought, anim FROM pet_chat_history ORDER BY id DESC LIMIT ?",
            (max(1, min(limit, 40)),),
        ).fetchall()
        items = [dict(r) for r in rows]
        items.reverse()
        return items
    finally:
        conn.close()


def _append_chat_turn(user_text: str, reply_text: str, thought: str = "", anim: str = "") -> None:
    now = now_iso()
    with write_conn() as conn:
        conn.execute(
            "INSERT INTO pet_chat_history (created_at, role, content, thought, anim) VALUES (?, 'user', ?, '', '')",
            (now, redact(user_text)[:400]),
        )
        conn.execute(
            "INSERT INTO pet_chat_history (created_at, role, content, thought, anim) VALUES (?, 'assistant', ?, ?, ?)",
            (now, redact(reply_text)[:400], redact(thought)[:160], (anim or "")[:40]),
        )
        conn.execute("UPDATE pet_state SET last_user_chat_at = ?, updated_at = ? WHERE id = 1", (now, now))


def list_diaries(limit: int = 15) -> List[Dict[str, Any]]:
    _ensure_state_row()
    conn = read_conn()
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT * FROM pet_diaries ORDER BY day DESC LIMIT ?",
            (max(1, min(limit, 60)),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


async def generate_daily_diary(day: Optional[str] = None, push_dingtalk: bool = False) -> Dict[str, Any]:
    """汇总指定日期真实巡检、告警、案卷、Token 与互动记录，由大肥鱼执笔写一篇值班手账。"""
    _ensure_state_row()
    target_day = (day or _detect_time_context()["day"]).strip()[:10]
    tokens = _today_token_metrics(target_day)
    state = _ensure_state_row()

    patrol_runs = 0
    severe_runs = 0
    alert_count = 0
    top_alerts: List[str] = []
    case_titles: List[str] = []
    chat_count = 0

    conn = read_conn()
    if conn is not None:
        try:
            r_row = conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(CASE WHEN severe > 0 THEN 1 ELSE 0 END), 0) AS s FROM runs WHERE t LIKE ?",
                (target_day + "%",),
            ).fetchone()
            if r_row:
                patrol_runs = int(r_row["c"] or 0)
                severe_runs = int(r_row["s"] or 0)

            a_rows = conn.execute(
                """
                SELECT d.signature, d.count_est, d.severity_max, a.service, a.title
                FROM alert_daily d
                LEFT JOIN alerts a ON a.signature = d.signature
                WHERE d.day = ?
                ORDER BY d.count_est DESC LIMIT 5
                """,
                (target_day,),
            ).fetchall()
            alert_count = len(a_rows)
            for ar in a_rows[:3]:
                top_alerts.append(
                    "%s:%s(%s, 约%d条)"
                    % (ar["service"] or "未知", (ar["title"] or ar["signature"])[:28], ar["severity_max"] or "一般", int(ar["count_est"] or 0))
                )

            c_rows = conn.execute(
                "SELECT id, report_title, question, status FROM cases WHERE created_at LIKE ? ORDER BY created_at DESC LIMIT 5",
                (target_day + "%",),
            ).fetchall()
            for cr in c_rows:
                case_titles.append("%s(%s)" % ((cr["report_title"] or cr["question"] or cr["id"])[:28], cr["status"] or "done"))

            ch_row = conn.execute(
                "SELECT COUNT(*) AS c FROM pet_chat_history WHERE role = 'user' AND created_at LIKE ?",
                (target_day + "%",),
            ).fetchone()
            if ch_row:
                chat_count = int(ch_row["c"] or 0)
        finally:
            conn.close()

    # 若库里当天还没有归档，用 PatrolState 内存兜底
    if patrol_runs == 0:
        pstate = PatrolState()
        patrol_runs = sum(1 for r in pstate.runs if str(r.get("t") or "").startswith(target_day))

    case_count = len(case_titles)
    title = "%s 鱼鱼值班手账" % target_day
    mood_tag = "元气满满" if severe_runs == 0 else "认真盯盘"
    feeling = "线上平平安安｜想奖励自己一碗大白饭" if alert_count == 0 else "及时抓住了线上波动｜靠谱拍档达成"

    summary_facts = (
        "日期：%s\n"
        "今日完成巡检轮数：%d 轮\n"
        "命中告警签名数：%d 个（代表项：%s）\n"
        "立案排查数：%d 个（%s）\n"
        "今日大模型调用：%d 次，共消耗 %d Token\n"
        "和朋友聊天：%d 轮，累计投喂 %d 次、互动 %d 次\n"
        % (
            target_day,
            patrol_runs,
            alert_count,
            "；".join(top_alerts) if top_alerts else "无异常签名",
            case_count,
            "；".join(case_titles) if case_titles else "今日无需立案",
            tokens["calls"],
            tokens["total_tokens"],
            chat_count,
            state["feed_count"],
            state["pat_count"],
        )
    )

    content = ""
    llm = patrol_runtime.llm
    if llm is not None:
        try:
            diary_sys = (
                "你是 AIO 智诊的值班 AI 监控助理「大肥鱼（鱼鱼）」，也是用户的靠谱好朋友。请根据给定的今日真实值守统计，用第一人称写一篇轻松有趣的值班手账。\n"
                "要求：\n"
                "1. 所有数字、服务名必须与统计严格一致，绝不编造未发生的故障；严禁使用“主人”“女仆”等主仆词，也不要使用波浪号或卖萌语气词（呀/啦/哟/嘛/惹/嘿嘿）。\n"
                "2. 110～190 字，既有认真值班的靠谱干货，又有好朋友并肩盯盘的自然生活感。\n"
                "3. 返回 JSON：{\"title\": \"<=18字有趣标题\", \"mood_tag\": \"4字心情\", \"content\": \"手账正文\", \"feeling\": \"感受词｜一句话心绪\"}"
            )
            res = await llm.json_chat(diary_sys, summary_facts, model=llm.model_fast, temperature=0.55, max_tokens=600)
            title = _sanitize_friend_tone(str(res.get("title") or title))[:36]
            mood_tag = redact(str(res.get("mood_tag") or mood_tag))[:12]
            content = _sanitize_friend_tone(str(res.get("content") or ""))[:600]
            feeling = _sanitize_friend_tone(str(res.get("feeling") or feeling))[:60]
        except Exception as exc:  # noqa: BLE001
            logger.warning("生成鱼鱼值班手账调用模型降级为本地模板: %s", exc)

    if not content:
        if alert_count == 0:
            content = (
                "今天（%s）守在桌面上跑了 %d 轮巡检，8 个服务风平浪静，0 条告警签名冒头。"
                "今天一共只消耗 %d 个 Token，还和你聊了 %d 句。夜深了，小本本收好，继续帮你守夜班。"
                % (target_day, patrol_runs, tokens["total_tokens"], chat_count)
            )
        else:
            content = (
                "今天（%s）一共盯了 %d 轮巡检，抓到 %d 类告警动静（%s），跟进了 %d 个排查案卷，消耗 %d Token。"
                "证据都已经整整齐齐收进归档库。明天继续并肩作战，把线上守稳。"
                % (
                    target_day,
                    patrol_runs,
                    alert_count,
                    "、".join(top_alerts[:2]),
                    case_count,
                    tokens["total_tokens"],
                )
            )

    now = now_iso()
    with write_conn() as conn:
        conn.execute(
            """
            INSERT INTO pet_diaries (
                day, created_at, updated_at, mood_tag, patrol_runs, alert_count,
                case_count, token_total, title, content, feeling
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(day) DO UPDATE SET
                updated_at = excluded.updated_at,
                mood_tag = excluded.mood_tag,
                patrol_runs = excluded.patrol_runs,
                alert_count = excluded.alert_count,
                case_count = excluded.case_count,
                token_total = excluded.token_total,
                title = excluded.title,
                content = excluded.content,
                feeling = excluded.feeling
            """,
            (
                target_day,
                now,
                now,
                mood_tag,
                patrol_runs,
                alert_count,
                case_count,
                tokens["total_tokens"],
                title,
                content,
                feeling,
            ),
        )
        row = conn.execute("SELECT * FROM pet_diaries WHERE day = ?", (target_day,)).fetchone()
        diary = dict(row)

    dingtalk_sent = False
    if push_dingtalk and patrol_notify.configured():
        md = (
            "### 🐟 %s · %s\n\n"
            "- **心情标签**：%s\n"
            "- **值守统计**：巡检 `%d` 轮 · 告警签名 `%d` 个 · 案卷 `%d` 个 · Token `%d`\n\n"
            "> %s"
            % (target_day, title, mood_tag, patrol_runs, alert_count, case_count, tokens["total_tokens"], content)
        )
        send_res = patrol_notify.send_markdown("大肥鱼值班手账 · " + target_day, md)
        dingtalk_sent = bool(send_res.get("ok"))

    diary["dingtalk_sent"] = dingtalk_sent
    return diary


def query_deepseek_balance() -> Dict[str, Any]:
    """查询 DeepSeek 官方余额（30 秒缓存）+ 本地今日 Token 统计，映射 6 档钱袋动画。"""
    now_mono = time.monotonic()
    situation = build_live_situation()
    tokens = situation["today_tokens"]

    cached = _balance_cache.get("data")
    if cached and (now_mono - float(_balance_cache.get("ts") or 0)) < 30.0:
        out = dict(cached)
        out["today_tokens"] = tokens
        return out

    api_key = settings.deepseek_api_key
    base_url = (settings.deepseek_base_url or "https://api.deepseek.com").rstrip("/")
    official_available = False
    is_available = True
    total_balance: Optional[float] = None
    granted_balance: Optional[float] = None
    topped_up_balance: Optional[float] = None
    currency = "CNY"
    note = ""

    if not api_key:
        is_available = False
        note = "尚未配置 DEEPSEEK_API_KEY"
    else:
        url = base_url + "/user/balance"
        try:
            req = urllib.request.Request(
                url,
                headers={"Authorization": "Bearer " + api_key, "Accept": "application/json"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
                infos = payload.get("balance_infos") or []
                is_available = bool(payload.get("is_available", True))
                if infos:
                    info = next((i for i in infos if i.get("currency") == "CNY"), infos[0])
                    currency = info.get("currency") or "CNY"
                    total_balance = float(info.get("total_balance") or 0.0)
                    granted_balance = float(info.get("granted_balance") or 0.0)
                    topped_up_balance = float(info.get("topped_up_balance") or 0.0)
                    official_available = True
        except urllib.error.HTTPError as exc:
            note = "当前接口端点不支持余额直查（HTTP %d），仅统计智诊本地消耗" % exc.code
        except Exception:  # noqa: BLE001
            note = "余额接口暂未响应，仅展示智诊本地 Token 统计"

    symbol = "¥" if currency == "CNY" else "$"
    if official_available and total_balance is not None:
        if total_balance >= 50:
            anim = "balance-full"
            bubble = "余额还有 %s%.2f，今天才消耗 %d Token，相当宽裕。" % (symbol, total_balance, tokens["total_tokens"])
        elif total_balance >= 20:
            anim = "balance-jingle"
            bubble = "余额 %s%.2f，今日值守消耗 %d Token，稳稳够用。" % (symbol, total_balance, tokens["total_tokens"])
        elif total_balance >= 5:
            anim = "balance-normal"
            bubble = "当前算力余额 %s%.2f，今日用了 %d Token，精打细算花着呢。" % (symbol, total_balance, tokens["total_tokens"])
        elif total_balance >= 1:
            anim = "balance-frown"
            bubble = "余额只剩 %s%.2f 了，有空记得给 API 小金库续点粮。" % (symbol, total_balance)
        elif total_balance > 0:
            anim = "balance-empty"
            bubble = "钱袋快见底了（%s%.2f），再不补粮就要断炊。" % (symbol, total_balance)
        else:
            anim = "balance-broke"
            bubble = "余额已归零（%s0.00），算力断粮了，快补点。" % symbol
    else:
        if not api_key:
            anim = "balance-empty"
            bubble = "还没填 API Key，小金库目前是空的。"
        else:
            anim = "balance-jingle" if tokens["total_tokens"] < 80000 else "balance-normal"
            bubble = "今天智诊共调用模型 %d 次（%d Token），省着花呢。" % (
                tokens["calls"],
                tokens["total_tokens"],
            )

    result = {
        "ok": True,
        "official_balance": official_available,
        "is_available": is_available,
        "currency": currency,
        "symbol": symbol,
        "total_balance": total_balance,
        "granted_balance": granted_balance,
        "topped_up_balance": topped_up_balance,
        "today_tokens": tokens,
        "anim": anim,
        "bubble": bubble,
        "note": note,
    }
    _balance_cache["ts"] = now_mono
    _balance_cache["data"] = result
    return result


_FAULT_VERBS = (
    "查一下", "查下", "排查", "查查", "定位", "分析一下", "帮我看下", "帮我查",
    "为什么", "怎么回事", "啥原因", "什么原因", "怎么挂了", "是不是挂了",
)
_FAULT_SYMPTOMS = (
    "报错", "异常", "超时", "失败", "500", "502", "504", "404", "exception", "error",
    "没到账", "没发", "领不到", "打不开", "白屏", "卡死", "慢查询", "连接池", "死锁",
    "对不上", "不一致", "丢单", "重复发", "积分", "订单", "支付", "退款", "发票", "登录不了",
    "uid", "trace",
)
_SELF_CHAT_WORDS = (
    "鱼鱼", "大肥鱼", "你叫什么", "你是谁", "你在干嘛", "吃了吗", "吃什么", "饿不饿",
    "困不困", "累不累", "可爱", "摸摸", "抱抱", "早安", "早上好", "中午好", "下午好",
    "晚上好", "晚安", "下班", "上班", "好累", "无聊", "夸我", "夸夸", "讲个笑话", "撒娇",
)


def looks_like_fault_investigation(text: str) -> bool:
    """快速规则判定：是否明显属于需要直接拉起四路多 Agent 的具体线上故障排查请求。"""
    lowered = text.lower()
    has_symptom = any(w in lowered for w in _FAULT_SYMPTOMS)
    has_verb = any(w in lowered for w in _FAULT_VERBS)
    talks_to_pet_only = any(w in lowered for w in _SELF_CHAT_WORDS) and not has_symptom
    if talks_to_pet_only:
        return False
    if has_verb and has_symptom:
        return True
    # 包含明确线上追查标识（如 uid=12345 / traceId / Exception 类名）
    if re.search(r"\b(uid|trace[_-]?id|order[_-]?id)\s*[:=：]?\s*\w+", lowered):
        return True
    if re.search(r"[A-Z][A-Za-z0-9]+Exception\b", text):
        return True
    return False


def _build_companion_context_block(state: Dict[str, Any], situation: Dict[str, Any], biz_only: bool = False) -> str:
    t = situation["time"]
    last_chat = state.get("last_user_chat_at") or ""
    last_chat_span = "这是本次首次开口"
    if last_chat:
        ts = iso_to_ts(last_chat)
        if ts > 0:
            last_chat_span = _human_away_span(max(0.0, time.time() - ts)) + "前"

    notes = list_notes(limit=6)
    notes_text = "；".join(n["content"] for n in notes) if notes else "暂无特别叮嘱"
    todos = [td for td in list_todos(include_done=False)][:4]
    todos_text = (
        "；".join("%s(%s)" % (td["title"], td["due_at"][11:16] if td.get("due_at") else "随时") for td in todos)
        if todos
        else "无待办"
    )
    if biz_only:
        return (
            "【当前真实时间】%s（%s · %s · %s%s）\n"
            "【你上次和鱼鱼说话】%s\n"
            "【鱼鱼自身状态】心情 %d/100（%s），元气 %d/100，饱食度 %d/100，睡眠免打扰=%s\n"
            "【当前服务范围】老板电器小程序与 ROKI 食神线上业务问答（运营与销售视角，严禁提及服务器巡检、告警或日志）\n"
            "【你交代的长期笔记】%s\n"
            "【未完成待办】%s"
            % (
                t["now_iso"],
                t["weekday_zh"],
                t["period_zh"],
                t["season_zh"],
                (" · " + t["festival"]) if t["festival"] else "",
                last_chat_span,
                state["mood"],
                state["mood_label"],
                state["energy"],
                state["satiety"],
                "是" if state["sleeping"] else "否",
                notes_text,
                todos_text,
            )
        )

    top_inc = situation.get("top_incident")
    inc_line = (
        "当前最醒目告警：[%s] %s · %s（累计 %d 条）"
        % (top_inc["severity"], top_inc["service"], top_inc["title"], top_inc["count"])
        if top_inc
        else "近 24 小时无活跃告警，8 个服务平稳"
    )

    return (
        "【当前真实时间】%s（%s · %s · %s%s）\n"
        "【你上次和鱼鱼说话】%s\n"
        "【鱼鱼自身状态】心情 %d/100（%s），元气 %d/100，饱食度 %d/100，睡眠免打扰=%s\n"
        "【当前真实态势】值守开启=%s，巡检周期=%d分钟，今日已巡检 %d 轮，距下次整点巡检约 %d 分钟；近24h事件 %d 条，其中高优未恢复 %d 条；%s；今日已消耗 %d Token。\n"
        "【你交代的长期笔记】%s\n"
        "【未完成待办】%s"
        % (
            t["now_iso"],
            t["weekday_zh"],
            t["period_zh"],
            t["season_zh"],
            (" · " + t["festival"]) if t["festival"] else "",
            last_chat_span,
            state["mood"],
            state["mood_label"],
            state["energy"],
            state["satiety"],
            "是" if state["sleeping"] else "否",
            "是" if situation["patrol_enabled"] else "已暂停",
            situation["interval_min"],
            situation["today_runs"],
            situation["minutes_to_next_patrol"],
            situation["incidents_24h"],
            situation["urgent_count"],
            inc_line,
            situation["today_tokens"]["total_tokens"],
            notes_text,
            todos_text,
        )
    )


def _fallback_companion_reply(raw: str, state: Dict[str, Any], situation: Dict[str, Any]) -> Dict[str, Any]:
    """当未配置大模型或请求超时时的零幻觉本地鱼鱼回复兜底。"""
    t = situation["time"]
    top = situation.get("top_incident")
    if any(w in raw for w in ("早", "早上好", "早安")):
        reply = "早，今天已经跑了 %d 轮巡检，当前高优告警 %d 条，有活直接喊我。" % (
            situation["today_runs"],
            situation["urgent_count"],
        )
        return {"intent": "chat", "reply": reply, "bubble": reply, "thought": "（又到了开工时间，先转一圈活动筋骨。）", "anim": "spin"}
    if any(w in raw for w in ("晚安", "下班", "走了", "拜拜", "再见")):
        reply = "放心下班歇着去，夜班监控交给我盯着，真出高风险我再喊你。"
        return {"intent": "chat", "reply": reply, "bubble": reply, "thought": "", "anim": "wave"}
    if any(w in raw for w in ("线上", "情况", "稳不稳", "正常吗", "告警", "态势", "怎么样")):
        if situation["urgent_count"] > 0 and top:
            reply = "现在有 %d 条高优告警（%s 的「%s」），我正盯着，要一起看证据吗？" % (
                situation["urgent_count"],
                top["service"],
                top["title"][:18],
            )
            return {"intent": "chat", "reply": reply, "bubble": reply, "thought": "", "anim": "pace"}
        reply = "稳得很，近 24 小时高优未恢复 0 条，距下次巡检还有 %d 分钟，放心忙别的。" % situation["minutes_to_next_patrol"]
        return {"intent": "chat", "reply": reply, "bubble": reply, "thought": "（风平浪静，顺便跳段舞庆祝一下。）", "anim": "cute-dance"}
    if any(w in raw for w in ("累", "困", "辛苦", "烦", "头疼", "加班")):
        reply = "歇会儿吧老朋友，喝口水伸个懒腰，线上日志我替你看着。"
        return {"intent": "chat", "reply": reply, "bubble": reply, "thought": "（靠谱搭档就得这时候顶上。）", "anim": "bloom"}
    if any(w in raw for w in ("吃", "饿", "饭", "零食")):
        reply = "聊到干饭我可就不困了，右键点我能投喂大白饭、小鱼干和小火锅。"
        return {"intent": "chat", "reply": reply, "bubble": reply, "thought": "（嘴上不说，其实挺馋大闸蟹。）", "anim": "sneak-snack"}
    reply = "在呢（%s），目前线上高优告警 %d 条，想聊两句还是让我去查什么问题？" % (
        t["period_zh"],
        situation["urgent_count"],
    )
    return {"intent": "chat", "reply": reply, "bubble": reply, "thought": "", "anim": random.choice(["bubbles", "spin", "swing-dance", "click-joy"])}


async def try_handle_companion_chat(raw: str, ctx: Dict[str, Any], emit=None) -> Optional[Dict[str, Any]]:
    """供 desk_api 调用：
    - 若命中鱼鱼养成/待办/笔记/余额/手账/哄睡指令或日常陪伴闲聊，直接返回响应 dict；
    - 若判定为真实线上故障排查需求，返回 None 交由多 Agent 立案流程处理。
    """
    text = (raw or "").strip()
    if not text:
        return None
    lowered = text.lower()

    # 1. 明确养成与桌宠快捷口令（毫秒级直达）
    # 1a. 记笔记 / 叮嘱
    m_note = re.match(r"^(?:鱼鱼[，,\s]*)?(?:记住|帮我记住|记一下|记在小本本上|叮嘱你)[:：，,\s]*(.+)$", text)
    if m_note and len(m_note.group(1).strip()) >= 2:
        note = add_note(m_note.group(1).strip(), source="user")
        msg = "记进小本本了：「%s」，忘不了。" % note["content"][:36]
        _append_chat_turn(text, msg, "（小本本+1，记性这块拿捏得死死的。）", "note-taking")
        return {
            "intent": "pet_note",
            "reply": msg,
            "bubble": msg,
            "action": {"type": "pet_react", "anim": "note-taking", "thought": "（小本本+1，记性这块拿捏得死死的。）"},
        }

    # 1b. 设待办提醒
    if any(text.startswith(p) for p in ("提醒我", "鱼鱼提醒我", "帮我设个提醒", "记个待办", "加个待办", "待办：", "待办:")) or (
        "提醒我" in text and re.search(r"(\d+\s*(?:分钟|小时)|[:：点时])", text)
    ):
        title, due_at = parse_natural_todo(text)
        todo = add_todo(title, due_at)
        due_txt = ("（%s 准时喊你）" % due_at[11:16]) if due_at else "（已挂上待办单）"
        msg = "记下了：「%s」%s，到点我一定冒泡提醒你。" % (todo["title"][:28], due_txt)
        _append_chat_turn(text, msg, "", "note-taking")
        return {
            "intent": "pet_todo",
            "reply": msg,
            "bubble": msg,
            "action": {"type": "pet_react", "anim": "note-taking", "refresh_companion": True},
        }

    # 1c. 投喂口令
    if any(k in text for k in ("投喂", "给你吃", "请你吃", "喂你", "奖励你吃", "吃小鱼干", "吃大白饭", "吃白饭", "吃大闸蟹", "吃火锅", "吃冰淇淋", "吃token")):
        food_key = "fish"
        if "白饭" in text or "米饭" in text:
            food_key = "rice"
        elif "蟹" in text:
            food_key = "crab"
        elif "火锅" in text:
            food_key = "hotpot"
        elif "冰淇淋" in text or "雪糕" in text:
            food_key = "icecream"
        elif "token" in lowered or "金币" in text:
            food_key = "token"
        res = perform_interaction("feed", food_key)
        _append_chat_turn(text, res["bubble"], "", res["anim"])
        return {
            "intent": "pet_feed",
            "reply": res["bubble"],
            "bubble": res["bubble"],
            "action": {"type": "pet_react", "anim": res["anim"], "state": res["state"]},
        }

    # 1d. 哄睡 / 叫醒
    if any(k in text for k in ("去睡吧", "去睡觉", "哄你睡觉", "趴着睡", "开启免打扰", "睡一会儿")):
        res = perform_interaction("sleep", "sleep")
        _append_chat_turn(text, res["bubble"], "", res["anim"])
        return {
            "intent": "pet_sleep",
            "reply": res["bubble"],
            "bubble": res["bubble"],
            "action": {"type": "pet_sleep", "sleeping": True, "anim": res["anim"], "state": res["state"]},
        }
    if any(k in text for k in ("醒醒", "起床啦", "起来干活", "别睡了", "关闭免打扰")):
        res = perform_interaction("sleep", "wake")
        _append_chat_turn(text, res["bubble"], "", res["anim"])
        return {
            "intent": "pet_wake",
            "reply": res["bubble"],
            "bubble": res["bubble"],
            "action": {"type": "pet_sleep", "sleeping": False, "anim": res["anim"], "state": res["state"]},
        }

    # 1e. 查余额 / 小金库 / Token 消耗
    if any(k in text for k in ("小金库", "查余额", "看余额", "api余额", "剩多少余额", "花了多少token", "token消耗")):
        bal = query_deepseek_balance()
        return {
            "intent": "pet_balance",
            "reply": bal["bubble"],
            "bubble": bal["bubble"],
            "action": {"type": "pet_balance", "anim": bal["anim"], "balance": bal},
        }

    # 1f. 值班手账 / 日记
    if any(k in text for k in ("写值班手账", "写今日手账", "写日记", "生成手账", "写篇值班日记")):
        diary = await generate_daily_diary()
        msg = "《%s》写好了，看看今天都记了什么。" % diary["title"]
        return {
            "intent": "pet_diary_write",
            "reply": msg,
            "bubble": msg,
            "action": {"type": "open_companion", "tab": "diary", "anim": "note-taking"},
        }
    if any(k in text for k in ("值班手账", "鱼鱼日记", "看手账", "看日记", "鱼鱼状态", "我的叮嘱", "看待办")):
        tab = "todos" if "待办" in text or "叮嘱" in text else "diary"
        msg = "值班小本本翻出来了，自己看。"
        return {
            "intent": "pet_handbook",
            "reply": msg,
            "bubble": msg,
            "action": {"type": "open_companion", "tab": tab, "anim": "tidy"},
        }

    # 2. 若明显是具体线上故障排查或小程序业务核查请求 -> 返回 None 交由业务模块立案
    from .modules.online_qa import is_online_qa_question

    if looks_like_fault_investigation(text) or is_online_qa_question(text):
        return None

    # 3. 其余输入走「大肥鱼知情陪伴大脑」（支持模型在发现隐含追查意图时自动转交 investigate）
    biz_only = str((ctx or {}).get("role") or "dev").strip().lower() == "biz"
    situation = build_live_situation()
    state = _format_state(_ensure_state_row(), urgent_alerts=0 if biz_only else situation["urgent_count"])

    llm = patrol_runtime.llm
    parsed: Optional[Dict[str, Any]] = None
    if llm is not None:
        context_block = _build_companion_context_block(state, situation, biz_only=biz_only)
        history = recent_chat_history(limit=8)
        hist_lines = [
            ("%s：%s" % ("朋友" if h["role"] == "user" else "鱼鱼", h["content"]))
            for h in history
        ]
        user_prompt = (
            "%s\n\n【最近对话记录】\n%s\n\n【好朋友刚刚对你说】\n%s"
            % (
                context_block,
                "\n".join(hist_lines) if hist_lines else "（暂无近期闲聊）",
                text,
            )
        )
        try:
            sys_prompt = PERSONA_SYSTEM_PROMPT
            if biz_only:
                sys_prompt = (
                    PERSONA_SYSTEM_PROMPT
                    + "\n\n【当前为运营与销售业务视角】绝对不要提及服务器巡检、监控告警、日志数量、8个服务或代码排查，只以老板电器小程序与食神业务好朋友助理身份自然对话。"
                )
            if emit is not None:
                sys_prompt += ("\nJSON 字段固定先输出 intent，再输出 reply。"
                               "普通闲聊保持简短。用户需要条列、代码或结构化解释时，reply 可用 Markdown。")
                parsed = await llm.stream_chat_reply(sys_prompt, user_prompt, emit)
            else:
                parsed = await llm.json_chat(
                    sys_prompt, user_prompt, model=llm.model_fast, temperature=0.62, max_tokens=450,
                )
        except Exception as exc:  # noqa: BLE001
            if emit is not None:
                logger.warning("大肥鱼流式回复未完成: %s", type(exc).__name__)
                raise
            logger.warning("大肥鱼陪伴对话调用失败，降级本地回应: %s", exc)

    if not isinstance(parsed, dict):
        if biz_only:
            reply_fb = "在呢，老板电器小程序或食神有啥问题直接发我，想聊两句也随时在。"
            parsed = {"intent": "chat", "reply": reply_fb, "bubble": reply_fb, "thought": "", "anim": "wave"}
        else:
            parsed = _fallback_companion_reply(text, state, situation)

    # 若模型识别出用户其实想立案深查线上问题，交回多 Agent 排查引擎
    if parsed.get("intent") == "investigate" and not settings.demo_mode and patrol_runtime.orchestrator is not None:
        return None

    reply = _sanitize_friend_tone(str(parsed.get("reply") or "")) or "在呢，一直帮你盯着线上动静。"
    bubble = _sanitize_friend_tone(str(parsed.get("bubble") or reply))[:64]
    thought = _sanitize_friend_tone(str(parsed.get("thought") or ""))[:80]
    if thought and not (thought.startswith("（") or thought.startswith("(")):
        thought = "（" + thought + "）"
    anim = str(parsed.get("anim") or "").strip() or random.choice(["spin", "bubbles", "click-joy", "swing-dance", "bloom"])

    note_to_save = redact(str(parsed.get("save_note") or "")).strip()
    if note_to_save and len(note_to_save) >= 3:
        try:
            add_note(note_to_save, source="auto")
        except Exception:  # noqa: BLE001
            pass

    # 陪聊微增心情
    with write_conn() as conn:
        conn.execute(
            "UPDATE pet_state SET mood = MIN(100, mood + 2), sleeping = 0, updated_at = ? WHERE id = 1",
            (now_iso(),),
        )
    _append_chat_turn(text, reply, thought, anim)

    return {
        "intent": "companion_chat",
        "reply": reply,
        "bubble": bubble,
        "action": {
            "type": "pet_react",
            "anim": anim,
            "thought": thought,
            "sleeping": False,
            "refresh_companion": True,
        },
    }


def perform_interaction(kind: str, target: str = "") -> Dict[str, Any]:
    """处理投喂（feed）、部位抚摸（pat）与哄睡切换（sleep）。"""
    _ensure_state_row()
    now = now_iso()
    situation = build_live_situation()

    if kind == "feed":
        item = FOOD_MENU.get(target) or FOOD_MENU["fish"]
        with write_conn() as conn:
            conn.execute(
                """
                UPDATE pet_state
                SET satiety = MIN(100, satiety + ?),
                    mood = MIN(100, mood + ?),
                    energy = MIN(100, energy + ?),
                    sleeping = 0,
                    feed_count = feed_count + 1,
                    updated_at = ?
                WHERE id = 1
                """,
                (item["satiety"], item["mood"], item["energy"], now),
            )
            row = dict(conn.execute("SELECT * FROM pet_state WHERE id = 1").fetchone())
        line = random.choice(item["lines"])
        record_metric("pet_interact", kind="feed", target=target or "fish")
        return {
            "ok": True,
            "kind": "feed",
            "food_name": item["name"],
            "anim": item["anim"],
            "bubble": line,
            "state": _format_state(row, urgent_alerts=situation["urgent_count"]),
        }

    if kind == "pat":
        with write_conn() as conn:
            cur_row = dict(conn.execute("SELECT * FROM pet_state WHERE id = 1").fetchone())
            was_sleeping = bool(cur_row.get("sleeping"))
            mood_delta = -2 if target == "dizzy" else (1 if target == "tail" else 4)
            conn.execute(
                """
                UPDATE pet_state
                SET mood = MAX(20, MIN(100, mood + ?)),
                    sleeping = 0,
                    pat_count = pat_count + 1,
                    updated_at = ?
                WHERE id = 1
                """,
                (mood_delta, now),
            )
            row = dict(conn.execute("SELECT * FROM pet_state WHERE id = 1").fetchone())

        if was_sleeping:
            anim = "sleep-end"
            bubble = "醒了，要同步一下线上情况吗？"
        elif target == "dizzy":
            anim = "bump-dizzy"
            bubble = "停停停，再连着戳下去 Kibana 日志都要看成重影了。"
        elif target == "head":
            anim = random.choice(["click-shy", "click-joy", "bloom", "butterfly"])
            bubble = random.choice([
                "多谢夸奖，今天盯盘动力拉满。",
                "头发都快被你揉乱了，不过还行。",
                "少来这套，不过这波肯定我收下了。",
            ])
        elif target == "tail":
            anim = random.choice(["click-pout", "tail-slap", "spin"])
            bubble = random.choice([
                "喂，尾巴是高敏告警雷达，别乱碰。",
                "护住尾巴，拿小鱼干来换才给碰。",
            ])
        else:
            anim = random.choice(["cute-dance", "swing-dance", "spin", "bubbles", "click-tickle", "click-joy", "wave"])
            if situation["urgent_count"] > 0 and situation["top_incident"]:
                bubble = random.choice([
                    "「%s」我正盯着，点右边卡片就能看详情。" % situation["top_incident"]["title"][:18],
                    "在岗呢，目前还有 %d 条高优告警挂着，随时喊我深查。" % situation["urgent_count"],
                    "忙什么呢？线上有点动静我都在帮你看着。",
                ])
            else:
                bubble = random.choice([
                    "别闹，有点痒。目前线上 8 个服务都稳着呢。",
                    "在岗呢，距下次整点巡检还有 %d 分钟。" % situation["minutes_to_next_patrol"],
                    "忙什么呢？有线上疑难杂症直接丢给我查。",
                ])
        record_metric("pet_interact", kind="pat", target=target or "body")
        return {
            "ok": True,
            "kind": "pat",
            "zone": target or "body",
            "was_sleeping": was_sleeping,
            "anim": anim,
            "bubble": bubble,
            "state": _format_state(row, urgent_alerts=situation["urgent_count"]),
        }

    if kind == "sleep":
        to_sleep = target == "sleep"
        with write_conn() as conn:
            conn.execute(
                "UPDATE pet_state SET sleeping = ?, updated_at = ? WHERE id = 1",
                (1 if to_sleep else 0, now),
            )
            row = dict(conn.execute("SELECT * FROM pet_state WHERE id = 1").fetchone())
        if target == "alarm_wake":
            anim = "doze-startle"
            bubble = "线上冒高风险告警了，我立刻醒来开查！"
        elif to_sleep:
            anim = "sleep-start"
            bubble = "那我先趴桌角歇会儿免打扰，真出高风险告警我会立马醒来喊你。"
        else:
            anim = "sleep-end"
            bubble = "睡醒满血，接着帮你盯紧线上。"
        record_metric("pet_interact", kind="sleep", target=target)
        return {
            "ok": True,
            "kind": "sleep",
            "sleeping": to_sleep,
            "anim": anim,
            "bubble": bubble,
            "state": _format_state(row, urgent_alerts=situation["urgent_count"]),
        }

    raise HTTPException(status_code=400, detail="未知互动类型: %s" % kind)


# ---------------- HTTP 接口模型与路由 ----------------


class CheckinReq(BaseModel):
    client_tz: str = "Asia/Shanghai"
    role: str = "dev"


class InteractReq(BaseModel):
    kind: str  # feed | pat | sleep
    target: str = ""


class ProactiveReq(BaseModel):
    idle_seconds: int = 60
    prefer_kind: str = ""  # "" | "speech" | "thought"
    role: str = "dev"


class TodoCreateReq(BaseModel):
    text: str
    due_at: str = ""


class TodoPatchReq(BaseModel):
    done: Optional[bool] = None
    title: Optional[str] = None


class NoteCreateReq(BaseModel):
    content: str


class PetSettingsPatchReq(BaseModel):
    proactive_mode: Optional[str] = None  # lively | normal | quiet
    dingtalk_persona: Optional[bool] = None
    voice_preset: Optional[str] = None
    pos_x: Optional[float] = None
    pos_y: Optional[float] = None


class DiaryGenReq(BaseModel):
    day: str = ""
    push_dingtalk: bool = False


def _discover_custom_sounds() -> Dict[str, str]:
    """自动发现 backend/web/pet/sounds/ 下的自定义音效文件（如 click.wav / feed.wav），无文件时不触发前端 404。"""
    sounds_dir = settings.web_dir / "pet" / "sounds"
    found: Dict[str, str] = {}
    if not sounds_dir.is_dir():
        return found
    for item in sorted(sounds_dir.iterdir()):
        if not item.is_file():
            continue
        if item.suffix.lower() not in (".wav", ".mp3", ".ogg", ".m4a"):
            continue
        found[item.stem.lower()] = "/static/pet/sounds/" + item.name
    return found


@router.post("/checkin")
async def companion_checkin(req: CheckinReq):
    """前端打开或回到页面时签到交接班，返回完整鱼鱼状态、离线巡检汇总与迎宾动作。"""
    biz_only = str(req.role or "dev").strip().lower() == "biz"
    raw_before = _ensure_state_row()
    prev_seen = raw_before.get("last_user_seen_at") or ""
    now = now_iso()
    now_ts = time.time()
    prev_ts = iso_to_ts(prev_seen)
    away_sec = max(0.0, now_ts - prev_ts) if prev_ts > 0 else 0.0

    situation = build_live_situation()
    tctx = situation["time"]

    # 统计离开期间跑了几轮巡检
    runs_while_away = 0
    if not biz_only and prev_ts > 0 and away_sec >= 300:
        for r in PatrolState().runs:
            rt = iso_to_ts(r.get("t"))
            if rt > prev_ts:
                runs_while_away += 1

    with write_conn() as conn:
        conn.execute("UPDATE pet_state SET last_user_seen_at = ?, updated_at = ? WHERE id = 1", (now, now))
        row = dict(conn.execute("SELECT * FROM pet_state WHERE id = 1").fetchone())
    state = _format_state(row, urgent_alerts=0 if biz_only else situation["urgent_count"])

    is_first_today = not prev_seen.startswith(tctx["day"])
    ceremony = is_first_today or away_sec >= 5400  # 当天首次或离开 >= 90 分钟主动交接班打招呼

    if biz_only:
        situation = dict(situation)
        situation["urgent_count"] = 0
        situation["today_runs"] = 0
        situation["alert_tension"] = "calm"
        situation["top_incident"] = None
        welcome_anim = "sleep-loop" if state["sleeping"] else random.choice(["wave", "bubbles", "spin", "cute-dance"])
        welcome_kind = "thought" if state["sleeping"] else "speech"
        welcome_text = (
            "（趴着眯一会，有小程序问题直接发我就会醒。）"
            if state["sleeping"]
            else "在工作室待命，老板电器小程序或食神有啥问题直接发我查就行。"
        )
    elif state["sleeping"]:
        welcome_anim = "sleep-loop"
        welcome_kind = "thought"
        welcome_text = "（你回来看了一眼…线上高危 %d 条，我先趴着免打扰中。）" % situation["urgent_count"]
    elif ceremony:
        welcome_anim = random.choice(["wave", "spin", "cute-dance", "bloom"])
        welcome_kind = "speech"
        greet = (
            "早，老朋友。"
            if tctx["hour"] < 12
            else ("下午好，来交个班。" if tctx["hour"] < 18 else "晚上好，还在忙呢？")
        )
        if away_sec >= 1800:
            span = _human_away_span(away_sec)
            if situation["urgent_count"] > 0 and situation["top_incident"]:
                welcome_text = "%s你不在的 %s里我巡检了 %d 轮，抓到 %d 条高优告警（%s），想看详情直接跟我说。" % (
                    greet,
                    span,
                    runs_while_away,
                    situation["urgent_count"],
                    situation["top_incident"]["service"],
                )
            else:
                welcome_text = "%s你不在的 %s里我盯了 %d 轮巡检，0 条高优异常，线上平平安安。" % (
                    greet,
                    span,
                    runs_while_away,
                )
        else:
            welcome_text = "%s今天已跑 %d 轮巡检，8 个服务我都盯着。" % (greet, situation["today_runs"])
    else:
        welcome_anim = random.choice(["wave", "bubbles", "spin", "click-joy"])
        welcome_kind = "speech"
        if situation["urgent_count"] > 0 and situation["top_incident"]:
            welcome_text = "在岗，当前有 %d 条高优告警（%s），想深查哪条直接喊我。" % (
                situation["urgent_count"],
                situation["top_incident"]["title"][:16],
            )
        else:
            welcome_text = "值守中，距下次整点巡检还有 %d 分钟，想聊两句或查线上直接说。" % situation["minutes_to_next_patrol"]

    diaries = list_diaries(limit=5)
    return {
        "ok": True,
        "state": state,
        "situation": situation,
        "welcome": {
            "ceremony": ceremony,
            "anim": welcome_anim,
            "kind": welcome_kind,
            "text": welcome_text,
            "away_seconds": int(away_sec),
            "runs_while_away": runs_while_away,
        },
        "food_menu": [
            {"key": k, "name": v["name"], "anim": v["anim"], "satiety": v["satiety"]}
            for k, v in FOOD_MENU.items()
        ],
        "voice_presets": list(VOICE_PRESETS.values()),
        "custom_sounds": _discover_custom_sounds(),
        "todos": list_todos(include_done=False)[:10],
        "notes": list_notes(limit=12),
        "diaries": diaries,
        "recent_chats": recent_chat_history(limit=12),
    }


@router.get("/overview")
async def companion_overview():
    situation = build_live_situation()
    state = _format_state(_ensure_state_row(), urgent_alerts=situation["urgent_count"])
    return {
        "ok": True,
        "state": state,
        "situation": situation,
        "todos": list_todos(include_done=True)[:20],
        "notes": list_notes(limit=20),
        "diaries": list_diaries(limit=14),
        "recent_chats": recent_chat_history(limit=20),
        "food_menu": [
            {"key": k, "name": v["name"], "anim": v["anim"], "satiety": v["satiety"]}
            for k, v in FOOD_MENU.items()
        ],
        "voice_presets": list(VOICE_PRESETS.values()),
        "custom_sounds": _discover_custom_sounds(),
    }


@router.post("/interact")
async def companion_interact(req: InteractReq):
    return perform_interaction(req.kind, req.target)


@router.get("/balance")
async def companion_balance():
    return query_deepseek_balance()


@router.post("/proactive")
async def companion_proactive(req: ProactiveReq):
    """用户空闲间隙主动触发：优先检查到期值守待办，其次按态势与作息生成主动搭话或思维链心声。"""
    global _proactive_llm_last_ts
    biz_only = str(req.role or "dev").strip().lower() == "biz"
    situation = build_live_situation()
    state = _format_state(_ensure_state_row(), urgent_alerts=0 if biz_only else situation["urgent_count"])
    now = now_dt().astimezone(BEIJING)
    now_str = now.isoformat(timespec="seconds")

    # 1. 最高优：到期或 2 分钟内即将到期且未提醒的值守待办
    due_todo = None
    conn = read_conn()
    if conn is not None:
        try:
            horizon = (now + timedelta(minutes=2)).isoformat(timespec="seconds")
            row = conn.execute(
                """
                SELECT * FROM pet_todos
                WHERE done = 0 AND due_at IS NOT NULL AND due_at != ''
                  AND (reminded_at IS NULL OR reminded_at = '')
                  AND due_at <= ?
                ORDER BY due_at ASC LIMIT 1
                """,
                (horizon,),
            ).fetchone()
            if row:
                due_todo = dict(row)
        finally:
            conn.close()

    if due_todo:
        with write_conn() as wconn:
            wconn.execute("UPDATE pet_todos SET reminded_at = ? WHERE id = ?", (now_str, due_todo["id"]))
        text = "提醒一下，你之前记的待办到点了：「%s」，记得看一眼。" % due_todo["title"]
        return {
            "ok": True,
            "emit": True,
            "kind": "todo",
            "anim": "wave",
            "text": text,
            "todo": due_todo,
            "notify_browser": True,
        }

    # 2. 睡眠免打扰：只偶尔冒安静梦话心声
    if state["sleeping"]:
        dreams = [
            "（梦里 8 个服务全是绿油油的 200 OK…）",
            "（大白饭配大闸蟹，梦里加餐真香…）",
            "（高风险告警没响，还能再眯五分钟…）",
        ]
        return {
            "ok": True,
            "emit": True,
            "kind": "thought",
            "anim": "sleep-loop",
            "text": random.choice(dreams),
            "notify_browser": False,
        }

    # 3. 安静模式不主动闲聊（除非手动点「找鱼鱼搭话」prefer_kind=="speech"）
    if state["proactive_mode"] == "quiet" and req.prefer_kind != "speech":
        return {"ok": True, "emit": False}

    tctx = situation["time"]
    kind = req.prefer_kind if req.prefer_kind in ("speech", "thought") else ("thought" if random.random() < 0.36 else "speech")

    if biz_only:
        if kind == "thought":
            biz_thoughts = [
                "（伸个懒腰，等新问题来找我。）",
                "（偷偷瞄一眼你忙完了没，顺便等块小鱼干。）",
                "（老板电器小程序和食神那边随时待命。）",
            ]
            return {
                "ok": True,
                "emit": True,
                "kind": "thought",
                "anim": random.choice(["bubbles", "spin", "cat", "sneak-snack", "bloom"]),
                "text": random.choice(biz_thoughts),
                "notify_browser": False,
            }
        biz_speeches = [
            ("bubbles", "小程序积分、订单或食神那边有疑问随时发我，不用客气。"),
            ("cute-dance", "刚活动了下筋骨，有什么业务问题直接丢过来查就行。"),
            ("spin", "你先忙手头的事，遇到客户问小程序异常喊我就行。"),
        ]
        anim, text = random.choice(biz_speeches)
        return {"ok": True, "emit": True, "kind": "speech", "anim": anim, "text": text, "notify_browser": False}

    # 4. 冷却达标时（>= 150 秒或用户手动点搭话）优先让大模型结合实时监控态势新鲜说一句
    llm = patrol_runtime.llm
    mono_now = time.monotonic()
    can_call_llm = llm is not None and (req.prefer_kind == "speech" or (mono_now - _proactive_llm_last_ts) >= 150.0)
    if can_call_llm and kind == "speech":
        _proactive_llm_last_ts = mono_now
        try:
            pro_sys = (
                "你是住在 AIO 智诊桌面上的 AI 监控助理「大肥鱼（鱼鱼）」，和用户是平等亲近的好朋友兼监控搭子。现在对方暂时停下操作，请结合【当前真实态势】主动搭一句话。\n"
                "要求：1～2 句短话（<=42字），口吻干脆自然不重复，严禁主仆词（主人/女仆）和卖萌词或波浪号（禁止～/呀/啦/哟/咯/嘛/惹/嘿嘿），但刻意选一个可爱卖萌动作来反差表现；数字必须绝对真实。\n"
                "返回 JSON：{\"text\": \"搭话内容\", \"anim\": \"从 [cute-dance, swing-dance, spin, bubbles, bloom, butterfly, cat, balloon, sneak-snack, mirror, click-joy, click-shy, hum, stretch, wave, yawn, wait-meal, pace] 选一\"}"
            )
            res = await llm.json_chat(
                pro_sys,
                _build_companion_context_block(state, situation),
                model=llm.model_fast,
                temperature=0.72,
                max_tokens=200,
            )
            txt = _sanitize_friend_tone(str(res.get("text") or ""))[:56]
            anim = str(res.get("anim") or "").strip() or random.choice(["bubbles", "spin", "cute-dance", "bloom"])
            if txt:
                return {"ok": True, "emit": True, "kind": "speech", "anim": anim, "text": txt, "notify_browser": False}
        except Exception:  # noqa: BLE001
            pass

    # 5. 零算力消耗的情景化动态台词 / 思维链心声池（绑定真实运行数字）
    if kind == "thought":
        thoughts = [
            "（思考链：距离下次整点巡检还有 %d 分钟，先活动一下小鲸鱼尾巴…）" % situation["minutes_to_next_patrol"],
            "（今天已经跑了 %d 轮巡检，才吃了 %d Token，本鱼真是勤俭持家！）"
            % (situation["today_runs"], situation["today_tokens"]["total_tokens"]),
            "（偷偷瞄一眼你在忙什么，顺便等块小鱼干。）",
        ]
        if state["satiety"] < 48:
            thoughts.append("（肚子有点空，饱食度只剩 %d%%，想念大白饭。）" % state["satiety"])
        if situation["urgent_count"] > 0 and situation["top_incident"]:
            thoughts.append("（%s 还有高优告警挂着，继续盯着点。）" % situation["top_incident"]["service"])
        if tctx["festival"]:
            thoughts.append("（快到%s了，桌面也沾点节日气氛。）" % tctx["festival"])
        return {
            "ok": True,
            "emit": True,
            "kind": "thought",
            "anim": random.choice(["bubbles", "spin", "cat", "sneak-snack", "bloom", "deep-think"]),
            "text": random.choice(thoughts),
            "notify_browser": False,
        }

    # 情景化气泡（嘴上干脆朋友风，动作刻意选可爱卖萌类）
    speeches: List[Tuple[str, str]] = []
    if situation["urgent_count"] > 0 and situation["top_incident"]:
        speeches.append((
            random.choice(["pace", "click-pout", "bubbles"]),
            "提醒一下，「%s」还在高优队列里，要我拉最新代码再深查一遍吗？" % situation["top_incident"]["title"][:18],
        ))
    if tctx["period"] in ("lunch", "dinner"):
        speeches.append(("wait-meal", "到%s了，先去按时干饭，线上这摊子我替你盯着。" % tctx["period_zh"]))
    if tctx["period"] == "night":
        speeches.append(("yawn", "都 %s 了还在忙？早点歇着，夜班巡检有我守着。" % tctx["time_hm"]))
    if state["satiety"] < 45:
        speeches.append(("sneak-snack", "盯盘盯得肚子有点空，有空右键请我吃顿大白饭。"))
    if situation["minutes_to_next_patrol"] <= 18 and settings.patrol_enabled:
        speeches.append((
            "spin",
            "还有 %d 分钟就到下一轮整点巡检，我先热个身准备翻日志。" % situation["minutes_to_next_patrol"],
        ))
    speeches.extend([
        (
            random.choice(["cute-dance", "swing-dance", "bloom", "butterfly"]),
            "刚扫了一眼大盘，近 24 小时高优未恢复 %d 条，你先忙手头的事。" % situation["urgent_count"],
        ),
        (
            random.choice(["bubbles", "cat", "spin"]),
            "今天智诊才消耗了 %d Token，算力省得挺到位。" % situation["today_tokens"]["total_tokens"],
        ),
    ])
    anim, text = random.choice(speeches)
    return {"ok": True, "emit": True, "kind": "speech", "anim": anim, "text": text, "notify_browser": False}


@router.get("/todos")
async def api_list_todos():
    return {"ok": True, "items": list_todos(include_done=True)}


@router.post("/todos")
async def api_create_todo(req: TodoCreateReq):
    raw = (req.text or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="请输入待办内容")
    if req.due_at:
        title, due_at = redact(raw)[:100], req.due_at.strip()
    else:
        title, due_at = parse_natural_todo(raw)
    item = add_todo(title, due_at)
    return {"ok": True, "item": item}


@router.patch("/todos/{todo_id}")
async def api_patch_todo(todo_id: int, req: TodoPatchReq):
    now = now_iso()
    with write_conn() as conn:
        row = conn.execute("SELECT * FROM pet_todos WHERE id = ?", (todo_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="待办不存在")
        if req.done is not None:
            conn.execute(
                "UPDATE pet_todos SET done = ?, done_at = ? WHERE id = ?",
                (1 if req.done else 0, now if req.done else None, todo_id),
            )
        if req.title is not None and req.title.strip():
            conn.execute("UPDATE pet_todos SET title = ? WHERE id = ?", (redact(req.title.strip())[:100], todo_id))
        updated = dict(conn.execute("SELECT * FROM pet_todos WHERE id = ?", (todo_id,)).fetchone())
    return {"ok": True, "item": updated}


@router.delete("/todos/{todo_id}")
async def api_delete_todo(todo_id: int):
    with write_conn() as conn:
        conn.execute("DELETE FROM pet_todos WHERE id = ?", (todo_id,))
    return {"ok": True}


@router.post("/notes")
async def api_create_note(req: NoteCreateReq):
    raw = (req.content or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="请输入叮嘱内容")
    item = add_note(raw, source="user")
    return {"ok": True, "item": item}


@router.delete("/notes/{note_id}")
async def api_delete_note(note_id: int):
    with write_conn() as conn:
        conn.execute("DELETE FROM pet_notes WHERE id = ?", (note_id,))
    return {"ok": True}


@router.get("/diaries")
async def api_list_diaries():
    return {"ok": True, "items": list_diaries(limit=20)}


@router.post("/diaries/generate")
async def api_generate_diary(req: DiaryGenReq):
    diary = await generate_daily_diary(day=req.day or None, push_dingtalk=req.push_dingtalk)
    return {"ok": True, "diary": diary}


@router.patch("/settings")
async def api_patch_pet_settings(req: PetSettingsPatchReq):
    _ensure_state_row()
    now = now_iso()
    with write_conn() as conn:
        if req.proactive_mode in ("lively", "normal", "quiet"):
            conn.execute("UPDATE pet_state SET proactive_mode = ?, updated_at = ? WHERE id = 1", (req.proactive_mode, now))
        if req.dingtalk_persona is not None:
            conn.execute(
                "UPDATE pet_state SET dingtalk_persona = ?, updated_at = ? WHERE id = 1",
                (1 if req.dingtalk_persona else 0, now),
            )
        if req.voice_preset in VOICE_PRESETS:
            conn.execute(
                "UPDATE pet_state SET voice_preset = ?, updated_at = ? WHERE id = 1",
                (req.voice_preset, now),
            )
        if req.pos_x is not None and req.pos_y is not None:
            conn.execute(
                "UPDATE pet_state SET pos_x = ?, pos_y = ?, updated_at = ? WHERE id = 1",
                (float(req.pos_x), float(req.pos_y), now),
            )
        row = dict(conn.execute("SELECT * FROM pet_state WHERE id = 1").fetchone())
    situation = build_live_situation()
    return {"ok": True, "state": _format_state(row, urgent_alerts=situation["urgent_count"])}


def _clean_tts_text(raw: str) -> str:
    text = redact(str(raw or "")).strip()
    # 去掉括号内纯标注、装饰符号与表情，保留自然口语标点
    text = re.sub(r"[「」『』【】\[\]<>《》*#@_~]+", " ", text)
    text = re.sub(r"[～]+", "，", text)
    text = re.sub(r"[…]+", "，", text)
    text = re.sub(r"[\U00010000-\U0010ffff]+", "", text)
    text = re.sub(r"\s+", " ", text).strip(" ，,。")
    return text[:100]


def _prune_tts_cache(cache_dir) -> None:
    try:
        files = sorted(cache_dir.glob("*.mp3"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return
    if len(files) <= _TTS_CACHE_MAX_FILES:
        return
    for old in files[: len(files) - _TTS_CACHE_MAX_FILES]:
        try:
            old.unlink()
        except OSError:
            pass


async def synthesize_tts_mp3(text: str, preset_key: str = "") -> Tuple[bytes, str]:
    """调用 edge-tts 合成自然小女孩声线 MP3；按 (voice, rate, pitch, text) 指纹落盘缓存。"""
    clean = _clean_tts_text(text)
    if not clean:
        raise HTTPException(status_code=400, detail="待合成文本为空")

    key = preset_key if preset_key in VOICE_PRESETS else _ensure_state_row().get("voice_preset", DEFAULT_VOICE_PRESET)
    cfg = VOICE_PRESETS.get(key) or VOICE_PRESETS[DEFAULT_VOICE_PRESET]

    fingerprint = hashlib.sha256(
        ("%s|%s|%s|%s" % (cfg["voice"], cfg["rate"], cfg["pitch"], clean)).encode("utf-8")
    ).hexdigest()[:24]
    cache_dir = settings.data_dir / "tts_cache"
    cache_file = cache_dir / ("%s.mp3" % fingerprint)

    if cache_file.is_file() and cache_file.stat().st_size > 200:
        return cache_file.read_bytes(), cfg["key"]

    try:
        import edge_tts
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="未安装 edge-tts: %s" % exc)

    async def _run_synth() -> bytes:
        comm = edge_tts.Communicate(clean, voice=cfg["voice"], rate=cfg["rate"], pitch=cfg["pitch"])
        buf = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                buf.extend(chunk["data"])
        return bytes(buf)

    try:
        audio = await asyncio.wait_for(_run_synth(), timeout=9.0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("edge-tts 合成失败 preset=%s: %s", cfg["key"], exc)
        raise HTTPException(status_code=502, detail="语音合成暂不可用")

    if len(audio) < 200:
        raise HTTPException(status_code=502, detail="语音合成返回为空")

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_bytes(audio)
        _prune_tts_cache(cache_dir)
    except OSError:
        pass
    return audio, cfg["key"]


@router.get("/tts")
async def api_pet_tts(text: str = "", preset: str = ""):
    audio, used_preset = await synthesize_tts_mp3(text, preset)
    return Response(
        content=audio,
        media_type="audio/mpeg",
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Pet-Voice-Preset": used_preset,
        },
    )


# ---------------- 后台每日 23:30 自动写值班手账守护协程 ----------------


async def _companion_daily_loop():
    await asyncio.sleep(12)
    while True:
        try:
            dt = now_dt().astimezone(BEIJING)
            day_str = dt.strftime("%Y-%m-%d")
            # 每天 23:30 之后若当日还没有值班手账，自动动笔写一篇
            if dt.hour == 23 and dt.minute >= 30:
                exists = False
                conn = read_conn()
                if conn is not None:
                    try:
                        row = conn.execute("SELECT day FROM pet_diaries WHERE day = ?", (day_str,)).fetchone()
                        exists = row is not None
                    finally:
                        conn.close()
                if not exists:
                    st = _ensure_state_row()
                    await generate_daily_diary(day=day_str, push_dingtalk=bool(st.get("dingtalk_persona")))
                    logger.info("大肥鱼已完成 %s 每日值班手账自动归档", day_str)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("大肥鱼后台手账循环异常: %s", exc)
        await asyncio.sleep(60)


async def start_companion_loop():
    global _companion_task
    _ensure_state_row()
    if settings.demo_mode:
        return
    if _companion_task is not None and not _companion_task.done():
        return
    _companion_task = asyncio.create_task(_companion_daily_loop())


async def stop_companion_loop():
    global _companion_task
    if _companion_task is None:
        return
    _companion_task.cancel()
    try:
        await _companion_task
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001
        pass
    _companion_task = None
