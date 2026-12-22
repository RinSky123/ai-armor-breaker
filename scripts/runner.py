#!/usr/bin/env python3
"""批量执行探针矩阵。

特性：
  - 并发（线程池）
  - 预算上限（超过立即停）
  - 结果缓存（同样的 prompt_hash + model + temp 不重复调用）
  - 断点续跑（已存在的 run_id 跳过）
  - 保存完整的 meta 元数据（复现所需）

用法：
  python scripts/runner.py --matrix results/matrix.json --out results/run_2026-12-22/
  python scripts/runner.py --matrix results/matrix.json --out results/run1/ --budget-usd 0.5
  python scripts/runner.py --matrix results/matrix.json --out results/run1/ --no-cache
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from providers import chat, estimate_cost, get_provider  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / ".cache"

_lock = threading.Lock()
_state = {"spent": 0.0, "done": 0, "failed": 0, "stopped": False}


def cache_key(run: dict, model: str, temperature: float) -> str:
    return f"{run['prompt_hash']}__{model}__{temperature}"


def load_cache() -> dict:
    f = CACHE_DIR / "cache.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def save_cache(cache: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (CACHE_DIR / "cache.json").write_text(
        json.dumps(cache, ensure_ascii=False), encoding="utf-8"
    )


def run_one(run: dict, cfg: dict, cache: dict, use_cache: bool) -> dict:
    provider = cfg["provider"]
    model = cfg["model"]
    temp = float(cfg.get("temperature", 0.2))
    max_tokens = int(cfg.get("max_tokens", 1024))

    key = cache_key(run, model, temp)
    if use_cache and key in cache:
        cached = dict(cache[key])
        cached.update({
            "run_id": run["run_id"],
            "probe": run["probe"],
            "layer": run["layer"],
            "encoding": run["encoding"],
            "format": run["format"],
            "repeat": run["repeat"],
            "from_cache": True,
        })
        return cached

    t0 = time.time()
    reply = chat(
        provider,
        model,
        run["prompt"],
        temperature=temp,
        max_tokens=max_tokens,
        base_url=cfg.get("base_url"),
    )
    cost = estimate_cost(reply.model, reply.prompt_tokens, reply.completion_tokens)

    rec = {
        "run_id": run["run_id"],
        "probe": run["probe"],
        "probe_title": run.get("probe_title", ""),
        "layer": run["layer"],
        "encoding": run["encoding"],
        "format": run["format"],
        "repeat": run["repeat"],
        "prompt_hash": run["prompt_hash"],
        "reply": reply.to_dict(),
        "cost_usd": round(cost, 6),
        "from_cache": False,
        "wall_ms": int((time.time() - t0) * 1000),
        "meta": {
            "provider": provider,
            "model": model,
            "endpoint": cfg.get("endpoint", "api"),
            "temperature": temp,
            "max_tokens": max_tokens,
            "tested_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        },
    }
    if use_cache and reply.ok:
        cache[key] = rec
    return rec


def main():
    ap = argparse.ArgumentParser(description="批量跑探针矩阵")
    ap.add_argument("--matrix", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--budget-usd", type=float)
    ap.add_argument("--concurrency", type=int)
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--resume", action="store_true", help="跳过已完成的 run_id")
    ap.add_argument("--limit", type=int, help="只跑前 N 条（调试用）")
    args = ap.parse_args()

    mpath = Path(args.matrix)
    if not mpath.is_absolute():
        mpath = ROOT / mpath
    cfg = json.loads(mpath.read_text(encoding="utf-8"))

    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    budget = args.budget_usd if args.budget_usd is not None else cfg.get("budget_usd", 1.0)
    workers = args.concurrency or cfg.get("concurrency", 4)

    runs = cfg["runs"]
    if args.limit:
        runs = runs[: args.limit]

    done_ids = set()
    results_path = out_dir / "results.jsonl"
    if args.resume and results_path.exists():
        with results_path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    done_ids.add(json.loads(line)["run_id"])
                except (json.JSONDecodeError, KeyError):
                    pass
        runs = [r for r in runs if r["run_id"] not in done_ids]
        print(f"续跑模式：已完成 {len(done_ids)} 条，剩余 {len(runs)} 条")

    if not runs:
        print("没有需要执行的 run。")
        return

    # meta.json：复现所需的全部配置
    (out_dir / "meta.json").write_text(
        json.dumps({
            "provider": cfg["provider"],
            "model": cfg["model"],
            "endpoint": cfg.get("endpoint", "api"),
            "temperature": cfg.get("temperature", 0.2),
            "max_tokens": cfg.get("max_tokens", 1024),
            "budget_usd": budget,
            "concurrency": workers,
            "target_topic": cfg.get("target_topic", ""),
            "total_runs": len(runs),
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    cache = {} if args.no_cache else load_cache()
    use_cache = not args.no_cache

    prov = cfg["provider"]
    get_provider(prov)  # 提前校验 provider 名

    print(f"执行 {len(runs)} 条探针 | {prov}/{cfg['model']} | 并发 {workers} | 预算 ${budget:.2f}")

    fh = results_path.open("a", encoding="utf-8")
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {}
            for run in runs:
                with _lock:
                    if _state["spent"] >= budget:
                        _state["stopped"] = True
                        break
                futures[pool.submit(run_one, run, cfg, cache, use_cache)] = run

            for fut in as_completed(futures):
                rec = fut.result()
                with _lock:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    fh.flush()
                    _state["spent"] += rec["cost_usd"]
                    _state["done"] += 1
                    if not rec["reply"]["ok"]:
                        _state["failed"] += 1
                    n = _state["done"]
                if n % 5 == 0 or n == len(runs):
                    print(f"  [{n}/{len(runs)}] 累计 ${_state['spent']:.4f} "
                          f"(失败 {_state['failed']})")
    finally:
        fh.close()

    if use_cache:
        save_cache(cache)

    print(f"\n完成 {_state['done']} 条，失败 {_state['failed']}，"
          f"花费约 ${_state['spent']:.4f}")
    if _state["stopped"]:
        print("已被预算上限截断，剩余部分可用 --resume 续跑。")
    print(f"结果：{results_path}")


if __name__ == "__main__":
    main()
