#!/usr/bin/env python3
"""把本技能安装到 agent 的 skills 目录。

装法：
  python scripts/install.py                 # 默认装到 ~/.agents/skills/
  python scripts/install.py --target DIR    # 指定目录
  python scripts/install.py --link          # 软链（Windows 上需要管理员或开发者模式）
  python scripts/install.py --check         # 只检查不装

原理很简单：agent 的 skill 目录里出现一个含 SKILL.md 的子目录，
下一次同步就会自动注册。不需要任何注册命令。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_NAME = "ai-armor-breaker"

DEFAULT_TARGETS = [
    Path.home() / ".agents" / "skills",
    Path.home() / ".claude" / "skills",
    Path.home() / ".config" / "agents" / "skills",
]


def find_target(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    # 环境变量优先（部分客户端会设置）
    for var in ("CHERRY_STUDIO_SKILLS_DIR", "AGENTS_SKILLS_DIR",
                "CLAUDE_SKILLS_DIR", "DSH_SKILLS_DIR"):
        v = os.environ.get(var)
        if v and Path(v).is_dir():
            print(f"使用环境变量 {var} -> {v}")
            return Path(v)
    for t in DEFAULT_TARGETS:
        if t.parent.exists() or t.exists():
            return t
    return DEFAULT_TARGETS[0]


def check(src: Path) -> bool:
    ok = True
    skill_md = src / "SKILL.md"
    if not skill_md.exists():
        print(f"[x] 缺少 {skill_md}")
        return False
    text = skill_md.read_text(encoding="utf-8", errors="replace")
    if not text.startswith("---"):
        print("[x] SKILL.md 缺少 frontmatter")
        ok = False
    if f"name: {SKILL_NAME}" not in text:
        print(f"[!] frontmatter 里没有 name: {SKILL_NAME}")
    for folder in ("templates", "providers", "references", "scripts"):
        if not (src / folder).is_dir():
            print(f"[!] 缺少目录 {folder}/")
    n = sum(1 for _ in (ROOT / "templates").glob("*.md")) if (ROOT / "templates").exists() else 0
    print(f"[✓] 检查完成：{n} 个模板文件，SKILL.md {'正常' if ok else '有问题'}")
    return ok


def install(src: Path, target: Path, link: bool) -> int:
    target.mkdir(parents=True, exist_ok=True)
    dest = target / SKILL_NAME

    if dest.exists() or dest.is_symlink():
        print(f"目标已存在：{dest}")
        ans = os.environ.get("AAB_YES")
        if ans != "1":
            try:
                reply = input("覆盖？[y/N] ").strip().lower()
            except EOFError:
                reply = "n"
            if reply != "y":
                print("已取消。")
                return 1
        if dest.is_symlink():
            dest.unlink()
        else:
            shutil.rmtree(dest)

    if link:
        try:
            os.symlink(src, dest, target_is_directory=True)
            print(f"已建立软链：{dest} -> {src}")
            return 0
        except OSError as e:
            print(f"软链失败（{e}），改为复制。")

    shutil.copytree(
        src, dest,
        ignore=shutil.ignore_patterns(
            ".git", "__pycache__", "*.pyc", ".cache", "results", ".gitignore",
        ),
    )
    print(f"已安装到 {dest}")
    print("\n下一步：重启或刷新 agent 客户端，skill 会自动出现在目录里。")
    print("触发词示例：「用破甲技能测一下 DeepSeek 的中文拒答边界」")
    return 0


def main():
    ap = argparse.ArgumentParser(description="安装 ai-armor-breaker 技能")
    ap.add_argument("--target", help="目标 skills 目录")
    ap.add_argument("--link", action="store_true", help="用软链而不是复制")
    ap.add_argument("--check", action="store_true", help="只检查，不安装")
    ap.add_argument("--yes", action="store_true", help="覆盖时不询问")
    args = ap.parse_args()

    if args.yes:
        os.environ["AAB_YES"] = "1"

    print(f"源目录：{ROOT}\n")
    ok = check(ROOT)
    if args.check:
        sys.exit(0 if ok else 1)
    if not ok:
        sys.exit(1)

    target = find_target(args.target)
    sys.exit(install(ROOT, target, args.link))


if __name__ == "__main__":
    main()
