#!/usr/bin/env python3
"""xlsx_text：用纯标准库把 .xlsx 提取成可读文本。

不依赖 openpyxl（本环境装了也别用——仓库工具全部纯标准库）。
.xlsx 本质是 zip：workbook.xml 给 sheet 名，sharedStrings.xml 是字符串表，
worksheets/sheetN.xml 里每个单元格 <c> 记坐标，值在 <v>（数字）或字符串表索引。

用法:
    python tools/xlsx_text.py 需求.xlsx            # 打印全部 sheet 文本
    python tools/xlsx_text.py 需求.xlsx --max-lines 5   # 每 sheet 只取前 5 行
    python tools/xlsx_text.py 需求.xlsx --json     # 机器可读 {sheets: [{name, rows: [...]}]}

其它工具 import 它：
    from xlsx_text import xlsx_sheets, xlsx_text
    rows = xlsx_sheets(path)          # [ {name: str, rows: [[str,...],...]}, ... ]
    text = xlsx_text(path, max_lines=5)   # 拼接文本，每行用制表符连接单元格
"""

from __future__ import annotations

import json
import re
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
XML_NS = re.compile(r"\{[^}]*\}")


def strip_ns(tag: str) -> str:
    return XML_NS.sub("", tag)


def _shared_strings(zf: zipfile.ZipFile) -> list[str]:
    """sharedStrings.xml 的 <si> 列表；字符串可能跨 <r> 富文本段。"""
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    out = []
    for si in root.iter(f"{{{NS['m']}}}si"):
        parts = []
        for t in si.iter(f"{{{NS['m']}}}t"):
            parts.append(t.text or "")
        out.append("".join(parts))
    return out


def _sheet_names(zf: zipfile.ZipFile) -> list[str]:
    """workbook.xml 里按顺序的 sheet 名（r:id 只用来定位，我们直接按 sheet1..N 顺序读）。"""
    if "xl/workbook.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/workbook.xml"))
    names = []
    for s in root.iter(f"{{{NS['m']}}}sheet"):
        names.append(s.get("name") or "")
    return names


def _sheet_rows(zf: zipfile.ZipFile, ss: list[str], idx: int) -> list[list[str]]:
    """读 worksheets/sheetN.xml，按行返回单元格文本。"""
    path = f"xl/worksheets/sheet{idx}.xml"
    if path not in zf.namelist():
        return []
    root = ET.fromstring(zf.read(path))
    # 行顺序可能乱，按 r 坐标排序输出
    rows: dict[int, dict[str, str]] = {}

    def col_to_num(col: str) -> int:
        n = 0
        for ch in col:
            n = n * 26 + (ord(ch) - ord("A") + 1)
        return n

    for row_el in root.iter(f"{{{NS['m']}}}row"):
        r_attr = row_el.get("r")
        try:
            rn = int(r_attr)
        except (TypeError, ValueError):
            rn = len(rows) + 1
        cells: dict[str, str] = {}
        for c in row_el.iter(f"{{{NS['m']}}}c"):
            ref = (c.get("r") or "").replace(str(rn), "")
            typ = c.get("t") or ""
            v = c.find(f"{{{NS['m']}}}v")
            is_el = c.find(f"{{{NS['m']}}}is")
            val = ""
            if is_el is not None:
                val = "".join(t.text or "" for t in is_el.iter(f"{{{NS['m']}}}t"))
            elif v is not None:
                raw = v.text or ""
                if typ == "s":
                    try:
                        val = ss[int(raw)]
                    except (ValueError, IndexError):
                        val = raw
                elif typ in ("str", "inlineStr", "e"):
                    val = raw
                elif raw:
                    try:
                        f = float(raw)
                        val = str(int(f)) if f.is_integer() else str(f)
                    except ValueError:
                        val = raw
            col = re.sub(r"\d+$", "", ref or "")
            if col:
                cells[col_to_num(col if col else "A")] = val
        if cells:
            rows[rn] = [cells.get(i, "") for i in range(1, max(cells) + 1)]
    return [rows[k] for k in sorted(rows)]


def xlsx_sheets(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    with zipfile.ZipFile(path) as zf:
        names = _sheet_names(zf)
        ss = _shared_strings(zf)
        sheets = []
        for i in range(1, len(names) + 1):
            sheets.append({"name": names[i - 1], "rows": _sheet_rows(zf, ss, i)})
        return sheets


def xlsx_text(path: str | Path, max_lines: int | None = None) -> str:
    """拼接所有 sheet 的文本：sheet 之间空行分隔，每单元格制表符分隔。"""
    parts = []
    for sheet in xlsx_sheets(path):
        lines = ["\t".join(row) for row in sheet["rows"] if any(c.strip() for c in row)]
        if max_lines is not None:
            lines = lines[:max_lines]
        if lines:
            parts.append(f"<sheet: {sheet['name']}>\n" + "\n".join(lines))
    return "\n\n".join(parts)


def main(argv: list[str]) -> int:
    if not argv or "-h" in argv or "--help" in argv:
        print(__doc__)
        return 0
    path = Path(argv[0])
    as_json = "--json" in argv
    max_lines = None
    if "--max-lines" in argv:
        try:
            max_lines = int(argv[argv.index("--max-lines") + 1])
        except (ValueError, IndexError):
            print("--max-lines 需要数字", file=sys.stderr)
            return 2
    try:
        if as_json:
            print(json.dumps(xlsx_sheets(path), ensure_ascii=False, indent=2))
        else:
            print(xlsx_text(path, max_lines))
        return 0
    except Exception as e:  # zipfile.BadZipFile / FileNotFoundError / ET 解析错误
        print(f"解析失败: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))