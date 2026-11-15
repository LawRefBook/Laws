"""国家行政法规库：https://xzfg.moj.gov.cn

司法部维护的行政法规官方文本，只列现行有效的，每部带「历史沿革」：历次修订前的版本也能下载。
没有接口，列表和检索都是服务器渲染的网页；原文是 Word，交给 parse_word。
"""
import math
import re
from pathlib import Path
from typing import ClassVar

import bs4

from lawref.dates import parse_iso
from lawref.fetch import net
from lawref.fetch.cache import CacheType
from lawref.fetch.models import LawItem, Page

from .base import Provider

FOLDER = "行政法规"
LAWMAKER = "国务院"
# 每页固定 10 部，改不了
PAGE_SIZE = 10

_LAW_ID = re.compile(r"[?&]LawID=(\d+)")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")


def _law_id(link: bs4.Tag | None) -> str:
    m = _LAW_ID.search(link.get("href", "")) if link else None
    return m.group(1) if m else ""


def _date(text: str) -> str | None:
    """「2026-09-19公布」「2026-12-01施行」里的日期。"""
    m = _ISO.search(text)
    return m.group(0) if m and parse_iso(m.group(0)) else None


def _text(node: bs4.Tag | None) -> str:
    return node.get_text() if node else ""


def _title(link: bs4.Tag) -> str:
    # 检索结果的标题里有高亮用的 <font>
    return re.sub(r"\s+", "", link.get_text())


def parse_list(html: str, history: bool = False) -> Page:
    """列表页、检索结果页 → 条目。history 时带上历史沿革里的旧版本，从旧到新排在现行版本前面。

    旧版本只有公布日期，没有施行日期。
    """
    soup = bs4.BeautifulSoup(html, "html.parser")
    items: list[LawItem] = []
    for row in soup.select("ul.searching-results-list > li.list-item"):
        link = row.select_one(".title a")
        law_id = _law_id(link)
        if not law_id:
            continue
        current = LawItem(
            id=law_id,
            title=_title(link),
            released_by=LAWMAKER,
            folder=FOLDER,
            publication_date=_date(_text(row.select_one(".publish-date"))),
            in_effect_date=_date(_text(row.select_one(".implemented-date"))),
        )
        if history:
            for record in row.select(".incident-record"):
                old = record.select_one("a")
                old_id = _law_id(old)
                published = _date(record.get("data-time", ""))
                if old_id and old_id != law_id and published:
                    items.append(LawItem(id=old_id, title=_title(old), released_by=LAWMAKER, folder=FOLDER,
                                         publication_date=published))
        items.append(current)
    total = soup.select_one("#law-total")
    return Page(total=int(total["value"]) if total and total.get("value", "").isdigit() else len(items), items=items)


class AdministrativeRegulationDatabaseProvider(Provider):
    BASE_URL = "https://xzfg.moj.gov.cn"
    SITE_ID = 122
    # 标题检索（Type）
    TITLE_SEARCH = 1
    # 正常的列表页里都有这个隐藏字段，被限流时返回的页面里没有
    MARKER = 'id="law-total"'
    # 正文页里放正文的容器，parse_html 按它取正文
    BODY = b'class="law-chapter"'
    HEADERS: ClassVar[dict[str, str]] = {
        "Referer": "https://xzfg.moj.gov.cn/search2.html",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36",
    }

    async def search(self, page_num: int = 1, history: bool = False) -> Page:
        """全部现行有效的行政法规，按公布日期从新到旧排列。"""
        return await self._list(f"{self.BASE_URL}/search2.html", {"PageIndex": page_num}, page_num, history)

    async def search_title(self, title: str, page_num: int = 1, history: bool = False) -> Page:
        """按标题检索。检索词会被分词，结果里有标题只是相近的，要完全一致的由调用方再筛。"""
        # 检索词最长 30 个字，和页面上的输入框一样
        title = title[:30]
        params = {"SiteID": self.SITE_ID, "Query": title, "Type": self.TITLE_SEARCH,
                  # 页面把「在结果中检索」的历次检索词拼在这里，不传时检索词不生效、返回全部
                  "QueryAll": f"{title}ZVING{self.TITLE_SEARCH}", "PageIndex": page_num}
        return await self._list(f"{self.BASE_URL}/SearchTitleFront", params, page_num, history)

    async def _list(self, url: str, params: dict, page_num: int, history: bool) -> Page:
        page = parse_list(await net.get_text("GET", url, marker=self.MARKER, headers=self.HEADERS, params=params),
                          history)
        # 页码超出时网站有时返回空列表、有时返回最后一页，这里统一成空列表，翻页到此为止
        if page_num > max(1, math.ceil(page.total / PAGE_SIZE)):
            return Page(total=page.total, items=[])
        return page

    async def fetch_document(self, item: LawItem) -> Path:
        """Word 原文；刚公布的有时还没上传 Word，这时用正文页的网页。"""
        # 先 302 到带时间戳的同一个地址，再返回 Word
        path = await self.cache.download(f"{self.BASE_URL}/law/download?LawID={item.id}", CacheType.WORD,
                                         headers=self.HEADERS, filename=f"xzfg_{item.id}.docx")
        if _starts_with(path, b"PK"):
            return path
        # 没有 Word 时返回状态码 200 的空白，不能留在缓存里
        path.unlink()
        path = await self.cache.download(f"{self.BASE_URL}/front/law/detail?LawID={item.id}", CacheType.HTML,
                                         headers=self.HEADERS, filename=f"xzfg_{item.id}.html")
        if self.BODY not in path.read_bytes():
            path.unlink()
            raise ValueError(f"LawID={item.id} 没有原文")
        return path


def _starts_with(path: Path, magic: bytes) -> bool:
    with open(path, "rb") as f:
        return f.read(len(magic)) == magic
