"""每轮日志签名的 AI 初筛：分类、是否需要研发处理、是否与历史记录同一问题。"""

import json

CATEGORIES = ("业务提示", "参数或客户端异常", "攻击探测", "第三方故障", "系统故障")

SYSTEM_PROMPT = """你是 AIO 线上运维值守的初筛助手。输入是若干条 ERROR 日志签名，每个签名带有日志样本、堆栈前几行和最多 3 条候选历史排查记录。
对每个签名输出：
- category：只能取「业务提示」「参数或客户端异常」「攻击探测」「第三方故障」「系统故障」之一。
- actionable：布尔值，表示是否真的需要研发介入处理。
- reason：一句中文，说明判断依据，不超过 60 字。
- matched：候选历史记录中「确是同一个问题」的候选序号（整数）；不是同一个问题就填 null。不要因为异常类相同或出现通用词就确认。
分类口径：
- 业务提示：正常的业务规则拒绝或提示，例如「用户已经是分销员，无需重复添加」。
- 参数或客户端异常：客户端参数错误、请求不合法、客户端主动断开（Broken pipe / Connection reset）。
- 攻击探测：扫描不存在的路径、注入尝试、异常 UA 等。
- 第三方故障：外部接口或第三方服务返回错误、超时。
- 系统故障：服务端代码缺陷、空指针、资源耗尽、数据库异常等。
只输出 JSON，格式：{"items":[{"i":1,"category":"业务提示","actionable":false,"reason":"...","matched":null}]}
每个输入签名都要有一条输出，i 与输入一致。"""


def build_payload(entries):
    items = []
    for entry in entries:
        items.append(
            {
                "i": entry["i"],
                "service": entry.get("service") or "",
                "title": entry.get("title") or "",
                "count": entry.get("count") or 0,
                "count_estimated": bool(entry.get("count_estimated")),
                "samples": (entry.get("samples") or [])[:3],
                "stack": (entry.get("stack") or [])[:5],
                "candidates": [
                    {"c": index + 1, "title": item.get("title") or "", "line": item.get("line") or ""}
                    for index, item in enumerate((entry.get("candidates") or [])[:3])
                ],
            }
        )
    return {"signatures": items}


def _as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "是"):
            return True
        if text in ("false", "0", "no", "否"):
            return False
    return None


def _parse_items(data):
    if isinstance(data, dict):
        items = data.get("items")
    else:
        items = data
    if not isinstance(items, list):
        return {}
    result = {}
    for raw in items:
        if not isinstance(raw, dict):
            continue
        try:
            index = int(raw.get("i"))
        except Exception:  # noqa: BLE001
            continue
        category = str(raw.get("category") or "").strip()
        if category not in CATEGORIES:
            continue
        reason = str(raw.get("reason") or "").strip()[:200]
        if not reason:
            reason = "未给出原因"
        matched = raw.get("matched")
        if matched is not None:
            try:
                matched = int(matched)
            except Exception:  # noqa: BLE001
                matched = None
            if matched is not None and matched <= 0:
                matched = None
        result[index] = {
            "category": category,
            "actionable": _as_bool(raw.get("actionable")),
            "reason": reason,
            "matched": matched,
        }
    return result


async def judge(entries, llm, model):
    """一次批量调用快速模型。返回 (结果, 错误说明)，结果按输入序号索引。"""
    if not entries:
        return {}, ""
    if llm is None:
        return {}, "大模型未就绪，本轮按纯规则定级"
    payload = build_payload(entries)
    try:
        data = await llm.json_chat(
            SYSTEM_PROMPT,
            json.dumps(payload, ensure_ascii=False),
            model=model,
            temperature=0.1,
            max_tokens=4000,
        )
    except Exception as exc:  # noqa: BLE001
        return {}, "AI 研判调用失败，本轮退回纯规则：%s" % str(exc)[:300]
    parsed = _parse_items(data)
    if not parsed:
        return {}, "AI 研判返回无有效结果，本轮退回纯规则"
    return parsed, ""
