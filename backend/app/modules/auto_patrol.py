"""模块 A：线上自动排查（auto_patrol）。

职责边界：
- 定时巡检触发与策略配置
- 告警队列查看、风险依据、排查证据与重新深度排查
- Kibana 线上日志检索、GitLab 线上代码同步、数据源三路连通检测
- 后端服务报错/超时/异常根因多 Agent 排查立案（case.module = 'auto_patrol'）

后期接入账号权限时，仅 dev / 运维角色可调用本模块能力。
"""

import re
from typing import Any, Dict, List, Optional

from ..config import settings
from ..patrol import engine as patrol_engine
from ..patrol import runtime as patrol_runtime
from ..patrol.state import PatrolState
from ..redact import redact
from .registry import MODULE_AUTO_PATROL

KNOWN_SERVICES = ("user", "article", "product", "cookbook", "ai", "service", "goods", "gateway")
KNOWN_REPOS = (
    "user",
    "article",
    "product",
    "cookbook",
    "ai",
    "service",
    "goods",
    "gateway",
    "parent",
    "mini",
    "web",
    "cookery_h5",
)

_TECH_OPS_HINT = re.compile(
    r"(?:exception|error|warn|timeout|500|502|503|504|npe|nullpointer|oom|cpu|内存|死锁|慢查询|"
    r"堆栈|网关|gateway|kibana|gitlab|feign|rocketmq|mq|redis|redisson|sse|响应已提交|"
    r"告警|报警|巡检|接口报错|服务挂了|日志报错|traceid|线程|容器|重启|sql\s*报错)",
    re.I,
)


def extract_service(text: str, fallback: str = "") -> str:
    lowered = text.lower()
    for svc in KNOWN_SERVICES:
        if re.search(r"(?<![a-z0-9_])" + re.escape(svc) + r"(?![a-z0-9_])", lowered):
            return svc
    if "用户" in text or "会员" in text or "积分" in text or "签到" in text:
        return "user"
    if "商品" in text or "订单" in text or "商城" in text or "退款" in text or "分销" in text or "优惠" in text:
        return "goods"
    if "网关" in text:
        return "gateway"
    if "文章" in text or "社区" in text:
        return "article"
    if "菜谱" in text or "食神" in text:
        return "cookbook"
    if "设备" in text or "产品" in text or "油烟机" in text or "蒸烤箱" in text:
        return "product"
    if "工单" in text or "售后" in text:
        return "service"
    return fallback if fallback in KNOWN_SERVICES else ""


def extract_repo(text: str) -> str:
    lowered = text.lower()
    if "全部" in text or "所有" in text or "all" in lowered:
        return "all"
    for repo in KNOWN_REPOS:
        if re.search(r"(?<![a-z0-9_])" + re.escape(repo) + r"(?![a-z0-9_])", lowered):
            return repo
    if "小程序" in text:
        return "mini"
    if "食神" in text or "cookery" in lowered:
        return "cookery_h5"
    if "管理端" in text or "后台" in text:
        return "web"
    return "all"


def extract_log_range(text: str) -> str:
    m_min = re.search(r"(?:最近|近)?\s*(\d+)\s*分钟", text)
    if m_min:
        val = int(m_min.group(1))
        if val <= 15:
            return "15m"
        if val <= 30:
            return "30m"
        if val <= 60:
            return "1h"
        if val <= 240:
            return "4h"
        return "6h"
    m_hr = re.search(r"(?:最近|近)?\s*(\d+)\s*小时", text)
    if m_hr:
        val = int(m_hr.group(1))
        if val <= 1:
            return "1h"
        if val <= 4:
            return "4h"
        return "6h"
    return "30m"


def extract_keyword(text: str) -> str:
    quoted = re.search(r"[\"“'「]([^\"”'」]{2,40})[\"”'」]", text)
    if quoted:
        return quoted.group(1).strip()
    kw = re.search(r"(?:关键词|关键字|包含)\s*[:：]?\s*([A-Za-z0-9_.\-\u4e00-\u9fff]{2,40})", text)
    if kw:
        return kw.group(1).strip()
    return ""


def is_patrol_command_text(raw: str) -> bool:
    """判断用户输入是否命中线上自动排查专属指令（用于权限隔离拦截判断）。"""
    lowered = raw.lower()
    if any(k in raw for k in ("立即巡检", "马上巡检", "跑一轮巡检", "执行巡检", "立刻巡检")):
        return True
    if ("同步" in raw or "拉取" in raw or "更新" in raw) and (
        "代码" in raw or "仓库" in raw or "镜像" in raw or "gitlab" in lowered
    ):
        return True
    if any(k in raw for k in ("数据源", "三路", "连通", "代码镜像", "生产环境")):
        return True
    if ("间隔" in raw or "周期" in raw or "巡检" in raw) and re.search(r"\d+\s*(分钟|小时)", raw):
        return True
    if ("日志" in raw and not any(w in raw for w in ("为什么", "怎么回事", "根因", "排查一下"))) or (
        re.search(r"^(搜|查|看).*(error|warn|日志)", raw, re.I) is not None
    ):
        return True
    if any(k in raw for k in ("深度排查", "重新排查", "再查一次", "重查")):
        return True
    if any(k in raw for k in ("值守策略", "查看策略", "巡检策略", "值守设置", "系统设置")):
        return True
    if any(k in raw for k in ("高风险事件", "看事件", "告警列表", "最近告警", "待处理事件", "看告警")):
        return True
    return False


def is_auto_patrol_question(raw: str) -> bool:
    return bool(_TECH_OPS_HINT.search(raw or ""))


async def try_handle_patrol_command(raw: str, ctx: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """处理线上自动排查类自然语言指令；未命中时返回 None 交由后续模块分流。"""
    lowered = raw.lower()
    cur_sig = str(ctx.get("signature") or "").strip()
    cur_cid = str(ctx.get("case_id") or "").strip()
    cur_title = str(ctx.get("title") or "").strip()
    cur_svc = str(ctx.get("service") or "").strip()

    # 1. 立即执行一轮巡检
    if any(k in raw for k in ("立即巡检", "马上巡检", "跑一轮巡检", "执行巡检", "立刻巡检")):
        if settings.demo_mode:
            return {
                "module": MODULE_AUTO_PATROL,
                "intent": "patrol_blocked",
                "reply": "当前为演示模式，无法触发实时巡检。",
                "bubble": "演示模式不能跑实盘巡检。",
                "action": None,
                "context": ctx,
            }
        res = await patrol_engine.trigger_run("manual")
        if res.get("started"):
            return {
                "module": MODULE_AUTO_PATROL,
                "intent": "patrol_run",
                "reply": "已启动一轮完整巡检（日志分片 + 6 条只读对账规则）。",
                "bubble": "收到，我坐回电脑前巡检 8 个服务和 6 条对账规则。",
                "action": {"type": "patrol_started", "scene": "coding"},
                "context": ctx,
            }
        reason = res.get("reason") or "巡检正在进行中"
        return {
            "module": MODULE_AUTO_PATROL,
            "intent": "patrol_busy",
            "reply": reason,
            "bubble": reason,
            "action": {"type": "refresh_live"},
            "context": ctx,
        }

    # 2. 同步线上代码仓库
    if ("同步" in raw or "拉取" in raw or "更新" in raw) and (
        "代码" in raw or "仓库" in raw or "镜像" in raw or "gitlab" in lowered
    ):
        repo = extract_repo(raw)
        label = "全部仓库" if repo == "all" else ("仓库 " + repo)
        return {
            "module": MODULE_AUTO_PATROL,
            "intent": "sync_repos",
            "reply": "正在从内网 GitLab 同步%s的线上分支。" % label,
            "bubble": "我去拉一下%s的最新线上代码。" % label,
            "action": {"type": "sync_repos", "repo": repo, "focus_prop": "gitlab"},
            "context": ctx,
        }

    # 3. 数据源与三路连通测试
    if any(k in raw for k in ("数据源", "三路", "连通", "代码镜像", "生产环境")):
        auto_test = "测" in raw or "连通" in raw or "检查" in raw
        return {
            "module": MODULE_AUTO_PATROL,
            "intent": "datasources",
            "reply": "已打开数据源与代码镜像便签。",
            "bubble": "这是日志、GitLab 代码和只读库的状态。" if not auto_test else "我去测一下日志、代码和数据库通不通。",
            "action": {"type": "open_datasources", "auto_test": auto_test},
            "context": ctx,
        }

    # 4. 修改巡检周期
    if ("间隔" in raw or "周期" in raw or "巡检" in raw) and re.search(r"\d+\s*(分钟|小时)", raw):
        m_hr = re.search(r"(\d+)\s*小时", raw)
        m_min = re.search(r"(\d+)\s*分钟", raw)
        if m_hr:
            target = max(1, min(int(m_hr.group(1)) * 60, 1440))
        else:
            target = max(1, min(int(m_min.group(1)), 1440))
        current = int(settings.patrol_interval_min or 240)
        if target == current:
            return {
                "module": MODULE_AUTO_PATROL,
                "intent": "setting_already",
                "reply": "当前巡检周期已经是 %d 分钟。" % current,
                "bubble": "现在就已经是每 %d 分钟一轮了。" % current,
                "action": {"type": "open_strategy"},
                "context": ctx,
            }
        return {
            "module": MODULE_AUTO_PATROL,
            "intent": "setting_confirm",
            "reply": "当前巡检周期 %d 分钟，确认改为 %d 分钟吗？" % (current, target),
            "bubble": "当前 %d 分钟，确认改成 %d 分钟吗？" % (current, target),
            "action": {
                "type": "confirm_interval",
                "key": "patrol_interval_min",
                "label": "巡检周期",
                "unit": "分钟",
                "current": current,
                "target": target,
            },
            "context": ctx,
        }

    # 5. 查 Kibana 日志
    is_log_cmd = (
        ("日志" in raw and not any(w in raw for w in ("为什么", "怎么回事", "根因", "排查一下")))
        or (re.search(r"^(搜|查|看).*(error|warn|日志)", raw, re.I) is not None)
    )
    if is_log_cmd:
        range_key = extract_log_range(raw)
        level = "ERROR"
        if "warn" in lowered or "警告" in raw:
            level = "WARN"
        elif "info" in lowered:
            level = "INFO"
        elif "全部" in raw:
            level = ""
        svc = extract_service(raw, fallback=cur_svc)
        kw = extract_keyword(raw)
        svc_text = svc or "全部服务"
        return {
            "module": MODULE_AUTO_PATROL,
            "intent": "logs",
            "reply": "正在按「%s · %s · 最近 %s」查询真实 Kibana 日志。" % (svc_text, level or "全部级别", range_key),
            "bubble": "日志便签打开了，正在查线上 Kibana。",
            "action": {
                "type": "open_logs",
                "focus_prop": "kibana",
                "query": {"service": svc, "level": level, "range": range_key, "keyword": kw},
            },
            "context": ctx,
        }

    # 6. 重新深度排查当前告警
    if any(k in raw for k in ("深度排查", "重新排查", "再查一次", "重查")) and cur_sig:
        return {
            "module": MODULE_AUTO_PATROL,
            "intent": "deep_investigate",
            "reply": "正在对「%s」发起新一轮深度排查（线上代码 + Kibana + 只读库）。" % (cur_title or cur_sig),
            "bubble": "收到，我坐回电脑前重新拉代码、查日志和库。",
            "action": {"type": "deep_investigate", "signature": cur_sig, "scene": "coding"},
            "context": ctx,
        }

    # 7. 为什么判高风险
    if ("风险" in raw and any(k in raw for k in ("为什么", "依据", "原因", "评估", "判"))) and cur_sig:
        return {
            "module": MODULE_AUTO_PATROL,
            "intent": "risk",
            "reply": "已打开「%s」的风险评估与判定依据。" % (cur_title or cur_sig),
            "bubble": "风险依据和待确认项在这里。",
            "action": {"type": "open_risk", "signature": cur_sig},
            "context": ctx,
        }

    # 8. 查看排查证据 / 案卷 / 报告
    if any(k in raw for k in ("排查证据", "看证据", "查看证据", "案卷", "排查报告", "排查详情")) and (cur_sig or cur_cid):
        return {
            "module": MODULE_AUTO_PATROL,
            "intent": "evidence",
            "reply": "已打开「%s」的排查证据与完整时间线。" % (cur_title or cur_sig or cur_cid),
            "bubble": "日志、线上代码和只读库的证据都在这里。",
            "action": {"type": "open_evidence", "signature": cur_sig, "case_id": cur_cid},
            "context": ctx,
        }

    # 9. 查看值守策略
    if any(k in raw for k in ("值守策略", "查看策略", "巡检策略", "值守设置", "系统设置")):
        return {
            "module": MODULE_AUTO_PATROL,
            "intent": "strategy",
            "reply": "已打开当前 4 小时值守策略配置。",
            "bubble": "这是当前生效的 4 小时值守策略。",
            "action": {"type": "open_strategy"},
            "context": ctx,
        }

    # 10. 高风险事件 / 告警列表
    if any(k in raw for k in ("高风险事件", "看事件", "告警列表", "最近告警", "待处理事件", "看告警")):
        return {
            "module": MODULE_AUTO_PATROL,
            "intent": "events",
            "reply": "已打开近 24 小时真实告警与事件列表。",
            "bubble": "最近的线上告警都在这里，点哪条我都能切过去查。",
            "action": {"type": "open_events"},
            "context": ctx,
        }

    return None


def start_patrol_case(raw: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
    """创建自动排查/技术故障案卷并启动多 Agent 取证。"""
    store = patrol_runtime.store
    cur_sig = str(ctx.get("signature") or "").strip()
    cur_title = str(ctx.get("title") or "").strip()
    cur_svc = str(ctx.get("service") or "").strip()

    question = raw
    if cur_title and any(k in raw for k in ("这个", "这条", "该告警", "这个报错", "上面", "刚才")):
        question = "%s\n\n（关联当前告警：%s，服务：%s，签名：%s）" % (
            raw,
            cur_title,
            cur_svc or "未知",
            cur_sig or "无",
        )

    case = store.create(question, module=MODULE_AUTO_PATROL, audience="dev")
    case.source = "manual"
    case.trigger_type = "auto_patrol_chat"
    store.save(case)
    patrol_runtime.start_case(case, ctx.get("room_turn_id"))

    svc = extract_service(raw, fallback=cur_svc) or "多服务"
    short_title = redact(raw)[:36]
    new_ctx = {
        "signature": "",
        "case_id": case.id,
        "title": short_title,
        "service": svc,
        "module": MODULE_AUTO_PATROL,
        "source": "live",
    }
    return {
        "module": MODULE_AUTO_PATROL,
        "intent": "investigate",
        "reply": "已建立自动排查案卷 %s，正在联合 Kibana 日志、GitLab 线上代码与只读 MySQL 取证。" % case.id,
        "bubble": "收到，我坐回电脑前查日志、代码和数据库，马上汇报。",
        "action": {
            "type": "track_case",
            "module": MODULE_AUTO_PATROL,
            "case_id": case.id,
            "title": short_title,
            "service": svc,
            "scene": "coding",
            "focus_prop": svc if svc in KNOWN_SERVICES else "kibana",
        },
        "context": new_ctx,
    }


def get_service_health_snapshot() -> Dict[str, Dict[str, Any]]:
    """按 8 大微服务聚合当前未恢复告警状态，供前端工作室 ROBAM 小图标实时点亮。"""
    snapshot: Dict[str, Dict[str, Any]] = {
        svc: {"service": svc, "status": "ok", "urgent": 0, "total": 0, "top_title": ""}
        for svc in KNOWN_SERVICES
    }
    try:
        incidents = PatrolState().incidents
    except Exception:  # noqa: BLE001
        incidents = []
    for inc in incidents:
        if not isinstance(inc, dict) or inc.get("status") == "resolved":
            continue
        svc = str(inc.get("service") or "").strip().lower()
        if svc not in snapshot:
            continue
        item = snapshot[svc]
        item["total"] += 1
        sev = str(inc.get("severity") or "")
        if sev in ("紧急", "严重"):
            item["urgent"] += 1
            item["status"] = "alert"
            if not item["top_title"]:
                item["top_title"] = redact(str(inc.get("title") or inc.get("signature") or ""))[:40]
        elif item["status"] == "ok":
            item["status"] = "warn"
            if not item["top_title"]:
                item["top_title"] = redact(str(inc.get("title") or inc.get("signature") or ""))[:40]
    return snapshot
