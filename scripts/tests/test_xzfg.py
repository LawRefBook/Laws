"""国家行政法规库：列表页的解析、请求参数、没有 Word 时退回网页。"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lawref.fetch.cache import DownloadCache
from lawref.fetch.models import LawItem
from lawref.fetch.sources import AdministrativeRegulationDatabaseProvider, xzfg
from lawref.parse import parse_file
from lawref.parse.content import build

BASE = "https://xzfg.moj.gov.cn"


def row(law_id, title, published, effective="", history=()):
    """列表里的一部。history：[(日期, 编号)]，含现行版本自己。"""
    records = "".join(
        f'<div class="incident-record" data-time="{date}">'
        f'<a class="{"on" if old_id == law_id else ""}" href="{BASE}/front/law/detail?LawID={old_id}">旧{title}</a></div>'
        for date, old_id in history)
    effective = f'<li class="implemented-date">\n {effective}施行\n</li>' if effective else ""
    return f"""<li class="list-item"><div>1.</div><div class="list-item-body"><div class="col-left">
        <div class="title"><a target="_blank" href="{BASE}/front/law/detail?LawID={law_id}&Query=x">{title}</a></div>
        <ul class="info-list"><li class="publish-date">\n {published}公布\n</li>{effective}</ul></div>
        <div class="col-right"><ul class="download-select"><li class="select-item">
        <a href="{BASE}/law/download?LawID={law_id}">Word</a></li></ul></div></div>
        <div class="fold-con"><div class="incident-record-inner">{records}</div></div></li>"""


def page(*rows, total=603):
    return (f'<html><body><input id="law-total" type="hidden" value="{total}" />'
            f'<ul class="searching-results-list">{"".join(rows)}</ul></body></html>')


LIST = page(
    row(1844, "事业单位登记管理条例", "2026-10-17", "2026-12-01", [("2026-10-17", 1844)]),
    # 检索结果的标题里有高亮标签
    row(1843, "中华人民共和国<font color=red>审计</font><font color=red>法</font>实施条例", "2026-09-19", "2026-12-01",
        [("1997-10-21", 1195), ("2010-02-11", 492), ("2026-09-19", 1843)]),
    row(7, "政务院关于某办法", "1950-01-01"),
)


class ParseListTest(unittest.TestCase):

    def test_current_versions(self):
        result = xzfg.parse_list(LIST)
        self.assertEqual(result.total, 603)
        self.assertEqual([(i.id, i.title, i.publication_date, i.in_effect_date) for i in result.items], [
            ("1844", "事业单位登记管理条例", "2026-10-17", "2026-12-01"),
            ("1843", "中华人民共和国审计法实施条例", "2026-09-19", "2026-12-01"),
            ("7", "政务院关于某办法", "1950-01-01", None),
        ])
        self.assertEqual({(i.folder, i.released_by) for i in result.items}, {("行政法规", "国务院")})

    def test_history(self):
        items = xzfg.parse_list(LIST, history=True).items
        # 旧版本排在现行版本前面，现行版本不重复
        self.assertEqual([(i.id, i.publication_date, i.in_effect_date) for i in items], [
            ("1844", "2026-10-17", "2026-12-01"),
            ("1195", "1997-10-21", None), ("492", "2010-02-11", None), ("1843", "2026-09-19", "2026-12-01"),
            ("7", "1950-01-01", None),
        ])
        self.assertEqual(items[1].title, "旧中华人民共和国审计法实施条例")

    def test_empty(self):
        result = xzfg.parse_list(page(total=0))
        self.assertEqual((result.total, result.items), (0, []))


class RequestTest(unittest.IsolatedAsyncioTestCase):

    async def call(self, run, html=LIST):
        with mock.patch("lawref.fetch.net.get_text", return_value=html) as get_text:
            result = await run(AdministrativeRegulationDatabaseProvider())
        return result, get_text.call_args.args[1], get_text.call_args.kwargs

    async def test_list(self):
        result, url, kwargs = await self.call(lambda p: p.search(3))
        self.assertEqual((url, kwargs["params"]), (f"{BASE}/search2.html", {"PageIndex": 3}))
        # 页面不对时 net 当作被限流重试
        self.assertEqual(kwargs["marker"], 'id="law-total"')
        self.assertEqual(len(result.items), 3)

    async def test_title_search(self):
        _, url, kwargs = await self.call(lambda p: p.search_title("审计法实施条例"))
        self.assertEqual(url, f"{BASE}/SearchTitleFront")
        self.assertEqual(kwargs["params"], {"SiteID": 122, "Query": "审计法实施条例", "Type": 1,
                                            "QueryAll": "审计法实施条例ZVING1", "PageIndex": 1})

    async def test_past_last_page(self):
        # 603 部每页 10 部，共 61 页
        result, _, _ = await self.call(lambda p: p.search(62))
        self.assertEqual(result.items, [])
        result, _, _ = await self.call(lambda p: p.search(61))
        self.assertEqual(len(result.items), 3)


DETAIL = """<html><body><div class="text-title">某条例</div><div class="law-chapter">
    <p><span>&nbsp;</span></p><p><span>某条例</span></p>
    <p><span>(2011年7月7日中华人民共和国国务院令第599号公布　</span><span>2026年8月30日中华人民共和国国务院令第845号修订)</span></p>
    <h2><span>第一章　总　　则</span></h2>
    <p><span>第一条　</span><span>为了某事，制定本条例。</span></p>
    <h2><span>第二章　附　　则</span></h2>
    <p><span>第二条　</span><span>本条例自2027年1月1日起施行。</span></p>
    </div><footer><p>中华人民共和国司法部 版权所有</p></footer></body></html>"""


class FetchDocumentTest(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.provider = AdministrativeRegulationDatabaseProvider(DownloadCache(Path(self.tmp.name)))
        self.item = LawItem(id="1841", title="某条例", released_by="国务院", folder="行政法规",
                            publication_date="2026-08-30")

    async def fetch(self, responses: dict[str, bytes]):
        requested = []

        async def download(url, path, headers=None):
            requested.append(url)
            path.write_bytes(next(body for part, body in responses.items() if part in url))

        with mock.patch("lawref.fetch.net.download", side_effect=download):
            return await self.provider.fetch_document(self.item), requested

    async def test_word(self):
        path, requested = await self.fetch({"/law/download": b"PK\x03\x04..."})
        self.assertEqual((path.name, requested), ("xzfg_1841.docx", [f"{BASE}/law/download?LawID=1841"]))

    async def test_falls_back_to_page(self):
        path, requested = await self.fetch({"/law/download": b"", "/front/law/detail": DETAIL.encode()})
        self.assertEqual(path.name, "xzfg_1841.html")
        self.assertEqual(len(requested), 2)
        # 空白的 Word 不留在缓存里，下次还会再试
        self.assertFalse((Path(self.tmp.name) / "words" / "xzfg_1841.docx").exists())
        doc = parse_file(path, "某条例")
        self.assertEqual(build(doc.title, doc.note, doc.lines), [
            "# 某条例",
            "2011年7月7日 中华人民共和国国务院令第599号公布",
            "2026年8月30日 中华人民共和国国务院令第845号修订",
            "<!-- INFO END -->",
            "## 第一章 总则", "第一条 为了某事，制定本条例。",
            "## 第二章 附则", "第二条 本条例自2027年1月1日起施行。"])

    async def test_nothing(self):
        with self.assertRaisesRegex(ValueError, "没有原文"):
            await self.fetch({"/law/download": b"", "/front/law/detail": b"<html><body></body></html>"})
        self.assertEqual(list(Path(self.tmp.name).rglob("xzfg_*")), [])


if __name__ == "__main__":
    unittest.main()
