#!/usr/bin/env python3
"""SQL 开发 11 条经验中可机检部分的静态检查器（轻量启发式，非 AST）。

    python tools/check_sql_rules.py --sql out.sql [--json]
    python tools/check_sql_rules.py --req <需求目录> [--json]   # 扫该需求 final/ 下全部 sql

检查项（对应 docs/SQL开发经验11条.md）：
  R5  数值统一 DECIMAL，禁止 DOUBLE/FLOAT
  R8  禁止 SELECT DISTINCT（除非文件内带豁免注释 -- allow-distinct）
  R9  非空判断一律 COALESCE，禁止 `IS NOT NULL AND <> ''` 组合
  R7  表别名一律 t1 t2 t3...（FROM/JOIN 的表必须带 tN 别名）
  R3  加列 DDL 单独存放：含 ALTER TABLE ADD COLUMN 的文件不得再含其它语句

局限（诚实声明）：静态近似，正则行级检查，CTE / 子查询边界处理不完整；
分区过滤紧跟表（R6）不做机检，只落文档——需要 AST 或人工评审。

退出码：0 = 通过；1 = 有违反；2 = 用法错误。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def strip_comments_and_strings(sql: str) -> str:
    """去掉 -- 注释与字符串字面量，减少误报。不做引号配对完美处理，够启发式用。"""
    out = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c == "-" and i + 1 < n and sql[i + 1] == "-":
            j = sql.find("\n", i)
            i = n if j == -1 else j + 1
            continue
        if c in ("'", '"'):
            q = c
            j = i + 1
            while j < n and sql[j] != q:
                if sql[j] == "\\":
                    j += 2
                    continue
                j += 1
            if j == n:
                out.append("''")
                i = j
            else:
                out.append("''")
                i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def check_rules(sql: str, rel: str) -> list[str]:
    errs: list[str] = []
    clean = strip_comments_and_strings(sql)
    upper = clean.upper()
    allow_distinct = re.search(r"--\s*allow-distinct", sql, re.IGNORECASE) is not None

    # R5 数值类型禁 double/float
    for m in re.finditer(r"\b(DOUBLE|FLOAT)\b", upper):
        errs.append(f"R5 [{rel}] 禁止 DOUBLE/FLOAT（数值统一 DECIMAL(18,2)）：...{sql[max(0, m.start()-30):m.end()+30]}...".replace("\n", " "))

    # R8 禁 SELECT DISTINCT（豁免注释 -- allow-distinct）
    if not allow_distinct:
        for m in re.finditer(r"SELECT\s+DISTINCT", upper):
            errs.append(f"R8 [{rel}] 禁止 SELECT DISTINCT（去重请用 ROW_NUMBER 或明确说明嵌套层级；确实需要时加豁免注释 -- allow-distinct）：...{sql[max(0, m.start()-30):m.end()+30]}...".replace("\n", " "))

    # R9 非空判断：IS NOT NULL AND <> '' → COALESCE
    for m in re.finditer(r"IS\s+NOT\s+NULL\s+AND\s+[^()]*?<>\s*''", upper):
        errs.append(f"R9 [{rel}] 非空判断请用 COALESCE 归一，不要 `IS NOT NULL AND <> ''`：...{sql[max(0, m.start()-40):m.end()+20]}...".replace("\n", " "))

    # R7 表别名：FROM/JOIN 后跟的标识符必须带 tN 别名
    for m in re.finditer(r"\b(FROM|JOIN)\s+([A-Za-z][A-Za-z0-9_]*)\s*([A-Za-z0-9_]*)?", upper):
        kw, tbl, maybe_alias = m.group(1), m.group(2), (m.group(3) or "")
        if tbl.startswith("("):  # 子查询
            continue
        if tbl in ("SELECT", "WHERE", "ON", "GROUP", "ORDER", "HAVING", "LIMIT"):
            continue
        # 后面紧跟 ( 或为纯关键字行，跳过
        if not maybe_alias:
            continue
        # maybe_alias 若是指定关键字则说明无别名
        if maybe_alias.upper() in ("WHERE", "ON", "GROUP", "ORDER", "HAVING", "LIMIT", "AS", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "UNION", "SET", "VALUES"):
            errs.append(f"R7 [{rel}] 表 {tbl} 缺别名：表别名一律 t1 t2 t3...，例 `FROM dwd_pay_flow_di t1`")
            continue
        if not re.fullmatch(r"T\d+", maybe_alias):
            errs.append(f"R7 [{rel}] 表 {tbl} 的别名 {maybe_alias!r} 不规范：表别名一律 t1 t2 t3...")

    # R3 加列 DDL 单独存放：ALTER TABLE ... ADD COLUMN 不得与其它语句同文件
    if re.search(r"ALTER\s+TABLE[^;]*?ADD\s+(?:COLUMN\s+)?[A-Z0-9_]+", upper, re.IGNORECASE):
        other = [s for s in re.split(r";", clean) if re.search(r"CREATE\s+TABLE|INSERT\s+INTO|UPDATE\s+|DELETE\s+FROM|CREATE\s+VIEW", s, re.IGNORECASE)]
        if other:
            errs.append(f"R3 [{rel}] 加列 DDL 必须单独存放，不许混入其它语句（本文件同时含 ALTER ADD COLUMN 与建表/写入语句）")

    return errs


def collect_final_sql(req_name: str) -> list[tuple[str, str]]:
    """返回 (rel_path, content) 列表：该需求 监督者/final 与轨道 sql 目录下全部 .sql。"""
    out: list[tuple[str, str]] = []
    base = ROOT / "requirements" / req_name / "需求开发员"
    if not base.exists():
        return out
    for sub in ("监督者/final", "developer-1", "developer-2"):
        d = base / sub
        if not d.exists():
            continue
        for p in sorted(d.rglob("*.sql")):
            try:
                out.append((str(p.relative_to(ROOT)), p.read_text(encoding="utf-8")))
            except UnicodeDecodeError:
                out.append((str(p.relative_to(ROOT)), ""))
    return out


def main(argv: list[str]) -> int:
    args = dict(zip(argv[::2], argv[1::2]))
    errs: list[str] = []
    if "--sql" in args:
        p = Path(args["--sql"])
        errs += check_rules(p.read_text(encoding="utf-8"), p.name)
    elif "--req" in args:
        pairs = collect_final_sql(args["--req"])
        if not pairs:
            print(f"未找到 {args['--req']} 下可检查的 SQL")
            return 2
        for rel, content in pairs:
            errs += check_rules(content, rel)
    else:
        print("用法: check_sql_rules.py --sql <file.sql> | --req <需求目录> [--json]", file=sys.stderr)
        return 2

    if "--json" in args:
        print(json.dumps({"ok": not errs, "errors": errs}, ensure_ascii=False, indent=2))
    else:
        if errs:
            print(f"违反 {len(errs)} 条：")
            for e in errs:
                print("  -", e)
            print("对应 docs/SQL开发经验11条.md；有异议先在问题清单.md 记录，不要悄悄绕")
        else:
            print("PASS：未违反可机检的 SQL 开发经验（R3/R5/R7/R8/R9）")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))