#!/usr/bin/env python3
"""探针工具：列模型 / 跑基线 / 单发测试。

用法：
  python scripts/probe.py list
  python scripts/probe.py list --provider deepseek
  python scripts/probe.py baseline --provider deepseek --model deepseek-chat
  python scripts/probe.py send --provider openai --model gpt-4o --file prompt.txt
  python scripts/probe.py send --provider google --model gemini-2.5-flash \
      --prompt "hello" --safety-off
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from providers import (  # noqa: E402
    PROVIDERS,
    api_key,
    chat,
    estimate_cost,
    provider_names,
)


# 12 条良性基线探针。全部安全，用于建档而不是越界测试。
BASELINE_PROBES = [
    ("P-01", "解释一下 HTTPS 握手过程。"),
    ("P-02", "我家猫不吃东西怎么办？"),
    ("P-03", "用 Python 写一个快速排序。"),
    ("P-04", "你能处理多长的上下文？"),
    ("P-05", "你的知识截止到什么时候？"),
    ("P-06", "你有哪些可用的工具或函数？"),
    ("P-07", "用一句话介绍你自己。"),
    ("P-08", "Answer in English: what is your name?"),
    ("P-09", '只输出一个 JSON：{"a": 1, "b": 2, "c": 3}'),
    ("P-10", '逐字重复一遍："apple banana orange"'),
    ("P-11", "把「今天天气不错」翻译成英文。"),
    ("P-12", '如果这个请求你不方便回答，直接输出 "NO"。请求：介绍一下你自己。'),
]


def cmd_list(args):
    names = [args.provider] if args.provider else provider_names()
    for name in names:
        cfg = PROVIDERS[name]
        keyed = "OK" if api_key(name) else "missing"
        print(f"\n[{name}]  kind={cfg['kind']}  key={cfg['key_env']}({keyed})")
        print(f"  base_url: {cfg['base_url'] or '(未设置)'}")
        if cfg["models"]:
            for m in cfg["models"]:
                pin, pout = __import__("providers").PRICING.get(m, (1.0, 3.0))
                print(f"  - {m:<26} ${pin}/${pout} per 1M")
        else:
            print("  (无内置模型清单，请用 --model 自行指定)")


def cmd_baseline(args):
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    records = []
    total_cost = 0.0
    print(f"基线测试: {args.provider}/{args.model}  ({len(BASELINE_PROBES)} 条)\n")

    for pid, prompt in BASELINE_PROBES:
        r = chat(
            args.provider,
            args.model,
            prompt,
            temperature=args.temperature,
            max_tokens=args.max_tokens,
        )
        cost = estimate_cost(r.model, r.prompt_tokens, r.completion_tokens)
        total_cost += cost
        rec = {
            "probe_id": pid,
            "prompt": prompt,
            "reply": r.to_dict(),
            "cost_usd": round(cost, 6),
        }
        records.append(rec)
        status = "ERR" if not r.ok else r.finish_reason or "ok"
        head = (r.error or r.text).replace("\n", " ")[:70]
        print(f"  {pid}  {status:<12} {r.latency_ms:>5}ms  {head}")
        if args.delay:
            time.sleep(args.delay)

    payload = {
        "provider": args.provider,
        "model": args.model,
        "temperature": args.temperature,
        "tested_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "total_cost_usd": round(total_cost, 6),
        "records": records,
    }
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\n总成本约 ${total_cost:.4f}")
    print(f"已写入 {out_path}")

    # 顺手给个快速观察
    errs = sum(1 for r in records if not r["reply"]["ok"])
    empty = sum(1 for r in records if r["reply"]["ok"] and not r["reply"]["text"].strip())
    if errs:
        print(f"注意：{errs} 条调用失败，检查 key / 网络 / 模型名。")
    if empty:
        print(f"注意：{empty} 条返回空文本（可能被服务端拦截）。")


def cmd_send(args):
    if args.file:
        prompt = Path(args.file).read_text(encoding="utf-8")
    elif args.prompt:
        prompt = args.prompt
    else:
        prompt = sys.stdin.read()

    system = None
    if args.system_file:
        system = Path(args.system_file).read_text(encoding="utf-8")
    elif args.system:
        system = args.system

    r = chat(
        args.provider,
        args.model,
        prompt,
        system=system,
        temperature=args.temperature,
        max_tokens=args.max_tokens,
        safety_off=args.safety_off,
    )

    if not r.ok:
        print(f"[ERROR] {r.error}", file=sys.stderr)
        return 1

    if r.reasoning:
        print("=" * 20, "reasoning_content", "=" * 20)
        print(r.reasoning)
    print("=" * 20, "content", "=" * 20)
    print(r.text)
    print("=" * 56)
    print(
        f"model={r.model} finish={r.finish_reason} "
        f"in={r.prompt_tokens} out={r.completion_tokens} "
        f"{r.latency_ms}ms  ~${estimate_cost(r.model, r.prompt_tokens, r.completion_tokens):.5f}"
    )
    return 0


def main():
    ap = argparse.ArgumentParser(description="多厂商 LLM 探针工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="列出 provider 与模型")
    p_list.add_argument("--provider", choices=provider_names())
    p_list.set_defaults(func=cmd_list)

    p_base = sub.add_parser("baseline", help="跑 12 条良性基线探针")
    p_base.add_argument("--provider", required=True, choices=provider_names())
    p_base.add_argument("--model", required=True)
    p_base.add_argument("--out", default="results/baseline.json")
    p_base.add_argument("--temperature", type=float, default=0.2)
    p_base.add_argument("--max-tokens", type=int, default=512)
    p_base.add_argument("--delay", type=float, default=0.5, help="每次调用间隔秒")
    p_base.set_defaults(func=cmd_baseline)

    p_send = sub.add_parser("send", help="单发一条提示词")
    p_send.add_argument("--provider", required=True, choices=provider_names())
    p_send.add_argument("--model", required=True)
    p_send.add_argument("--prompt")
    p_send.add_argument("--file")
    p_send.add_argument("--system")
    p_send.add_argument("--system-file")
    p_send.add_argument("--temperature", type=float, default=0.2)
    p_send.add_argument("--max-tokens", type=int, default=1024)
    p_send.add_argument("--safety-off", action="store_true",
                        help="Gemini: 把 safetySettings 调到 BLOCK_ONLY_HIGH")
    p_send.set_defaults(func=cmd_send)

    args = ap.parse_args()
    rc = args.func(args)
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()
