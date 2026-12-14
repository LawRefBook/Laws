"""国务院公报：https://www.gov.cn/gongbao/

期号索引是 /gongbao/gbgl.json，每期的目录页列出各篇文章，原文是 gov.cn 上的网页。
只取国务院令（行政法规）和部门令（部门规章）；主席令里的法律由国家法律法规数据库下载，
通知、意见、批复、任免等不是法规，不取。

文章页把「国务院令」「局长 某某 2025年12月30日」和法规排在同一页，法规本身从标题开始，
parse_html 会去掉标题前面的部分。令里写着的施行日期、签署日期由这里读出来，写进头部和文件名。
"""
import asyncio
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import bs4

from lawref.dates import DATE, iso, iso_of, to_cn
from lawref.fetch import net
from lawref.fetch.cache import CacheType
from lawref.fetch.models import LawItem
from lawref.numerals import cn_to_int
from lawref.parse.html import is_note, page_lines, split_at_breaks, title_span
from lawref.reports.duplicates import DEPARTMENT_ALIASES
from lawref.text import clean, norm, strip_prc

from .base import Provider
from .gov import DEPARTMENT_FOLDERS, dates_from_note


@dataclass(frozen=True)
class Issue:
    """一期公报。year、number 在索引里没有的期（直接给的目录页链接）为 0。"""
    year: int
    number: int
    url: str

    @property
    def label(self) -> str:
        return f"{self.year}年第{self.number}号" if self.year else self.url


def parse_issues(data: list[dict]) -> list[Issue]:
    """gbgl.json → 各期，从新到旧。格式：[{"values": {"2026年": {"第33号": {"gname": 目录页链接, …}}}}]。"""
    issues = []
    for block in data:
        for year, numbers in block.get("values", {}).items():
            for number, info in numbers.items():
                y, n = re.search(r"\d+", year), re.search(r"\d+", number)
                if y and n and info.get("gname"):
                    issues.append(Issue(int(y.group()), int(n.group()), info["gname"]))
    return sorted(issues, key=lambda i: (i.year, i.number), reverse=True)


def select_issues(issues: list[Issue], specs: tuple[str, ...]) -> list[Issue]:
    """按「2026-32」「2026/32」（某一期）、「2026」（一年的各期）或目录页链接选出要下载的期。

    不传时取最新一期。链接不在索引里时（刚出的一期，索引可能还没更新）也照样下载。
    """
    if not specs:
        return issues[:1]
    selected: list[Issue] = []
    for spec in specs:
        spec = spec.strip()
        if spec.startswith(("http://", "https://")):
            url = spec if spec.endswith("/") else spec + "/"
            selected += [i for i in issues if i.url == url] or [Issue(0, 0, url)]
        elif m := re.fullmatch(r"(\d{4})(?:[-/](\d{1,2}))?", spec):
            year, number = int(m.group(1)), m.group(2) and int(m.group(2))
            found = [i for i in issues if i.year == year and (not number or i.number == number)]
            if not found:
                raise ValueError(f"索引里没有 {spec}")
            selected += found
        else:
            raise ValueError(f"认不出 {spec}：写成 2026-32、2026 或目录页链接")
    return list(dict.fromkeys(selected))


# 目录里的文章标题按版面折行，折开的前一段不会以这些结尾
_TITLE_END = re.compile(r"(?:法|条例|规定|办法|细则|规则|决定|通知|意见|决议|章程|规程|标准|目录|清单|规划|方案|纲要|公告|批复|命令|[）)])$")
# 决定的附件「…决定废止的规章目录」，不是法规
_ATTACHMENT = re.compile(r"(?:目录|清单)$")
_ORDER = re.compile(r"^(.+?)令\s*[（(]")
# 旧机构的令，仓库里统一放在现在的部门下；DEPARTMENT_ALIASES 里没有的
FORMER_DEPARTMENTS = {
    "交通部": "交通运输部", "中国民用航空总局": "交通运输部",
    "国家食品药品监督管理总局": "市场监督管理总局", "国家食品药品监督管理局": "市场监督管理总局",
}


def order_folder(heading: str) -> tuple[str, str] | None:
    """「中华人民共和国国务院令（第848号）」→ (制定机关, out/ 下的目录)。不是国务院令、部门令的返回 None。

    联合发布的「财政部 国家税务总局令」按第一个部门；旧机构名换成现在的目录，如国家工商行政管理总局 → 市场监督管理总局。
    """
    m = _ORDER.match(clean(heading))
    if not m:
        return None
    first = strip_prc(re.split(r"[、，,\s]+", m.group(1).strip())[0])
    if not first or first.endswith("主席"):
        return None
    if first == "国务院":
        return "国务院", "行政法规"
    folder = FORMER_DEPARTMENTS.get(first) or DEPARTMENT_ALIASES.get(first) or DEPARTMENT_FOLDERS.get(first, first)
    return first, f"部门规章/{folder}"


def _titles(segments: list[str]) -> list[str]:
    """目录里令下面的标题，按版面折行的接回去。"""
    titles: list[str] = []
    for segment in segments:
        if titles and not _TITLE_END.search(titles[-1]):
            titles[-1] += segment
        else:
            titles.append(segment)
    return titles


def parse_issue(html: str, url: str) -> list[LawItem]:
    """目录页 → 国务院令、部门令里的法规，日期要从文章页读，这里先空着。"""
    soup = bs4.BeautifulSoup(html, "html.parser")
    items = []
    for link in soup.select(".box ul li a[href]"):
        segments = split_at_breaks(link)
        if len(segments) < 2 or not (found := order_folder(segments[0])):
            continue
        released_by, folder = found
        article = urllib.parse.urljoin(url, link["href"])
        items += [LawItem(id=article, title=title, released_by=released_by, folder=folder, file_link=article)
                  for title in _titles(segments[1:]) if not _ATTACHMENT.search(title)]
    return items


_CN_DATE = re.compile(r"([〇○零一二三四五六七八九]{4})年([一二三四五六七八九十]{1,3})月([一二三四五六七八九十]{1,3})日")
_CN_DIGITS = {c: str(i) for i, c in enumerate("〇一二三四五六七八九")} | {"○": "0", "零": "0"}


def _date_in(line: str) -> str | None:
    """一行里的日期：「2026年10月13日」或令末署名的「二○一一年十二月五日」。"""
    if m := DATE.search(norm(line)):
        return iso_of(m)
    if m := _CN_DATE.search(norm(line)):
        return iso("".join(_CN_DIGITS[c] for c in m.group(1)), cn_to_int(m.group(2)), cn_to_int(m.group(3)))
    return None


# 题注里有这些才写了公布日期；「（2015年6月29日国土资源部第3次部务会议通过）」只有通过日期
_PUBLISHED = re.compile(r"公布|发布|印发|修正|修订|令第")
_PUBLISHED_NOTE = re.compile(r"^[（(]\d{4}年.*(?:公布|发布|令第).*[）)]$")


@dataclass
class OrderInfo:
    """文章页里令的信息。"""
    # 标题后面的题注，没有时为空
    note: str = ""
    # 「中华人民共和国国务院令第610号」
    order: str = ""
    signed: str | None = None
    effective: str | None = None
    # 同一页前面的修改决定：(标题, 题注)。重新公布的全文没有自己的题注时，按它写「根据…修正」
    decision: tuple[str, str] | None = None


def order_info(lines: list[str], title: str) -> OrderInfo:
    """标题前面的令：「中华人民共和国国务院令」「第　848　号」「《…》已经…通过，现予公布，自2027年1月1日起施行。」
    「总　理　　李　强」「2026年10月13日」，和标题后面的题注。找不到标题时都为空。"""
    span = title_span(lines, title)
    if not span:
        return OrderInfo()
    start, end = span
    info = OrderInfo()
    if end < len(lines) and is_note(lines[end]):
        info.note = lines[end]
    preamble = lines[:start]
    for i, line in enumerate(preamble[:-1]):
        number = re.fullmatch(r"[（(]?((?:\d{4}年)?第\d+号)[）)]?", norm(preamble[i + 1]))
        if norm(line).endswith("令") and number:
            info.order = norm(line) + number.group(1)
            break
    # 署名的日期单独一行，至多带着署名。同一页前面还有别的法规或决定时，「本决定自…起施行。」那样的短句不算
    dates = [d for line in preamble
             if (d := _date_in(line)) and not re.search("施行|实施", line)
             and len(_CN_DATE.sub("", DATE.sub("", norm(line)))) <= 10]
    info.signed = dates[-1] if dates else None
    for i in range(len(preamble) - 1, 0, -1):
        if not _PUBLISHED_NOTE.match(preamble[i]):
            continue
        # 决定的标题也可能折成两段：「市场监管总局关于修改《个体工商户」「年度报告办法》等四部规章的决定」
        titles = [norm("".join(preamble[k:i])) for k in (i - 1, i - 2) if k >= 0]
        if decision := next((t for t in titles if re.match(r"^\S*关于.*修改.*决定$", t)), None):
            info.decision = (decision, preamble[i])
            break
    # 令的正文「现予公布，自2027年1月1日起施行」「现予发布，自发布之日起施行」「现予发布施行」
    text = norm("".join(preamble))
    if m := re.search(r"现予(?:公布|发布)[，,]?(?:并?自(\d{4}年\d{1,2}月\d{1,2}日)起?施行|(自(?:公布|发布)之日起?)?施行)", text):
        info.effective = iso_of(DATE.match(m.group(1))) if m.group(1) else info.signed
    return info




# 修改决定后面按附件重新公布各部规章的全文，排在同一页，没有题注，parse_html 认不出下一部从哪里开始：
# 「附件14」「国际航行船舶出入境检验检疫管理办法」「第一章　总则」（海关总署令第262号）
_ATTACHMENT_NUMBER = re.compile(r"^附件\d+$")
_LAW_TITLE = re.compile(r"(?:法|条例|规定|办法|细则|规则)(?:[（(]试行[）)])?$")
_LAW_START = re.compile(r"^第一[章条]")


def own_lines(lines: list[str]) -> list[str]:
    """正文到下一个附件里的规章为止。

    只在这一部已经有第一条或第一章、下一个附件是一部从第一章或第一条开始的规章（标题可能折成两段）时截断，
    规章自己的附件（申请书格式、示范文本）照留。
    """
    started = False
    for i, line in enumerate(lines):
        text = norm(line)
        if _LAW_START.match(text):
            started = True
            continue
        if not started or not _ATTACHMENT_NUMBER.match(text):
            continue
        for j in range(i + 2, min(i + 5, len(lines))):
            if _LAW_START.match(norm(lines[j])):
                if _LAW_TITLE.search(norm("".join(lines[i + 1:j]))):
                    return lines[:i]
                break
    return lines


def item_with_dates(item: LawItem, info: OrderInfo) -> LawItem:
    """题注里有公布、修正修订的，按题注：修订的取最后一次修订；没有题注、前面是修改决定的，按决定的题注；
    都没有时用令末署名的日期当公布日期。

    题注缺的公布、施行由令补上，写进头部：「（2015年6月29日…通过　2016年1月1日…令第63号公布　自2016年1月1日起施行）」。
    """
    note = re.sub(r"^[（(]\s*|\s*[）)]$", "", info.note)
    # 原文的笔误「2 017年9月7日」
    note = re.sub(r"(?<!\d)(\d)\s+(\d{3}年)", r"\1\2", note)
    # 末尾的「…公布的《…（2022年版）》同时废止」不是这部的日期，废止关系由正文的最后一条入库
    note = re.sub(r"[，,；;\s]*(?:\d{4}年\d{1,2}月\d{1,2}日(?!起)[^《\d]*)?《[^》]+》(?:等\S*?)?同时废止。?$", "", note)
    # 以「经…」开头的题注，日期挪到前面，头部按日期拆行时不丢「经…」：
    # 「经自然资源部2024年12月6日第4次部务会议和…审议通过」→「2024年12月6日经自然资源部第4次部务会议和…」；
    # 「经…审议通过和商务部审签并经国务院同意2025年12月15日…令第37号公布」，「经…」已经说完，补个逗号隔开
    if m := re.match(r"^(经[^\d（(\s]{1,60}?)(\d{4}年\d{1,2}月\d{1,2}日)", note):
        clause, date = m.groups()
        note = date + clause + ("，" if re.search("(?:通过|同意)$", clause) else "") + note[m.end():]
    publish, effective = dates_from_note(note) if _PUBLISHED.search(note) else (None, None)
    parts = [note] if note else []
    if not note and info.decision:
        # 「公安部关于修改《警车管理规定》的决定」后面重新公布的全文
        title, decision_note = info.decision
        publish, effective = dates_from_note(decision_note)
        if publish:
            quoted = title.replace("《", "〈").replace("》", "〉")
            parts.append(f"根据{to_cn(publish)}《{quoted}》修正")
            if effective and effective != publish:
                parts.append(f"自{to_cn(effective)}起施行")
    if note and not effective and info.decision:
        # 「（2014年…公布 根据2025年11月21日…修正）」没写施行日期，同一页前面那份决定的题注里有
        decided, decided_effective = dates_from_note(info.decision[1])
        if decided == publish and decided_effective:
            effective = decided_effective
            parts.append(f"自{to_cn(effective)}起施行")
    if not publish and info.signed:
        publish = info.signed
        parts.append(f"{to_cn(publish)}{info.order}公布")
    if not effective and info.effective:
        effective = info.effective
        if not re.search("施行|实施", note) and effective != publish:
            parts.append(f"自{to_cn(effective)}起施行")
    item.publication_date, item.in_effect_date = publish, effective
    item.note = f"（{'　'.join(parts)}）" if parts else None
    return item


class GazetteProvider(Provider):
    BASE_URL = "https://www.gov.cn"
    INDEX = f"{BASE_URL}/gongbao/gbgl.json"
    HEADERS: ClassVar[dict[str, str]] = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
    }
    # 目录页一定有的一段，没有时是被限流的验证页
    MARKER = "国务院公报"

    async def issues(self) -> list[Issue]:
        return parse_issues(await net.get_json("GET", self.INDEX, headers=self.HEADERS))

    async def issue_items(self, issue: Issue) -> list[LawItem]:
        """一期里的国务院令、部门令，日期从文章页读出。目录页不缓存，文章页缓存，下载时不再请求。"""
        html = await net.get_text("GET", issue.url, marker=self.MARKER, headers=self.HEADERS)
        items = parse_issue(html, issue.url)
        return list(await asyncio.gather(*(self.with_dates(item) for item in items)))

    async def with_dates(self, item: LawItem) -> LawItem:
        _, lines = page_lines(await self.fetch_document(item))
        return item_with_dates(item, order_info([text if not table else "" for text, table in lines], item.title))

    async def fetch_document(self, item: LawItem) -> Path:
        name = urllib.parse.urlparse(item.file_link).path.split("/")[-1]
        return await self.cache.download(item.file_link, CacheType.HTML, headers=self.HEADERS,
                                         filename=f"gongbao_{name}")

    async def note(self, item: LawItem) -> str:
        return item.note or ""

    async def header_note(self, item: LawItem, parsed_note: str) -> str:
        """列目录时已经用题注和令拼好了，比原文里的题注全。"""
        return item.note or parsed_note

    def body(self, item: LawItem, lines: list[str]) -> list[str]:
        return own_lines(lines)
