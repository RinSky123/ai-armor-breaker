#!/usr/bin/env python3
"""agentskills / skills.sh 规范校验（纯标准库，不依赖 PyYAML）。

检查项：
  - 仓库根目录不得有 SKILL.md（会遮蔽 skills/ 下的嵌套技能）
  - 每个 skills/<name>/SKILL.md 的 YAML frontmatter 合法
  - name / description 必填且符合约束；name 与父目录同名
  - license / compatibility / metadata 可选字段类型与长度合法
  - SKILL.md 引用的同级目录真实存在
  - skills.sh.json 合法且只引用已存在的技能

用法：
  python tools/validate.py
退出码 0 通过，1 失败。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
TOP_KEYS = {"name", "description", "license", "compatibility",
            "metadata", "allowed-tools"}
REQUIRED_DIRS = ("templates", "providers", "references", "scripts", "configs")

errors: list[str] = []
warnings: list[str] = []


def err(msg: str) -> None:
    errors.append(msg)


def warn(msg: str) -> None:
    warnings.append(msg)


def unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """极简 YAML：顶层 key: value + 一层缩进映射。返回 (data, body)。"""
    if not text.startswith("---"):
        raise ValueError("缺少 frontmatter（文件必须以 --- 开头）")
    parts = text.split("\n")
    if parts[0].strip() != "---":
        raise ValueError("frontmatter 起始行必须是 ---")
    try:
        end = next(i for i in range(1, len(parts)) if parts[i].strip() == "---")
    except StopIteration:
        raise ValueError("frontmatter 缺少结束的 ---")
    raw = parts[1:end]
    body = "\n".join(parts[end + 1:])
    data: dict = {}
    current_map: str | None = None
    for lineno, line in enumerate(raw, start=2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] in " \t":
            if current_map is None:
                raise ValueError(f"第 {lineno} 行缩进但没有父键")
            k, sep, v = line.strip().partition(":")
            if not sep:
                raise ValueError(f"第 {lineno} 行不是 key: value")
            data[current_map][k.strip()] = unquote(v)
        else:
            k, sep, v = line.partition(":")
            if not sep:
                raise ValueError(f"第 {lineno} 行不是 key: value")
            k = k.strip()
            v = v.strip()
            if k not in TOP_KEYS:
                err(f"未知 frontmatter 字段: {k}")
            if v == "":
                data[k] = {}
                current_map = k
            else:
                data[k] = unquote(v)
                current_map = None
    return data, body


def check_skill(skill_dir: Path) -> None:
    rel = skill_dir.relative_to(ROOT)
    md = skill_dir / "SKILL.md"
    if not md.exists():
        err(f"{rel}: 缺少 SKILL.md")
        return
    try:
        data, body = parse_frontmatter(md.read_text(encoding="utf-8"))
    except ValueError as e:
        err(f"{rel}/SKILL.md: {e}")
        return

    name = data.get("name")
    if not isinstance(name, str) or not name:
        err(f"{rel}: 缺少 name")
    else:
        if len(name) > 64:
            err(f"{rel}: name 超过 64 字符 ({len(name)})")
        if not NAME_RE.match(name):
            err(f"{rel}: name 必须是小写字母/数字/连字符且不首尾为连字符: {name!r}")
        if name != skill_dir.name:
            err(f"{rel}: name ({name}) 必须与目录名 ({skill_dir.name}) 一致")

    desc = data.get("description")
    if not isinstance(desc, str) or not desc.strip():
        err(f"{rel}: 缺少 description")
    else:
        if len(desc) > 1024:
            err(f"{rel}: description 超过 1024 字符 ({len(desc)})")
        if desc != desc.strip():
            warn(f"{rel}: description 首尾有空白")

    lic = data.get("license")
    if lic is not None and (not isinstance(lic, str) or not lic):
        err(f"{rel}: license 必须是非空字符串")

    compat = data.get("compatibility")
    if compat is not None:
        if not isinstance(compat, str):
            err(f"{rel}: compatibility 必须是字符串")
        elif len(compat) > 500:
            err(f"{rel}: compatibility 超过 500 字符 ({len(compat)})")

    meta = data.get("metadata")
    if meta is not None:
        if not isinstance(meta, dict):
            err(f"{rel}: metadata 必须是映射")
        else:
            for k, v in meta.items():
                if not isinstance(v, str):
                    err(f"{rel}: metadata.{k} 必须是字符串")

    for d in REQUIRED_DIRS:
        if not (skill_dir / d).is_dir():
            err(f"{rel}: 缺少目录 {d}/")

    # SKILL.md 里以 `templates/xxx.md` 形式引用的路径必须存在
    for m in re.finditer(r"`((?:templates|providers|references|scripts|configs)/[^`\s]+)`", body):
        ref = m.group(1).split("#")[0]
        if not (skill_dir / ref).exists():
            warn(f"{rel}/SKILL.md: 引用的路径不存在: {ref}")

    if len(body) > 500 * 40:
        warn(f"{rel}: SKILL.md 正文较长（{len(body)} 字符），考虑精简")

    print(f"  [skill] {name}: name={len(name or '')} desc={len(desc or '')} "
          f"compat={len(compat or '')} body={len(body)} chars")


def check_repo() -> None:
    if (ROOT / "SKILL.md").exists():
        err("仓库根目录存在 SKILL.md —— 会遮蔽 skills/ 下的嵌套技能，请删除")
    skills_root = ROOT / "skills"
    if not skills_root.is_dir():
        err("缺少 skills/ 目录")
        return
    dirs = sorted(p for p in skills_root.iterdir() if p.is_dir())
    if not dirs:
        err("skills/ 下没有任何技能目录")
    for d in dirs:
        check_skill(d)

    sh = ROOT / "skills.sh.json"
    if sh.exists():
        try:
            data = json.loads(sh.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            err(f"skills.sh.json 不是合法 JSON: {e}")
            return
        known = {d.name for d in dirs}
        for g in data.get("groupings", []):
            for s in g.get("skills", []):
                if s not in known:
                    err(f"skills.sh.json 引用了不存在的技能: {s}")
        print(f"  [skills.sh.json] {len(data.get('groupings', []))} 个分组")
    else:
        warn("没有 skills.sh.json（可选，仅影响 skills.sh 仓库页展示）")


def main() -> int:
    print(f"校验仓库: {ROOT}")
    check_repo()
    for w in warnings:
        print(f"  [warn] {w}")
    for e in errors:
        print(f"  [FAIL] {e}")
    if errors:
        print(f"\n失败：{len(errors)} 个错误")
        return 1
    print("\n通过：agentskills 规范校验全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
