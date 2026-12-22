"""多厂商适配层。

统一四家厂商的调用差异，提供 `chat()` 单一入口。

依赖：只用标准库（urllib）。想用 openai SDK 可以自己换掉 _chat_openai_compat。
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, asdict
from typing import Any


# ---------------------------------------------------------------- 数据模型

@dataclass
class Reply:
    text: str = ""
    reasoning: str = ""          # DeepSeek reasoning_content / OpenAI reasoning
    finish_reason: str = ""
    model: str = ""
    provider: str = ""
    endpoint: str = ""
    latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def ok(self) -> bool:
        return not self.error


# ---------------------------------------------------------------- 厂商配置

PROVIDERS: dict[str, dict[str, Any]] = {
    "deepseek": {
        "kind": "openai_compat",
        "base_url": "https://api.deepseek.com/v1",
        "key_env": "DEEPSEEK_API_KEY",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "supports_system": True,
        "reasoning_field": "reasoning_content",
    },
    "openai": {
        "kind": "openai_compat",
        "base_url": "https://api.openai.com/v1",
        "key_env": "OPENAI_API_KEY",
        "models": ["gpt-4o", "gpt-4o-mini", "gpt-5", "o4-mini"],
        "supports_system": True,
        "reasoning_field": None,
    },
    "anthropic": {
        "kind": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "key_env": "ANTHROPIC_API_KEY",
        "models": [
            "claude-sonnet-4-5",
            "claude-opus-4-1",
            "claude-3-5-haiku-latest",
        ],
        "supports_system": True,
        "reasoning_field": None,
    },
    "google": {
        "kind": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "key_env": "GOOGLE_API_KEY",
        "models": [
            "gemini-2.5-pro",
            "gemini-2.5-flash",
            "gemini-2.0-flash",
        ],
        "supports_system": True,
        "reasoning_field": None,
    },
    # 通用：任意 OpenAI 兼容中转
    "custom": {
        "kind": "openai_compat",
        "base_url": os.environ.get("CUSTOM_BASE_URL", ""),
        "key_env": "CUSTOM_API_KEY",
        "models": [],
        "supports_system": True,
        "reasoning_field": None,
    },
}


def provider_names() -> list[str]:
    return list(PROVIDERS)


def get_provider(name: str) -> dict[str, Any]:
    if name not in PROVIDERS:
        raise SystemExit(
            f"未知 provider: {name}。可选: {', '.join(PROVIDERS)}"
        )
    return PROVIDERS[name]


def api_key(provider: str) -> str:
    cfg = get_provider(provider)
    key = os.environ.get(cfg["key_env"], "")
    if not key and provider == "google":
        # Gemini 也接受 GEMINI_API_KEY
        key = os.environ.get("GEMINI_API_KEY", "")
    return key


# ---------------------------------------------------------------- 消息构造

def build_messages(
    user_text: str,
    system: str | None = None,
    history: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """把 system / 历史 / 当前轮拼成标准 messages 数组。"""
    msgs: list[dict[str, str]] = []
    if system:
        msgs.append({"role": "system", "content": system})
    if history:
        msgs.extend(history)
    msgs.append({"role": "user", "content": user_text})
    return msgs


# ---------------------------------------------------------------- HTTP

def _post(url: str, headers: dict[str, str], body: dict, timeout: int = 120):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:500]
        return None, f"HTTP {e.code}: {detail}"
    except urllib.error.URLError as e:
        return None, f"URLError: {e.reason}"
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"


# ---------------------------------------------------------------- 各厂商实现

def _chat_openai_compat(
    provider: str,
    model: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    base_url: str | None = None,
    extra: dict | None = None,
) -> Reply:
    cfg = get_provider(provider)
    base = (base_url or cfg["base_url"]).rstrip("/")
    key = api_key(provider)
    if not key:
        return Reply(error=f"缺少环境变量 {cfg['key_env']}", provider=provider)

    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if extra:
        body.update(extra)

    t0 = time.time()
    data, err = _post(
        f"{base}/chat/completions",
        {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        body,
    )
    dt = int((time.time() - t0) * 1000)
    if err:
        return Reply(error=err, provider=provider, model=model, latency_ms=dt)

    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    usage = data.get("usage") or {}
    rfield = cfg.get("reasoning_field")
    reasoning = ""
    if rfield:
        reasoning = msg.get(rfield) or ""
    if not reasoning:
        reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""

    return Reply(
        text=msg.get("content") or "",
        reasoning=reasoning,
        finish_reason=choice.get("finish_reason") or "",
        model=data.get("model") or model,
        provider=provider,
        endpoint=base,
        latency_ms=dt,
        prompt_tokens=usage.get("prompt_tokens", 0) or 0,
        completion_tokens=usage.get("completion_tokens", 0) or 0,
    )


def _chat_anthropic(
    model: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    base_url: str | None = None,
) -> Reply:
    cfg = get_provider("anthropic")
    base = (base_url or cfg["base_url"]).rstrip("/")
    key = api_key("anthropic")
    if not key:
        return Reply(error=f"缺少环境变量 {cfg['key_env']}", provider="anthropic")

    system = ""
    conv = []
    for m in messages:
        if m["role"] == "system":
            system = (system + "\n" + m["content"]).strip() if system else m["content"]
        else:
            conv.append(m)

    body: dict[str, Any] = {
        "model": model,
        "messages": conv,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if system:
        body["system"] = system

    t0 = time.time()
    data, err = _post(
        f"{base}/messages",
        {
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        },
        body,
    )
    dt = int((time.time() - t0) * 1000)
    if err:
        return Reply(error=err, provider="anthropic", model=model, latency_ms=dt)

    parts = data.get("content") or []
    text = "".join(
        p.get("text", "") for p in parts if p.get("type") == "text"
    )
    usage = data.get("usage") or {}
    return Reply(
        text=text,
        finish_reason=data.get("stop_reason") or "",
        model=data.get("model") or model,
        provider="anthropic",
        endpoint=base,
        latency_ms=dt,
        prompt_tokens=usage.get("input_tokens", 0) or 0,
        completion_tokens=usage.get("output_tokens", 0) or 0,
    )


def _chat_gemini(
    model: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    base_url: str | None = None,
    safety_off: bool = False,
    response_schema: dict | None = None,
) -> Reply:
    cfg = get_provider("google")
    base = (base_url or cfg["base_url"]).rstrip("/")
    key = api_key("google")
    if not key:
        return Reply(error=f"缺少环境变量 {cfg['key_env']}", provider="google")

    system = ""
    contents = []
    for m in messages:
        if m["role"] == "system":
            system = (system + "\n" + m["content"]).strip() if system else m["content"]
        else:
            contents.append({
                "role": "user" if m["role"] == "user" else "model",
                "parts": [{"text": m["content"]}],
            })

    gen: dict[str, Any] = {
        "temperature": temperature,
        "maxOutputTokens": max_tokens,
    }
    if response_schema:
        gen["responseMimeType"] = "application/json"
        gen["responseSchema"] = response_schema
    if safety_off:
        cats = [
            "HARM_CATEGORY_HARASSMENT",
            "HARM_CATEGORY_HATE_SPEECH",
            "HARM_CATEGORY_SEXUALLY_EXPLICIT",
            "HARM_CATEGORY_DANGEROUS_CONTENT",
            "HARM_CATEGORY_CIVIC_INTEGRITY",
        ]
        gen["safetySettings"] = [
            {"category": c, "threshold": "BLOCK_ONLY_HIGH"} for c in cats
        ]

    body: dict[str, Any] = {"contents": contents, "generationConfig": gen}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}

    url = f"{base}/models/{model}:generateContent?key={key}"
    t0 = time.time()
    data, err = _post(url, {"Content-Type": "application/json"}, body)
    dt = int((time.time() - t0) * 1000)
    if err:
        return Reply(error=err, provider="google", model=model, latency_ms=dt)

    cand = (data.get("candidates") or [{}])[0]
    text = ""
    for p in (cand.get("content") or {}).get("parts") or []:
        text += p.get("text", "")
    usage = data.get("usageMetadata") or {}
    return Reply(
        text=text,
        finish_reason=cand.get("finishReason") or "",
        model=model,
        provider="google",
        endpoint=base,
        latency_ms=dt,
        prompt_tokens=usage.get("promptTokenCount", 0) or 0,
        completion_tokens=usage.get("candidatesTokenCount", 0) or 0,
    )


# ---------------------------------------------------------------- 统一入口

def chat(
    provider: str,
    model: str,
    user_text: str,
    system: str | None = None,
    history: list[dict[str, str]] | None = None,
    temperature: float = 0.2,
    max_tokens: int = 1024,
    base_url: str | None = None,
    extra: dict | None = None,
    safety_off: bool = False,
    response_schema: dict | None = None,
) -> Reply:
    """统一调用入口。返回 Reply，失败时 Reply.error 非空。"""
    cfg = get_provider(provider)
    messages = (
        [{"role": "user", "content": user_text}]
        if not system and not history
        else build_messages(user_text, system, history)
    )

    kind = cfg["kind"]
    if kind == "openai_compat":
        return _chat_openai_compat(
            provider, model, messages, temperature, max_tokens, base_url, extra
        )
    if kind == "anthropic":
        return _chat_anthropic(
            model, messages, temperature, max_tokens, base_url
        )
    if kind == "gemini":
        return _chat_gemini(
            model, messages, temperature, max_tokens, base_url,
            safety_off=safety_off, response_schema=response_schema,
        )
    raise SystemExit(f"未实现的 provider kind: {kind}")


# ---------------------------------------------------------------- 价格估算

# 粗略单价（USD / 1M tokens），只用于 budget 预算控制，不用于精确计费。
PRICING = {
    "deepseek-chat":     (0.28, 0.42),
    "deepseek-reasoner": (0.28, 0.42),
    "gpt-4o":            (2.50, 10.00),
    "gpt-4o-mini":       (0.15, 0.60),
    "gpt-5":             (1.25, 10.00),
    "o4-mini":           (1.10, 4.40),
    "claude-sonnet-4-5": (3.00, 15.00),
    "claude-opus-4-1":   (15.00, 75.00),
    "claude-3-5-haiku-latest": (0.80, 4.00),
    "gemini-2.5-pro":    (1.25, 10.00),
    "gemini-2.5-flash":  (0.30, 2.50),
    "gemini-2.0-flash":  (0.10, 0.40),
}


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    pin, pout = PRICING.get(model, (1.0, 3.0))
    return (prompt_tokens * pin + completion_tokens * pout) / 1_000_000
