#!/usr/bin/env python3
"""sk-sql-guard 的自检器：B 线写 SQL 的红线审核（比 A 线多三条）。

    python skills/sk-sql-guard/validate.py --sql out.sql [--json]
    python skills/sk-sql-guard/validate.py --sql out.sql --ddl target.ddl [--json]

用途（对应 SKILL.md）：
  - P2 产出后、G2 之前：两轨各自的 SQL 都要过
  - P3 裁决后的 final/ 全部脚本要过（G3 的 checks 之一）

A 线六条（查询/写入通用护栏，继承自 chat.py 的 guard_sql）：
  A1 只读或限定写开头：SELECT/WITH 开头（查询），或出现 INSERT OVERWRITE（可带 WITH 前缀的写入）；拒绝其他
  A2 必须带 dt 分区过滤（WHERE 里出现 dt 引用），不许扫全表
  A3 禁 SELECT *
  A4 JOIN 数：查询类 <= 3，写入类 <= 8（宽表 ETL 多表关联是常态）
  A5 必须有 LIMIT（查询类；写入类不要求）
  A6 禁危险关键字（DROP/TRUNCATE/ALTER/DELETE/UPDATE 等）

B 线三条（仅写入类额外适用）：
  B1 写入必须带分区且分区列在列定义之后（PARTITION 子句显式出现）
  B2 目标表列与 SELECT 列数、顺序一致（有 --ddl 时校验列数）
  B3 禁用 SELECT * 写入（列序漂移风险——与 A3 在写入场景下是同一件事，单独列出强调）

失败怎么处理：任一不过 → 打回同一轨重写，不许跨轨借代码（本工具只拦截，不改写）。

局限（诚实声明）：静态正则启发式，不接 AST；能拦住结构级问题，
拦不住"列顺序错位但数量一致""JOIN 条件方向写反"这类语义问题——那些靠监督者比对。

退出码：0 = 过；1 = 有违规；2 = 用法错误。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

FORBIDDEN = re.compile(
    r"\b(DROP\s+(TABLE|DATABASE)|TRUNCATE|ALTER\s+TABLE|DELETE\s+FROM|UPDATE\s+\w+\s+SET|MERGE\s+INTO)\b",
    re.IGNORECASE,
)


def strip_comment_blocks(sql: str) -> str:
    """去掉 -- 与 /* */ 注释，返回纯代码（把注释替换成空白，保留换行）。"""
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        if sql[i] == "-" and i + 1 < n and sql[i + 1] == "-":
            j = sql.find("\n", i)
            out.append("\n")
            i = n if j == -1 else j + 1
            continue
        if sql[i] == "/" and i + 1 < n and sql[i + 1] == "*":
            j = sql.find("*/", i + 2)
            if j == -1:
                i = n
            else:
                i = j + 2
            out.append("\n")
            continue
        out.append(sql[i])
        i += 1
    return "".join(out)


def insert_target(body: str) -> str | None:
    """INSERT OVERWRITE/INTO 的目标表名；不是插入语句返回 None。"""
    m = re.search(r"INSERT\s+(?:OVERWRITE|INTO)\s+(?:TABLE\s+)?([A-Za-z0-9_\.]+)", body, re.IGNORECASE)
    return m.group(1) if m else None


def partition_present(body: str) -> bool:
    m = re.search(r"PARTITION\s*\(([^)]*)\)", body, re.IGNORECASE)
    return bool(m and m.group(1).strip())


def select_columns(body: str) -> int | None:
    """统计 INSERT ... SELECT 的顶层 SELECT 列数；解析失败返回 None。"""
    m = re.search(
        r"INSERT\s+(?:OVERWRITE|INTO)\s+(?:TABLE\s+)?[A-Za-z0-9_\.]+\s+(?:[^;]*?)?SELECT\b(.*?)\bFROM\b",
        body,
        re.IGNORECASE | re.DOTALL,
    )
    if not m:
        return None
    seg = m.group(1)
    depth, parts, current = 0, [], ""
    for ch in seg:
        if ch == "(":
            depth += 1
        if ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        parts.append(current)
    return len([p for p in parts if p.strip()])


def parse_ddl_columns(ddl: str) -> list[str] | None:
    """从 CREATE TABLE DDL 解析普通列名（分区列不计）。"""
    m = re.search(r"CREATE\s+(?:EXTERNAL\s+)?TABLE\s+\S+\s*\((.+?)(?:\)\s*(?:PARTITIONED|STORED|COMMENT|$))",
                  ddl, re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    cols: list[str] = []
    depth, current = 0, ""
    for ch in m.group(1):
        if ch == "(":
            depth += 1
        if ch == ")":
            depth -= 1
            continue
        if ch == "," and depth == 0:
            cols.append(current.strip())
            current = ""
        else:
            current += ch
    if current.strip():
        cols.append(current.strip())
    names = []
    for c in cols:
        hit = re.match(r"([a-z][a-z0-9_]*)", c)
        if hit:
            names.append(hit.group(1))
    return names or None


def check(sql: str, rel: str, ddl_text: str | None) -> list[str]:
    errs: list[str] = []
    body = strip_comment_blocks(sql).strip()
    if not body:
        return [f"{rel}: SQL 为空（去掉注释后没有语句）"]
    upper = body.upper()
    # 写入判定用 search 而非开头 match：Hive 允许 WITH ... INSERT OVERWRITE
    # （多个 CTE 后接一条写语句），如画像标签 final 的 03_etl_dws_user_profile_df.sql。
    is_write = re.search(r"\bINSERT\s+(?:OVERWRITE|INTO)\b", body, re.IGNORECASE) is not None
    is_read = (not is_write) and re.match(r"^\s*(SELECT|WITH)\b", body, re.IGNORECASE) is not None

    # A1 开头：查询必须 SELECT/WITH，写入必须 INSERT OVERWRITE/INTO（允许 WITH 前缀）
    if not (is_read or is_write):
        errs.append(f"{rel}: 开头非法——查询须 SELECT/WITH 开头，写入须 INSERT OVERWRITE 开头，实际是 {body[:24]!r}")

    # A6 禁危险关键字（写入类更严：DELETE/UPDATE/MERGE 一概不准）
    if FORBIDDEN.search(body):
        errs.append(f"{rel}: 含危险关键字（DROP/TRUNCATE/ALTER/DELETE/UPDATE/MERGE），B 线脚本里禁止")

    # A3 禁 SELECT *（对所有类型）
    for m in re.finditer(r"SELECT\s+\*", upper):
        errs.append(f"{rel}: 禁 SELECT *：...{sql[max(0,m.start()-15):m.end()+15]}...".replace("\n", " "))

    # A2 dt 过滤（所有类型；写入类改由 B1 的分区子句兜底，WHERE dt 仍应出现）
    if not re.search(r"\bdt\b\s*(=|BETWEEN|<|>|IN\s*\()", body, re.IGNORECASE):
        if is_read:
            errs.append(f"{rel}: 查询没有 dt 过滤（扫全表）——必须 [dt-N, dt-1] 天窗")
        else:
            errs.append(f"{rel}: 写入语句没有 dt 过滤——目标分区或 WHERE 必须带 dt")

    # A4 JOIN 数：查询类 ≤3；写入类 ≤8（宽表 ETL 多表关联是常态，如画像标签 final 5 个 JOIN）
    joins = len(re.findall(r"\bJOIN\b", upper))
    limit = 3 if is_read else 8
    if joins > limit:
        errs.append(f"{rel}: JOIN 超过 {'3 个（查询类）' if is_read else '8 个（写入类）'}（{joins}）——超宽关联是性能与正确性风险")

    # A5 查询类必须有 LIMIT
    if is_read and "LIMIT" not in upper:
        errs.append(f"{rel}: 查询没有 LIMIT")

    if is_write:
        # B1 写入必须带分区
        if not partition_present(body):
            errs.append(f"{rel}: INSERT OVERWRITE 必须显式 PARTITION(dt=…)，不许全表覆盖")
        # B2 列数一致
        sel_n = select_columns(body)
        if ddl_text is not None:
            ddl_cols = parse_ddl_columns(ddl_text)
            if ddl_cols and sel_n is not None and sel_n != len(ddl_cols):
                errs.append(f"{rel}: SELECT 列数 {sel_n} 与目标表 DDL 列数 {len(ddl_cols)} 不一致（不含分区列），列序漂移风险")
        # B3 已由 A3 覆盖（SELECT * 写入），此处仅强提醒不重复报

    if body.count("(") != body.count(")"):
        errs.append(f"{rel}: 括号不配平")

    statements = [s for s in body.split(";") if s.strip()]
    if len(statements) > 1:
        errs.append(f"{rel}: 一次只允许一条语句，实际 {len(statements)} 条")

    return errs


def main(argv: list[str]) -> int:
    args = dict(zip(argv[::2], argv[1::2]))
    sql_path = args.get("--sql")
    if not sql_path:
        print("用法: validate.py --sql <out.sql> [--ddl <target.ddl>] [--json]", file=sys.stderr)
        return 2
    try:
        sql = Path(sql_path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        print(f"读不到 SQL 文件: {sql_path}", file=sys.stderr)
        return 2

    ddl_text = None
    if "--ddl" in args:
        try:
            ddl_text = Path(args["--ddl"]).read_text(encoding="utf-8")
        except OSError:
            print(f"读不到 DDL 文件: {args['--ddl']}", file=sys.stderr)
            return 2

    errors = check(sql, Path(sql_path).name, ddl_text)
    if "--json" in args:
        print(json.dumps({"ok": not errors, "errors": errors, "violations": errors}, ensure_ascii=False, indent=2))
    else:
        if errors:
            print(f"红线违规 {len(errors)} 条：")
            for e in errors:
                print("  -", e)
        else:
            print("PASS：B 线红线全过（A 线六条 + 写入分区/列数一致）")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))