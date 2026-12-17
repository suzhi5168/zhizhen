"""模块 B：线上业务问答与核查（online_qa）。

职责边界：
- 专门承接老板电器小程序、ROKI 食神 H5、会员积分、订单优惠、分销、售后工单、活动页面等日常业务问题。
- 业务案卷独立标记 case.module = 'online_qa'，支持 dev（技术详细版）与 biz（运营/销售业务人话版）双口径输出。
- 知识库目录（data/knowledge）当前保持为空；后续写入业务口径文档后会自动参与只读检索。
"""

import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..config import settings
from ..patrol import runtime as patrol_runtime
from ..redact import redact
from .auto_patrol import extract_service
from .registry import MODULE_ONLINE_QA

router = APIRouter(prefix="/api/qa", tags=["online-qa"])

_BIZ_QA_PATTERN = re.compile(
    r"(?:小程序|食神|h5|积分|签到|生日积分|会员卡|合卡|改绑|手机号|验证码|短信|登录不上|"
    r"订单|待付款|已支付|支付成功|退款|优惠券|满减|分销|折扣|立减|开票|发票|"
    r"工单|评价|售后|安装|维修|抽奖|白屏|活动页|打不开|菜谱|蒸烤箱|油烟机|灶具|配网|"
    r"为什么领不到|为什么查不到|为什么不能|怎么回事|帮我查下用户|帮我查一下用户|尾号\s*\d{4})",
    re.I,
)


class QaAskReq(BaseModel):
    question: str
    audience: str = "dev"  # dev | biz


def is_online_qa_question(raw: str) -> bool:
    """判断用户输入是否属于小程序/食神等线上业务问答范畴。"""
    return bool(_BIZ_QA_PATTERN.search(raw or ""))


def infer_qa_focus_prop(raw: str) -> str:
    """根据业务问题推断工作室中应高亮联动的 ROBAM 拟物小图标 ID。"""
    text = raw or ""
    low = text.lower()
    if "食神" in text or "菜谱" in text or "cookery" in low or "h5" in low:
        return "cookery"
    if "小程序" in text or "抽奖" in text or "白屏" in text or "活动" in text or "验证码" in text:
        return "mini"
    if "积分" in text or "签到" in text or "会员" in text or "绑定" in text:
        return "user"
    if "订单" in text or "支付" in text or "分销" in text or "优惠" in text or "退款" in text or "商城" in text:
        return "goods"
    if "工单" in text or "售后" in text or "评价" in text or "维修" in text:
        return "service"
    if "油烟机" in text or "蒸烤箱" in text or "设备" in text or "配网" in text:
        return "product"
    return "mini"


def start_online_qa_case(raw: str, ctx: Dict[str, Any], audience: str = "dev") -> Dict[str, Any]:
    """创建线上业务问答核查案卷（module='online_qa'），走真实只读核验链路。"""
    store = patrol_runtime.store
    clean_audience = "biz" if str(audience or "").strip().lower() == "biz" else "dev"

    svc = extract_service(raw, fallback=str(ctx.get("service") or "")) or "user"
    focus_prop = infer_qa_focus_prop(raw)

    case = store.create(raw, module=MODULE_ONLINE_QA, audience=clean_audience)
    case.source = "manual"
    case.trigger_type = "online_qa_biz" if clean_audience == "biz" else "online_qa_chat"
    store.save(case)
    patrol_runtime.start_case(case, ctx.get("room_turn_id"))

    short_title = redact(raw)[:36]
    new_ctx = {
        "signature": "",
        "case_id": case.id,
        "title": short_title,
        "service": svc,
        "module": MODULE_ONLINE_QA,
        "audience": clean_audience,
        "source": "live",
    }
    if clean_audience == "biz":
        reply = "已受理这条业务咨询（编号 %s），我正在核查真实线上数据并整理成业务答复。" % case.id
        bubble = "收到，我坐回电脑前帮你查实这条业务情况，马上给你清楚答复。"
    else:
        reply = "已建立业务问答核查案卷 %s，正在联合线上代码、只读库与日志核实。" % case.id
        bubble = "收到，我坐回电脑前核查这条小程序业务问题，马上汇报。"

    return {
        "module": MODULE_ONLINE_QA,
        "intent": "online_qa",
        "reply": reply,
        "bubble": bubble,
        "action": {
            "type": "track_case",
            "module": MODULE_ONLINE_QA,
            "audience": clean_audience,
            "case_id": case.id,
            "title": short_title,
            "service": svc,
            "scene": "coding",
            "focus_prop": focus_prop,
        },
        "context": new_ctx,
    }


@router.post("/ask")
async def api_qa_ask(req: QaAskReq):
    if settings.demo_mode:
        raise HTTPException(status_code=503, detail="演示模式只读，无法发起业务核查")
    question = (req.question or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="问题内容不能为空")
    if patrol_runtime.store is None or patrol_runtime.orchestrator is None:
        raise HTTPException(status_code=503, detail="大模型尚未就绪，请检查 DEEPSEEK_API_KEY")
    res = start_online_qa_case(question, {}, audience=req.audience)
    return {
        "ok": True,
        "module": MODULE_ONLINE_QA,
        "case_id": res["context"]["case_id"],
        "reply": res["reply"],
        "bubble": res["bubble"],
        "action": res["action"],
    }


@router.get("/cases")
async def api_qa_cases(limit: int = 30):
    """仅返回 online_qa 模块的业务问答案卷列表，与自动巡检案卷隔离。"""
    store = patrol_runtime.store
    if store is None:
        return {"ok": True, "items": []}
    items: List[Dict[str, Any]] = []
    for case in store.cases.values():
        if getattr(case, "module", "") == MODULE_ONLINE_QA:
            items.append(case.summary())
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return {"ok": True, "module": MODULE_ONLINE_QA, "items": items[: max(1, min(limit, 100))]}
