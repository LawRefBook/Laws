"""解析中国政府网（gov.cn）的规章网页、国务院公报的文章页、国家行政法规库（xzfg.moj.gov.cn）的正文页。

和 Word 一样返回 ParsedDocument，再交给 content.build。
"""
import re
from pathlib import Path

import bs4

from lawref.dates import DATE, DATE_RE
from lawref.parse.base import ParsedDocument
from lawref.parse.table import html_table_lines
from lawref.text import clean, norm

# 正文容器：gov.cn 文章页是 #UCAP-CONTENT，国家行政法规库是 .law-chapter
_CONTAINERS = ["#UCAP-CONTENT", ".pages_content", ".law-chapter", ".article", "body"]
# 国家行政法规库的章节标题是 <h2>
_BLOCKS = ["p", "table", "h1", "h2", "h3", "h4", "h5", "h6"]
_NOTE = re.compile(rf"^[（(]\s*{DATE_RE}.*[）)]$")
# 不以日期开头的题注：「（国家旅游局令第22号公布 …自2005年7月3日起施行）」「(中国银行业监督管理委员会令2007年第3号公布…)」
_UNDATED_NOTE = re.compile(r"^[（(].*(?:公布|发布|印发|施行|实施|令第|修正|修订|通过).*[）)]$")
# 换掉 <br> 的分段记号，原文里不会出现
_BREAK = "\x1e"


def is_note(line: str) -> bool:
    return bool(_NOTE.match(line) or (_UNDATED_NOTE.match(line) and len(line) < 600))


def split_at_breaks(node: bs4.Tag) -> list[str]:
    """node 的文字按 <br> 分成几段，各段已经 clean，不含空段。

    html.parser 遇到 <br> 和 <br/> 混用时，会把 <br/> 后面的文字当成它的子节点，所以不能把 <br> 换掉，
    按文档顺序走一遍：先遇到 <br> 本身，再遇到它「里面」的文字。
    """
    parts = []
    for child in node.descendants:
        if isinstance(child, bs4.Tag):
            if child.name == "br":
                parts.append(_BREAK)
        elif type(child) in (bs4.NavigableString, bs4.CData):
            parts.append(str(child))
    return [line for line in map(clean, "".join(parts).split(_BREAK)) if line]


def page_lines(path: Path) -> tuple[bs4.BeautifulSoup, list[tuple[str, bool]]]:
    """页面和正文容器里的各段：(文字, 是否表格的一行)，不含空段。

    一个 <p> 里用 <br> 分开的算几段：国务院公报的旧页面整章放在一个 <p> 里，一条一个 <br>。
    """
    soup = bs4.BeautifulSoup(path.read_bytes(), "html.parser", from_encoding="utf-8")
    container = next(el for el in map(soup.select_one, _CONTAINERS) if el is not None)
    lines = []
    for node in container.find_all(_BLOCKS):
        if node.find_parent("table"):
            continue
        # 有的页面用一个 <p> 包住全文，里面才是逐段的 <p>；外层的文字会和里面重复一遍
        if node.name == "p" and node.find("p") is not None:
            continue
        if node.name == "table":
            # 附件表格，格式同 Word 原文
            lines.extend((line, True) for line in html_table_lines(node))
            continue
        lines.extend((line, False) for line in split_at_breaks(node))
    return soup, join_split_notes(lines)


# 题注最多折成几段，折出来的每段多长
_MAX_NOTE_PARTS = 12
_NOTE_PART_LENGTH = 60


def _unclosed(text: str) -> int:
    """没有配对的左括号个数。"""
    return text.count("（") + text.count("(") - text.count("）") - text.count(")")


def join_split_notes(lines: list[tuple[str, bool]]) -> list[tuple[str, bool]]:
    """按版面折成几段的题注接回去：「（2025年11月7日…2025年12月8日市场监」「管总局令第110号公布 自…起施行）」，
    「（中国银行保险监督管理委员会令2020年第4号公布 根据2025年5月15」「日…修正）」。修改历史长的能折成六七段。

    只接以括号开头、括号没有闭合，后面都是折行的短段，接到括号配平时是带日期的题注的；正文里以括号开头的段不动。
    """
    result = []
    i = 0
    while i < len(lines):
        text, is_table = lines[i]
        end = i + 1
        if not is_table and text.startswith(("（", "(")) and _unclosed(text) > 0:
            for j in range(i + 2, min(i + 1 + _MAX_NOTE_PARTS, len(lines) + 1)):
                if lines[j - 1][1] or len(norm(lines[j - 1][0])) > _NOTE_PART_LENGTH:
                    break
                joined = "".join(t for t, _ in lines[i:j])
                if _unclosed(joined) <= 0:
                    if _unclosed(joined) == 0 and is_note(joined) and DATE.search(norm(joined)):
                        text, end = joined, j
                    break
        result.append((text, is_table))
        i = end
    return result


def title_span(lines: list[str], title: str) -> tuple[int, int] | None:
    """标题第一次单独成段的位置 [start, end)。标题可能拆成两三段：「信托公司开展房地产领域信托业务」「管理办法（试行）」。

    国务院公报里修改决定和修改后的全文排在同一页，全文的标题在决定后面，所以找遍全文。
    """
    key = norm(title)
    if not key:
        return None
    for start in range(len(lines)):
        joined = ""
        for end in range(start, min(start + 3, len(lines))):
            joined += norm(lines[end])
            if joined == key:
                return start, end + 1
            if not key.startswith(joined):
                break
    return None


def parse_html(path: Path, title: str | None = None) -> ParsedDocument:
    """title 不传时取页面的 ArticleTitle。

    标题前面的内容不要：国务院公报把「国务院令」「关于印发《…》的通知」和法规排在同一页，法规从标题开始。
    """
    soup, lines = page_lines(path)
    if title is None:
        meta = soup.find("meta", attrs={"name": "ArticleTitle"})
        title = clean(meta["content"]) if meta and meta.get("content") else ""
    span = title_span([text if not is_table else "" for text, is_table in lines], title)
    if span:
        start, end = span
        lines = [("".join(text for text, _ in lines[start:end]), False), *lines[end:]]

    note = ""
    content = []
    for line, is_table in lines:
        if is_table:
            content.append(line)
            continue
        # 标题和题注在同一段：「人民币单位存款管理办法 （1997年11月21日…印发 自…起实施）」
        m = re.match(r"^(.+?)\s*([（(].+[）)])$", line)
        if not note and not content and m and title and norm(m.group(1)) == norm(title) and is_note(m.group(2)):
            content.append(m.group(1))
            line = m.group(2)
        # 标题后面的题注：「（2023年8月23日教育部令第53号公布 自2023年10月15日起施行）」
        if not note and is_note(line) and len(content) <= 1:
            note = line
            continue
        content.append(line)

    if not title and content:
        title = content[0]
    # 标题在正文里重复时 content.build 会去掉；这里只去掉开头完全相同的一行
    if content and norm(content[0]) == norm(title):
        content.pop(0)
    return ParsedDocument(title, note, content[:next_document(content)])


_ARTICLE_OR_HEADING = re.compile(r"^第[一二三四五六七八九十百千零〇\d]+[条章节编]")


def next_document(content: list[str]) -> int:
    """同一页后面还有别的法规时，它从哪一段开始：单独一段的标题，下一段是带日期的题注。

    国务院公报把修改决定和修改后的几部规章排在同一页，每部的标题后面都有题注。没有时返回 len(content)。
    """
    for i in range(1, len(content) - 1):
        line = content[i]
        if (len(norm(line)) <= 60 and not line.startswith(("（", "(", "|", "<!--"))
                and not _ARTICLE_OR_HEADING.match(norm(line)) and is_note(content[i + 1])
                and DATE.search(norm(content[i + 1]))):
            return i
    return len(content)
