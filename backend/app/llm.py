import asyncio
import json
import logging
import re
import time

from openai import AsyncOpenAI

from .runtime_log import record_metric

logger = logging.getLogger(__name__)
_STREAM_REPLY = re.compile(
    r'^\s*\{\s*"intent"\s*:\s*"chat"\s*,\s*"reply"\s*:\s*"'
    r'((?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*)'
)


class LLMError(Exception):
    pass


def parse_json(content):
    if not content:
        raise LLMError("大模型返回为空")
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
        text = text.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        return json.loads(text)
    except Exception:
        raise LLMError("大模型返回不是合法 JSON: %s" % content[:300])


class LLM:
    def __init__(
        self,
        api_key,
        base_url,
        model_smart,
        model_fast,
        request_timeout_sec=180,
        max_retries=1,
    ):
        if not api_key:
            raise LLMError("未配置 DEEPSEEK_API_KEY，请在 backend/.env 中填写")
        self.request_timeout_sec = max(15, int(request_timeout_sec or 180))
        self.max_retries = max(0, int(max_retries or 0))
        self.client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=self.request_timeout_sec,
            max_retries=0,
        )
        self.model_smart = model_smart
        self.model_fast = model_fast

    async def _create(self, _mode="chat", **kwargs):
        started = time.monotonic()
        model_name = kwargs.get("model") or self.model_smart
        last_error = None
        max_attempts = self.max_retries + 1
        for attempt in range(max_attempts):
            try:
                resp = await self.client.chat.completions.create(**kwargs)
                duration_ms = round((time.monotonic() - started) * 1000.0, 1)
                usage = getattr(resp, "usage", None)
                record_metric(
                    "llm_call",
                    mode=_mode,
                    model=model_name,
                    ok=True,
                    attempts=attempt + 1,
                    duration_ms=duration_ms,
                    prompt_tokens=getattr(usage, "prompt_tokens", None) if usage else None,
                    completion_tokens=getattr(usage, "completion_tokens", None) if usage else None,
                    total_tokens=getattr(usage, "total_tokens", None) if usage else None,
                )
                return resp
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt + 1 < max_attempts:
                    await asyncio.sleep(2 + attempt * 3)
        duration_ms = round((time.monotonic() - started) * 1000.0, 1)
        record_metric(
            "llm_call",
            mode=_mode,
            model=model_name,
            ok=False,
            attempts=max_attempts,
            duration_ms=duration_ms,
            error=str(last_error),
        )
        logger.warning("大模型调用失败 model=%s mode=%s duration_ms=%.1f: %s", model_name, _mode, duration_ms, last_error)
        raise LLMError("大模型调用失败: %s" % last_error)

    async def json_chat(self, system, user, model=None, temperature=0.2, max_tokens=3000):
        resp = await self._create(
            _mode="json",
            model=model or self.model_smart,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
        return parse_json(resp.choices[0].message.content)

    async def tool_chat(self, messages, tools, model=None, tool_choice="auto", temperature=0.15, max_tokens=2500):
        return await self._create(
            _mode="tool",
            model=model or self.model_smart,
            messages=messages,
            tools=tools,
            tool_choice=tool_choice,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    async def stream_chat_reply(self, system, user, emit):
        stream = await self._create(
            _mode="chat_stream", model=self.model_fast,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.62, max_tokens=1200, stream=True,
            response_format={"type": "json_object"},
        )
        raw = previous = ""
        async with stream:
            async for chunk in stream:
                if not chunk.choices:
                    continue
                raw += chunk.choices[0].delta.content or ""
                match = _STREAM_REPLY.match(raw)
                if not match:
                    continue
                reply = json.loads('"' + match.group(1) + '"')
                if reply and 0xD800 <= ord(reply[-1]) <= 0xDBFF:
                    reply = reply[:-1]
                if reply != previous:
                    await emit(reply)
                    previous = reply
        return parse_json(raw)
