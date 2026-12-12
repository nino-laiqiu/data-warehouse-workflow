#!/usr/bin/env python3
"""sk-sql-dml 的自检器：校验 B 线 P2 产出的 DML 是否满足"幂等分区写入"的硬规则。

    python skills/sk-sql-dml/validate.py --sql out.sql [--json]
    python skills/sk-sql-dml/validate.py --sql out.sql --ddl target.ddl [--json]
    python skills/sk-sql-dml/validate.py --sql out.sql --input contract.json [--json]

判据（对应 SKILL.md）：
  1. INSERT OVERWRITE 指定分区，不许全表覆盖 -> 必须出现 PARTITION 子句，且分区值非空
  2. 重跑同参数结果一致（幂等）          -> 只接受 INSERT OVERWRITE；INSERT INTO 追加判违规
  3. 字段数/类型与 DDL 一致              -> 有显式列清单时与 --ddl 解析的列数比对；无清单只 WARN
  4. 每条 SQL 带用途注释与口径引用       -> 注释块里须含 REQ- 编号或本体指标 id 引用

失败怎么处理：上游缺分区 -> 报依赖缺口而不是生成兜底假数据（本工具只拦截，不改写）。

局限（诚实声明）：静态、启发式——用正则解析 INSERT ... (col1,col2,...) 的显式列清单
与 SELECT 顶层列数；不接 AST。能拦住"全表覆盖、追加式写入、忘注释、列数漂移"，
拦不住"SELECT 列顺序错位但数量一致"这类需要语义的问题。

退出码：0 = 过；1 = 有违规；2 = 用法错误。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REQ_RE = re.compile(r"\bREQ-\d{8}-\d{2}\b")
METRIC_REF_RE = re.compile(r"\b[A-Z][A-Z0-9_]{2,63}\b")  # 本体 id 形态（宽松，逗号/中文行不算）


def strip_comment_blocks(sql: str) -> tuple[str, str]:
    """把 SQL 拆成 (无注释代码, 注释全文)。支持 -- 行注释与 /* */ 块注释。"""
    code: list[str] = []
    comments: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        if sql[i] == "-" and i + 1 < n and sql[i + 1] == "-":
            j = sql.find("\n", i)
            seg = sql[i:] if j == -1 else sql[i:j]
            comments.append(seg)
            code.append("\n")
            i = n if j == -1 else j + 1
            continue
        if sql[i] == "/" and i + 1 < n and sql[i + 1] == "*":
            j = sql.find("*/", i + 2)
            if j == -1:
                comments.append(sql[i:])
                i = n
            else:
                comments.append(sql[i:j + 2])
                i = j + 2
            code.append("\n")
            continue
        code.append(sql[i])
        i += 1
    return "".join(code), "".join(comments)


def find_insert_partition(body: str) -> str | None:
    """返回匹配到的 PARTITION 子句文本；没有返回 None。"""
    for m in re.finditer(r"PARTITION\s*\(([^)]*)\)", body, re.IGNORECASE):
        inner = m.group(1).strip()
        if inner and inner != "()":
            return inner
    return None


def first_column_list(body: str) -> list[str] | None:
    """解析 INSERT OVERWRITE TABLE t (col1,col2,...) 的显式列清单；无则 None。"""
    m = re.search(
        r"INSERT\s+OVERWRITE\s+TABLE\s+\S+\s*\(([^)]*)\)",
        body,
        re.IGNORECASE,
    )
    if not m:
        return None
    cols = [c.strip() for c in m.group(1).split(",") if c.strip()]
    return cols or None


def select_top_level_cols(body: str) -> int | None:
    """统计 SELECT 顶层列数（启发式：SELECT 到 FROM 之间按逗号切，忽略括号内）。"""
    m = re.search(
        r"INSERT\s+OVERWRITE\s+TABLE\s+\S+\s+(?:PARTITION\s*\([^)]*\)\s*)?SELECT\b(.*?)\bFROM\b",
        body,
        re.IGNORECASE | re.DOTALL,
    )
    if not m:
        return None
    seg = m.group(1)
    depth = 0
    parts: list[str] = []
    current = ""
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
    depth = 0
    current = ""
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


def check_dml(sql: str, rel: str, ddl_text: str | None) -> list[str]:
    errs: list[str] = []
    code, comments = strip_comment_blocks(sql)
    body = code.strip()
    if not body:
        return [f"{rel}: SQL 为空（去掉注释后没有语句）"]

    upper = body.upper()
    statements = [s for s in body.split(";") if s.strip()]
    if len(statements) > 1:
        errs.append(f"{rel}: 一次只允许一条语句，实际 {len(statements)} 条")

    # 1. 必须是 INSERT OVERWRITE（幂等）并显式指定分区（不许全表覆盖）
    #    允许 WITH ... INSERT OVERWRITE（Hive 合法结构，如画像标签 final），
    #    不允许 INSERT INTO（追加式不幂等）。
    has_overwrite = re.search(r"\bINSERT\s+OVERWRITE\b", body, re.IGNORECASE) is not None
    has_into = re.search(r"\bINSERT\s+INTO\b", body, re.IGNORECASE) is not None
    if not has_overwrite or has_into:
        errs.append(f"{rel}: 必须存在 INSERT OVERWRITE 且不得用 INSERT INTO（追加式写入不幂等；全表覆盖在 Hive 里会清空整表）")
    else:
        part = find_insert_partition(body)
        if part is None:
            errs.append(f"{rel}: INSERT OVERWRITE 必须显式指定 PARTITION（dt=…），不许全表覆盖")
        elif not re.search(r"[=<>]|BETWEEN|\bIN\s*\(", part, re.IGNORECASE):
            errs.append(f"{rel}: 分区子句 {part!r} 没有给出分区值（PARTITION(dt) 动态分区请确认目标唯一，否则重跑会覆盖多分区）")

    # 2. 禁危险语句（写入脚本里出现这些 = 越权）
    for banned in ("DROP TABLE", "DROP DATABASE", "TRUNCATE", "ALTER TABLE"):
        if re.search(rf"\b{banned}\b", upper):
            errs.append(f"{rel}: DML 脚本禁止出现 {banned}")

    # 3. 禁 SELECT * 写入（列序漂移风险）
    for m in re.finditer(r"SELECT\s+\*", upper):
        errs.append(f"{rel}: 禁止 SELECT * 写入：{sql[max(0, m.start()-20):m.end()+20]}...".replace("\n", " "))

    # 4. 括号配平
    if body.count("(") != body.count(")"):
        errs.append(f"{rel}: 括号不配平")

    # 5. 字段数与 DDL 一致（有显式列清单或 DDL 时）
    explicit = first_column_list(body)
    sel_n = select_top_level_cols(body)
    if explicit is not None and sel_n is not None and len(explicit) != sel_n:
        errs.append(f"{rel}: INSERT 列清单 {len(explicit)} 列与 SELECT {sel_n} 列不一致：{explicit}")
    if ddl_text is not None:
        ddl_cols = parse_ddl_columns(ddl_text)
        if ddl_cols:
            if explicit is not None and len(explicit) != len(ddl_cols):
                errs.append(f"{rel}: INSERT 列清单 {len(explicit)} 列与目标表 DDL {len(ddl_cols)} 列不一致: {ddl_cols}")
            elif sel_n is not None and sel_n != len(ddl_cols):
                errs.append(f"{rel}: SELECT 有 {sel_n} 列，目标表 DDL 有 {len(ddl_cols)} 列（不含分区列），疑似列数漂移")

    # 6. 用途注释与口径引用（判据 4：每条 SQL 带用途注释与口径引用）
    if not comments.strip():
        errs.append(f"{rel}: 没有注释——每条 DML 必须带用途注释（这条算数/算哪个指标）与口径引用（REQ- 编号或本体 id）")
    else:
        refs = REQ_RE.findall(comments) + [t for t in METRIC_REF_RE.findall(comments) if t.startswith("M_") or t in ("GMV", "AOV", "ORDER_CNT", "REFUND_RATE")]
        if not refs:
            errs.append(f"{rel}: 注释里没有口径引用——必须带 REQ-YYYYMMDD-NN 或本体指标 id（如 M_PAY_AMT），否则无法追溯这条算的是哪个口径")

    if not errs:
        return []
    return errs


def main(argv: list[str]) -> int:
    args = dict(zip(argv[::2], argv[1::2]))
    sql_path = args.get("--sql")
    if not sql_path:
        print("用法: validate.py --sql <out.sql> [--ddl <target.ddl>] [--input <contract.json>] [--json]", file=sys.stderr)
        return 2
    try:
        sql = Path(sql_path).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        sql = Path(sql_path).read_text(encoding="utf-8", errors="replace")

    ddl_text = None
    if "--ddl" in args:
        try:
            ddl_text = Path(args["--ddl"]).read_text(encoding="utf-8")
        except OSError:
            print(f"读不到 DDL 文件: {args['--ddl']}", file=sys.stderr)
            return 2
    if "--input" in args:
        contract = json.loads(Path(args["--input"]).read_text(encoding="utf-8"))
        if "target_ddl" in contract.get("payload", {}) and contract["payload"]["target_ddl"]:
            ddl_text = contract["payload"]["target_ddl"]

    errors = check_dml(sql, Path(sql_path).name, ddl_text)
    if "--json" in args:
        print(json.dumps({"ok": not errors, "errors": errors}, ensure_ascii=False, indent=2))
    else:
        if errors:
            print(f"违规 {len(errors)} 条：")
            for e in errors:
                print("  -", e)
        else:
            print("PASS：DML 满足幂等分区写入规则（OVERWRITE + PARTITION + 列数一致 + 注释口径引用）")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))