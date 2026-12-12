#!/usr/bin/env python3
"""词根合规检查：字段命名必须命中词根或特殊词白名单，否则计缺失。

    python tools/check_naming.py --sql out.sql [--json]
    python tools/check_naming.py --req <需求目录>          # 扫该需求下全部 .sql

词根表读取 knowledge/wiki/01-命名与词根.md；特殊词表读取 knowledge/特殊词.md。
字段段拆词规则：snake_case 按 _ 拆；纯数字段（30d、7d）允许；id 允许。
未命中 → 报"词根缺失"，提示登记到 knowledge/词根缺失.md。
退出码：0 = 无缺失；1 = 有缺失。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_roots() -> set[str]:
    """从 01-命名与词根.md 抽取词根：表格行里的反引号词根 + 显式词。"""
    roots: set[str] = set()
    path = ROOT / "knowledge" / "wiki" / "01-命名与词根.md"
    if not path.exists():
        return roots
    for line in path.read_text(encoding="utf-8").splitlines():
        # 词根总是在反引号里：`user`、`_amt`、`is_`、`cate_l1_id`
        for m in re.finditer(r"`([a-z][a-z0-9_]*?)`", line):
            w = m.group(1).strip("_")
            if w:
                roots.add(w)
                # 去掉尾部数字段：cate_l1_id → cate_l1
                roots.add(re.sub(r"\d+$", "", w))
    return roots


def load_special() -> set[str]:
    """特殊词白名单：knowledge/特殊词.md 表格里的反引号词。"""
    special: set[str] = set()
    path = ROOT / "knowledge" / "特殊词.md"
    if not path.exists():
        return special
    for line in path.read_text(encoding="utf-8").splitlines():
        for m in re.finditer(r"`([a-z][a-z0-9_]*?)`", line):
            special.add(m.group(1).strip("_"))
    return special


def split_column(name: str) -> list[str]:
    """列名 → 语义段：order_cnt_30d → [order, cnt, 30d]。"""
    parts = [p for p in name.strip("_").split("_") if p]
    out: list[str] = []
    for p in parts:
        # 数字段（30d、90、7）允许
        if re.fullmatch(r"\d+d?|[0-9]+", p):
            continue
        out.append(p)
    return out


def check_sql(sql: str, roots: set[str], special: set[str]) -> list[str]:
    errs: list[str] = []
    # 提取列名：2 空格缩进、小写开头、后跟类型（宽松）
    col_re = re.compile(r"^\s{2,}([a-z][a-z0-9_]*)\s+(?:string|bigint|int|decimal|double|float|tinyint|boolean|timestamp)\b", re.IGNORECASE)
    col_names: set[str] = set()
    for line in sql.splitlines():
        m = col_re.match(line)
        if m:
            col_names.add(m.group(1))
        # 也抓反引号列定义与 as 别名后的标识符（本工具只做初筛，诚实报可能漏）
    for cname in sorted(col_names):
        if cname in ("dt", "hh"):
            continue
        for seg in split_column(cname):
            if seg in special:
                continue
            if seg in roots:
                continue
            errs.append(f"词根缺失：列 {cname} 的段 {seg!r} 不在词根表/特殊词表（登记到 knowledge/词根缺失.md）")
            break  # 每列只报一次
    return errs


def collect_sql(req_name: str) -> list[Path]:
    base = ROOT / "requirements" / req_name / "需求开发员"
    if not base.exists():
        return []
    return sorted(base.rglob("*.sql"))


def main(argv: list[str]) -> int:
    args = dict(zip(argv[::2], argv[1::2]))
    roots = load_roots()
    special = load_special()
    errs: list[str] = []

    if "--req" in args:
        sqls = collect_sql(args["--req"])
        if not sqls:
            print(f"未找到 {args['--req']} 下的 SQL")
            return 2
        for s in sqls:
            try:
                errs += check_sql(s.read_text(encoding="utf-8"), roots, special)
            except UnicodeDecodeError:
                errs.append(f"{s}: 非 UTF-8，跳过")
    elif "--sql" in args:
        p = Path(args["--sql"])
        errs += check_sql(p.read_text(encoding="utf-8"), roots, special)
    else:
        print("用法：check_naming.py --req <需求目录> | --sql <file.sql> [--json]", file=sys.stderr)
        return 2

    if "--json" in args:
        import json
        print(json.dumps({"ok": not errs, "errors": errs}, ensure_ascii=False, indent=2))
    else:
        if errs:
            print(f"词根缺失 {len(errs)} 处：")
            for e in errs:
                print("  -", e)
            print("→ 登记到 knowledge/词根缺失.md，由用户补全或批准进特殊词表")
        else:
            print("PASS：字段命名全部命中词根或特殊词表")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))