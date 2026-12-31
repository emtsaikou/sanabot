#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""极简 xlsx 读写（只用标准库）。

为什么不用 openpyxl：为了导一张表去多装一个运行时依赖不值当。xlsx 本质就是一个 zip 包里面
几个 XML，这里按 OOXML 最小结构拼出来 / 读回来。

写：
    from xlsx_export import write_table, write_book, SheetSpec
    write_table(path, ["序号", "QQ"], [[1, "123456789"]], title="群号")
    write_book(path, [SheetSpec(name="11-25 周二", headers=[...], rows=[...])])

读：
    from xlsx_export import read_book
    for name, grid in read_book(path):   # grid 是二维字符串表，空单元格为 ""
        ...
    同时兼容 Excel 重新保存后的文件（sharedStrings、富文本 run、跳号单元格）。

约定：
- int / float → 数值单元格；其它一律按文本写（``inlineStr``），
  这样 QQ 号、群号这种长数字不会被 Excel 变成科学计数法。
- 表头加粗 + 冻结 + 自动筛选；列宽可选。
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
from xml.etree import ElementTree as ET

__all__ = [
    "SheetSpec",
    "read_book",
    "write_book",
    "write_table",
    "column_letter",
    "column_index",
]

# 读取上限：表格是群友上传的，防止压缩炸弹或「第 1048576 行有格式」把内存吃光
MAX_UNZIPPED = 32 * 1024 * 1024
MAX_ROWS = 2000
MAX_COLS = 100
MAX_SHEETS = 64

# XML 1.0 不允许的控制字符（Excel 会直接报文件损坏）
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

NS_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
NS_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

_ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>\
</Relationships>"""

_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">\
<fonts count="3">\
<font><sz val="11"/><name val="Microsoft YaHei"/><family val="2"/></font>\
<font><b/><sz val="11"/><name val="Microsoft YaHei"/><family val="2"/></font>\
<font><b/><sz val="12"/><name val="Microsoft YaHei"/><family val="2"/></font>\
</fonts>\
<fills count="3">\
<fill><patternFill patternType="none"/></fill>\
<fill><patternFill patternType="gray125"/></fill>\
<fill><patternFill patternType="solid"><fgColor rgb="FFD9D9D9"/><bgColor indexed="64"/></patternFill></fill>\
</fills>\
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>\
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>\
<cellXfs count="5">\
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>\
<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>\
<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>\
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">\
<alignment horizontal="center" vertical="center" wrapText="1"/></xf>\
<xf numFmtId="0" fontId="0" fillId="2" borderId="0" xfId="0" applyFill="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center"/></xf>\
</cellXfs>\
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>\
</styleSheet>"""

STYLE_NORMAL = 0
STYLE_HEADER = 1
STYLE_TITLE = 2
STYLE_WRAP = 3
STYLE_AUTO = 4   # 灰底 + 居中（排表里的 auto 休息段）


@dataclass
class SheetSpec:
    """一张表：标题行 / 表头 / 数据 / 列宽 / 首列纵向合并。"""

    name: str
    headers: Sequence[Any] = ()
    rows: Sequence[Sequence[Any]] = ()
    widths: Optional[Sequence[float]] = None
    title: Any = None
    merge_first_col: bool = False   # 首列从第一条数据到最后一行为一个合并单元格（日期列）
    # 额外合并块：[(范围, 值)]，值写在左上角、灰底居中，例如 [("B3:G5", "auto")]
    merges: Sequence[Tuple[str, Any]] = ()
    extra: Dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def column_letter(index: int) -> str:
    """1 → A，27 → AA。"""
    if index < 1:
        raise ValueError("列号从 1 开始")
    letters = ""
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def column_index(letters: str) -> int:
    """A → 1，AA → 27。"""
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - 64)
    return idx


def _escape(value: Any) -> str:
    text = _ILLEGAL_XML.sub("", str(value))
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _cell(ref: str, value: Any, *, style: int = 0) -> str:
    s_attr = f' s="{style}"' if style else ""
    if value is None:
        return ""
    if isinstance(value, bool):
        value = "是" if value else "否"
    # bool 是 int 的子类，已经在上一步转掉了，这里只剩真数字
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"{s_attr}><v>{value}</v></c>'
    text = str(value)
    if text == "":
        return ""
    return (f'<c r="{ref}" t="inlineStr"{s_attr}><is>'
            f'<t xml:space="preserve">{_escape(text)}</t></is></c>')


def _parse_range(ref: str) -> Optional[Tuple[Tuple[int, int], Tuple[int, int]]]:
    """"B3:G5" → ((3, 2), (5, 7))，返回 (行, 列) 都从 1 开始。"""
    m = re.fullmatch(r"([A-Za-z]+)(\d+):([A-Za-z]+)(\d+)", str(ref or "").strip())
    if not m:
        return None
    c1, r1 = column_index(m.group(1)), int(m.group(2))
    c2, r2 = column_index(m.group(3)), int(m.group(4))
    return (min(r1, r2), min(c1, c2)), (max(r1, r2), max(c1, c2))


def _safe_sheet_name(name: str, used: set) -> str:
    base = re.sub(r"[\[\]\*\?/\\:]", "-", str(name or "Sheet"))[:31] or "Sheet"
    candidate, n = base, 2
    while candidate in used:
        suffix = f"({n})"
        candidate = base[:31 - len(suffix)] + suffix
        n += 1
    used.add(candidate)
    return candidate


def _sheet_xml(spec: SheetSpec) -> str:
    headers = list(spec.headers or [])
    rows = [list(r) for r in (spec.rows or [])]
    n_cols = max([len(headers)] + [len(r) for r in rows]) if (headers or rows) else 1
    n_cols = max(n_cols, 1)
    last_col = column_letter(n_cols)

    has_title = spec.title is not None and str(spec.title).strip() != ""
    header_row = 2 if has_title else 1
    first_data_row = (header_row + 1) if headers else header_row
    last_row = (first_data_row + len(rows) - 1) if rows else header_row

    lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">',
        f'<dimension ref="A1:{last_col}{last_row}"/>',
        '<sheetViews><sheetView workbookViewId="0">'
        f'<pane ySplit="{header_row}" topLeftCell="A{first_data_row}"'
        ' activePane="bottomLeft" state="frozen"/>'
        "</sheetView></sheetViews>",
        '<sheetFormatPr defaultRowHeight="16.5"/>',
    ]
    if spec.widths:
        col_defs = "".join(
            f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>'
            for i, w in enumerate(spec.widths, 1)
        )
        lines.append(f"<cols>{col_defs}</cols>")

    # 合并块：算出每个 (行, 列) 该写什么，被覆盖的其余格子留空
    anchors: Dict[Tuple[int, int], Any] = {}
    blocked: set = set()
    merge_refs: List[str] = []
    for ref, value in (spec.merges or ()):
        corners = _parse_range(ref)
        if not corners:
            continue
        (r1, c1), (r2, c2) = corners
        anchors[(r1, c1)] = value
        merge_refs.append(ref)
        for rr in range(r1, r2 + 1):
            for cc in range(c1, c2 + 1):
                if (rr, cc) != (r1, c1):
                    blocked.add((rr, cc))

    lines.append("<sheetData>")
    if has_title:
        lines.append(f'<row r="1" ht="24" customHeight="1">'
                     f'{_cell("A1", spec.title, style=STYLE_TITLE)}</row>')
    if headers:
        head = "".join(
            _cell(f"{column_letter(i)}{header_row}", h, style=STYLE_HEADER)
            for i, h in enumerate(headers, 1)
        )
        lines.append(f'<row r="{header_row}" ht="20" customHeight="1">{head}</row>')
    for offset, row in enumerate(rows):
        r_idx = first_data_row + offset
        cells = []
        for c_idx, val in enumerate(row, 1):
            if (r_idx, c_idx) in blocked:
                continue
            # 首列合并时只有第一条数据写值，其余留空（合并区域里不要有多个值）
            if spec.merge_first_col and c_idx == 1 and offset > 0:
                continue
            if (r_idx, c_idx) in anchors:
                cells.append(_cell(f"{column_letter(c_idx)}{r_idx}",
                                   anchors[(r_idx, c_idx)], style=STYLE_AUTO))
                continue
            style = STYLE_WRAP if (spec.merge_first_col and c_idx == 1) else STYLE_NORMAL
            cells.append(_cell(f"{column_letter(c_idx)}{r_idx}", val, style=style))
        lines.append(f'<row r="{r_idx}" ht="22" customHeight="1">{"".join(cells)}</row>')
    lines.append("</sheetData>")

    all_merges = list(merge_refs)
    if spec.merge_first_col and len(rows) > 1:
        all_merges.insert(0, f"A{first_data_row}:A{last_row}")
    if all_merges:
        body = "".join(f'<mergeCell ref="{r}"/>' for r in all_merges)
        lines.append(f'<mergeCells count="{len(all_merges)}">{body}</mergeCells>')
    if rows and not spec.merge_first_col:
        lines.append(f'<autoFilter ref="A{header_row}:{last_col}{last_row}"/>')
    lines.append("</worksheet>")
    return "".join(lines)


def write_book(path: Union[str, Path], sheets: Sequence[SheetSpec]) -> Path:
    """写一个多 sheet 的 xlsx。"""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not sheets:
        raise ValueError("至少要有一张表")

    used: set = set()
    names = [_safe_sheet_name(s.name, used) for s in sheets]

    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(sheets) + 1)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        f"{overrides}"
        '<Override PartName="/xl/styles.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheets>"
        + "".join(
            f'<sheet name="{_escape(n)}" sheetId="{i}" r:id="rId{i}"/>'
            for i, n in enumerate(names, 1)
        )
        + "</sheets></workbook>"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>'
            % (i, i)
            for i in range(1, len(sheets) + 1)
        )
        + f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", _ROOT_RELS)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/styles.xml", _STYLES)
        for i, spec in enumerate(sheets, 1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(spec))
    return out


def write_table(
    path: Union[str, Path],
    headers: Sequence[Any],
    rows: Sequence[Sequence[Any]],
    *,
    sheet_name: str = "Sheet1",
    widths: Optional[Sequence[float]] = None,
    title: Any = None,
) -> Path:
    """单表快捷写法。``title`` 不为空时第 1 行放它，表头顺延到第 2 行。"""
    return write_book(path, [SheetSpec(name=sheet_name, headers=headers, rows=rows,
                                       widths=widths, title=title)])


# --------------------------------------------------------------------------- #
# 读取
# --------------------------------------------------------------------------- #
def _text_of(node: ET.Element) -> str:
    """把 <si>/<is> 里的纯文本拼出来（兼容富文本 run）。"""
    return "".join(t.text or "" for t in node.iter(f"{NS_MAIN}t"))


def _read_shared_strings(zf: zipfile.ZipFile) -> List[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    return [_text_of(si) for si in root.findall(f"{NS_MAIN}si")]


def _read_sheet_grid(zf: zipfile.ZipFile, part: str, shared: List[str]) -> List[List[str]]:
    root = ET.fromstring(zf.read(part))
    data = root.find(f"{NS_MAIN}sheetData")
    if data is None:
        return []
    grid: Dict[int, Dict[int, str]] = {}
    max_row = max_col = last_row = 0
    for row in data.findall(f"{NS_MAIN}row"):
        r_attr = row.get("r")
        row_idx = int(r_attr) if r_attr and r_attr.isdigit() else last_row + 1
        last_row = row_idx
        if row_idx > MAX_ROWS:
            continue
        cells = grid.setdefault(row_idx, {})
        for cell in row.findall(f"{NS_MAIN}c"):
            ref = cell.get("r") or ""
            letters = re.sub(r"\d", "", ref)
            if not letters:
                continue
            col_idx = column_index(letters)
            if col_idx > MAX_COLS:
                continue
            ctype = cell.get("t")
            value = ""
            if ctype == "s":
                v = cell.find(f"{NS_MAIN}v")
                if v is not None and (v.text or "").strip().isdigit():
                    idx = int(v.text)
                    value = shared[idx] if 0 <= idx < len(shared) else ""
            elif ctype == "inlineStr":
                is_node = cell.find(f"{NS_MAIN}is")
                value = _text_of(is_node) if is_node is not None else ""
            elif ctype == "b":
                v = cell.find(f"{NS_MAIN}v")
                value = "TRUE" if (v is not None and (v.text or "") == "1") else "FALSE"
            else:
                v = cell.find(f"{NS_MAIN}v")
                if v is not None and v.text is not None:
                    value = v.text
                    # 整数值去掉 Excel 存成的 1.0 这种尾巴
                    if re.fullmatch(r"-?\d+\.0+", value):
                        value = value.split(".")[0]
            if value != "":
                cells[col_idx] = value
                max_col = max(max_col, col_idx)
                max_row = max(max_row, row_idx)

    out: List[List[str]] = []
    for r in range(1, max_row + 1):
        row_cells = grid.get(r, {})
        out.append([row_cells.get(c, "") for c in range(1, max_col + 1)])
    return out


def read_book(path: Union[str, Path]) -> List[Tuple[str, List[List[str]]]]:
    """读 xlsx，返回 [(sheet 名, 二维字符串表)]，顺序同工作簿。

    空单元格是 ""，行/列已补齐成矩形，调用方可以按行列下标直接取。
    解压后过大或 sheet 过多时抛 ValueError；超出 MAX_ROWS / MAX_COLS 的单元格忽略。
    """
    src = Path(path)
    with zipfile.ZipFile(src) as zf:
        if sum(i.file_size for i in zf.infolist()) > MAX_UNZIPPED:
            raise ValueError("表格太大了")
        names = set(zf.namelist())
        workbook = ET.fromstring(zf.read("xl/workbook.xml"))
        rels: Dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rel_root:
                rels[rel.get("Id", "")] = rel.get("Target", "")

        shared = _read_shared_strings(zf)
        shells = workbook.find(f"{NS_MAIN}sheets")
        if shells is None:
            return []
        if len(shells) > MAX_SHEETS:
            raise ValueError("sheet 太多了")
        result: List[Tuple[str, List[List[str]]]] = []
        for sheet in shells:
            title = sheet.get("name") or ""
            rid = sheet.get(f"{NS_REL}id") or ""
            target = rels.get(rid, "")
            part = target.lstrip("/")
            if part and not part.startswith("xl/"):
                part = "xl/" + part
            if part not in names:
                result.append((title, []))
                continue
            result.append((title, _read_sheet_grid(zf, part, shared)))
        return result


if __name__ == "__main__":  # 自检：写两张表再读回来
    demo_path = Path("xlsx_selfcheck.xlsx")
    write_book(demo_path, [
        SheetSpec(
            name="11-25 周二", title="123456789",
            headers=["日期", "时间", "主号", "推车/共跑", "推车/共跑", "推车/共跑", "返场"],
            rows=[["2026/11/25\n周二", "14:00-15:00", "sana", "", "", "", ""],
                  ["", "15:00-16:00", "", "miku", "", "", "kaito"]],
            widths=[14, 14, 12, 12, 12, 12, 12], merge_first_col=True,
            merges=[("B4:G4", "auto")],
        ),
        SheetSpec(name="11-26 周三", title="123456789", headers=["日期", "时间"],
                  rows=[["2026/11/26\n周三", "14:00-15:00"]]),
    ])
    for name, grid in read_book(demo_path):
        print(name, grid)
    demo_path.unlink()
