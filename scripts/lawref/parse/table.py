"""三种原文（Word、网页、epub）的表格都写成同一种 markdown：

    <!-- TABLE -->
    | 甲  |乙  |
    |-----|-----|
    | 1  |2  |
    <!-- TABLE END -->

- 合并单元格在占到的每个位置都写一遍内容，各行列数一样（python-docx 的 row.cells 就是这样）。
  整行合并成一格的（分类标题这类）只写一格。App 把相同的相邻格子显示成合并。
- 格子里的「|」换成全角「｜」，否则会被拆成两格。
- 全空的行不写，全空的表格整个不写。
- 嵌套的表格不并进外层的格子，写在外层表格后面。
"""
import copy
from collections.abc import Callable

import bs4

from lawref.text import clean

TABLE_START = "<!-- TABLE -->"
TABLE_END = "<!-- TABLE END -->"


def table_lines(rows: list[list[str]]) -> list[str]:
    rows = [[cell.replace("|", "｜") for cell in row] for row in rows]
    rows = [row for row in rows if any(row)]
    if not rows:
        return []
    width = max(len(row) for row in rows)
    lines = [TABLE_START]
    for i, row in enumerate(rows):
        row = row + [""] * (width - len(row))
        if width > 1 and len(set(row)) == 1:
            row = row[:1]
        lines.append("| " + "".join(f"{cell}  |" for cell in row))
        if i == 0:
            lines.append("|" + "-----|" * width)
    lines.append(TABLE_END)
    return lines


# ---------- 网页、epub ----------

def _own(table: bs4.Tag, name: str | list[str]) -> list[bs4.Tag]:
    """table 自己的行或者格子，嵌套表格里的不算。"""
    return [node for node in table.find_all(name) if node.find_parent("table") is table]


def _span(td: bs4.Tag, name: str) -> int:
    try:
        return max(1, int(td.get(name, 1)))
    except (TypeError, ValueError):
        return 1


def cell_text(td: bs4.Tag) -> str:
    """格子的文字，不含嵌套的表格。<br>、段落之间加空格，否则「1763-23-1<br>307-35-7」会连成一串。"""
    td = copy.copy(td)
    for nested in td.find_all("table"):
        nested.decompose()
    for br in td.find_all("br"):
        br.replace_with(" ")
    for block in td.find_all(["p", "div", "li"]):
        block.insert(0, " ")
        block.append(" ")
    return clean(td.get_text(""))


def html_rows(table: bs4.Tag, text: Callable[[bs4.Tag], str] = cell_text) -> list[list[str]]:
    """按 rowspan、colspan 排成各行一样长的网格，合并的格子每个位置都填上内容。"""
    trs = _own(table, "tr")
    grid: list[list[str | None]] = [[] for _ in trs]
    for r, tr in enumerate(trs):
        c = 0
        # 写得不规范的网页，格子外面还包着别的标签
        tds = tr.find_all(["td", "th"], recursive=False) or [
            td for td in tr.find_all(["td", "th"]) if td.find_parent("tr") is tr]
        for td in tds:
            row = grid[r]
            while c < len(row) and row[c] is not None:
                c += 1
            value = text(td)
            colspan = _span(td, "colspan")
            for target in grid[r:r + _span(td, "rowspan")]:
                for col in range(c, c + colspan):
                    target.extend([None] * (col + 1 - len(target)))
                    if target[col] is None:
                        target[col] = value
            c += colspan
    return [[cell or "" for cell in row] for row in grid]


def html_table_lines(table: bs4.Tag, text: Callable[[bs4.Tag], str] = cell_text) -> list[str]:
    """表格和它嵌套的表格。只是用来包住嵌套表格的单格外层，文字写成普通段落。"""
    nested = _own(table, "table")
    rows = html_rows(table, text)
    if nested and len(rows) <= 1 and all(len(row) <= 1 for row in rows):
        lines = [row[0] for row in rows if row and row[0]]
    else:
        lines = table_lines(rows)
    for inner in nested:
        lines.extend(html_table_lines(inner, text))
    return lines
