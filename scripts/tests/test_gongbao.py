"""国务院公报：期号索引、目录页、令里的日期、文章页的解析。"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lawref.fetch import pipeline
from lawref.fetch.cache import DownloadCache
from lawref.fetch.models import LawItem
from lawref.fetch.sources import GazetteProvider, gongbao
from lawref.fetch.sources.gongbao import Issue
from lawref.parse import parse_file
from lawref.parse.content import build
from lawref.parse.html import page_lines

ISSUE_URL = "https://www.gov.cn/gongbao/2026/issue_13106/"


def index(years: dict[str, dict[str, str]]) -> list[dict]:
    """gbgl.json：{年: {期: 目录页链接}}。"""
    return [{"values": {year: {number: {"gname": url, "issue": number, "iszk": 0} for number, url in numbers.items()}
                        for year, numbers in years.items()}}]


INDEX = index({
    "2026年": {"第32号": ISSUE_URL, "第31号": "https://www.gov.cn/gongbao/2026/issue_13086/"},
    "2025年": {"第35号": "https://www.gov.cn/gongbao/2025/issue_12466/"},
})


def issue_page(*links: str) -> str:
    items = "".join(f'<li><a href="{href}" target="_blank"><i></i>\n  {text}\n</a></li>' for href, text in links)
    return f"<html><head><title>国务院公报2026年第32号_中国政府网</title></head><body><div class=\"box\"><ul>{items}</ul></div></body></html>"


ISSUE = issue_page(
    ("./202611/content_1.html", "在某会议上的讲话 …… 中华人民共和国国务院总理 李强"),
    ("./202611/content_2.html", "中华人民共和国国务院令（第848号）<br/>　　基金会管理条例"),
    ("./202611/content_3.html", "中华人民共和国国务院令（第851号）<br/>　　国务院关于修改和废止部分行政法规的决定"),
    ("./202611/content_4.html", "中华人民共和国交通运输部令（2026年第17号）<br/>　　中华人民共和国船舶及其有关作业活动污染海洋环境防治管理规定"),
    ("./202611/content_5.html", "金融监管总局关于印发《某办法（试行）》的通知<br/>　　某办法（试行）"),
    # 版面折行：「…的<br>决定」是一个标题；决定的附件目录不是法规
    ("../../content/2016/content_6.htm", "国家发展改革委令（第31号）<br>　　国家发展和改革委员会关于废止部分规章的<br>　　　决定<br>"
                                          "　　国家发展改革委决定废止的规章目录"),
    ("./202611/content_7.html", "国家工商行政管理总局令（第90号）<br/>　　网络购买商品七日无理由退货暂行办法"),
    ("./202611/content_8.html", "中华人民共和国交通部令（2007年第2号）<br/>　　中华人民共和国国际船舶保安规则"),
    ("./202611/content_9.html", "中华人民共和国主席令（第四十三号）<br/>　　中华人民共和国证券法"),
)


class IssuesTest(unittest.TestCase):

    def test_parse_index(self):
        self.assertEqual([(i.year, i.number, i.label) for i in gongbao.parse_issues(INDEX)],
                         [(2026, 32, "2026年第32号"), (2026, 31, "2026年第31号"), (2025, 35, "2025年第35号")])

    def test_select(self):
        issues = gongbao.parse_issues(INDEX)
        labels = lambda *specs: [i.label for i in gongbao.select_issues(issues, specs)]  # noqa: E731
        self.assertEqual(labels(), ["2026年第32号"])
        self.assertEqual(labels("2026-31"), ["2026年第31号"])
        self.assertEqual(labels("2026/31", "2026"), ["2026年第31号", "2026年第32号"])
        # 目录页链接，末尾的斜杠可有可无
        self.assertEqual(labels(ISSUE_URL.rstrip("/")), ["2026年第32号"])
        # 索引里还没有的期
        self.assertEqual(gongbao.select_issues(issues, ("https://www.gov.cn/gongbao/2026/issue_13126/",)),
                         [Issue(0, 0, "https://www.gov.cn/gongbao/2026/issue_13126/")])
        for bad in ("2024", "2026-40", "第32号"):
            with self.assertRaises(ValueError):
                gongbao.select_issues(issues, (bad,))


class ParseIssueTest(unittest.TestCase):

    def test_orders_only(self):
        items = gongbao.parse_issue(ISSUE, ISSUE_URL)
        self.assertEqual([(i.title, i.released_by, i.folder) for i in items], [
            ("基金会管理条例", "国务院", "行政法规"),
            ("国务院关于修改和废止部分行政法规的决定", "国务院", "行政法规"),
            ("中华人民共和国船舶及其有关作业活动污染海洋环境防治管理规定", "交通运输部", "部门规章/交通运输部"),
            ("国家发展和改革委员会关于废止部分规章的决定", "国家发展改革委", "部门规章/国家发展和改革委员会"),
            # 旧机构的令放在现在的部门下
            ("网络购买商品七日无理由退货暂行办法", "国家工商行政管理总局", "部门规章/市场监督管理总局"),
            ("中华人民共和国国际船舶保安规则", "交通部", "部门规章/交通运输部"),
        ])
        self.assertEqual(items[0].file_link, "https://www.gov.cn/gongbao/2026/issue_13106/202611/content_2.html")
        self.assertEqual(items[3].file_link, "https://www.gov.cn/gongbao/content/2016/content_6.htm")
        self.assertTrue(all(i.id == i.file_link for i in items))

    def test_order_folder(self):
        self.assertEqual(gongbao.order_folder("国家市场监督管理总局令（第121号）"), ("国家市场监督管理总局", "部门规章/市场监督管理总局"))
        # 联合发布的按第一个部门
        self.assertEqual(gongbao.order_folder("中华人民共和国财政部 国家税务总局令（第46号）"), ("财政部", "部门规章/财政部"))
        self.assertIsNone(gongbao.order_folder("国务院关于某事的命令"))
        self.assertIsNone(gongbao.order_folder("中华人民共和国主席令（第四十三号）"))


def page(*paragraphs: str) -> str:
    body = "".join(p if p.startswith("<") else f"<p>{p}</p>" for p in paragraphs)
    return f'<html><body><div class="pages_content" id="UCAP-CONTENT">{body}</div></body></html>'


# 国务院令和修订后的条例排在同一页，标题后面的题注没有施行日期
REVISED = page(
    "中华人民共和国国务院令", "第　848　号",
    "《基金会管理条例》已经2026年9月11日国务院第96次常务会议修订通过，现予公布，自2027年1月1日起施行。",
    "总　理　　李　强", "2026年10月13日", "&nbsp;",
    "基金会管理条例",
    "（2004年3月8日中华人民共和国国务院令第400号公布 2026年10月13日中华人民共和国国务院令第848号修订）",
    "第一章　总　　则", "第一条　为了规范基金会的组织和活动，制定本条例。",
    "第二条　本条例自2027年1月1日起施行。",
)

# 2011 年前后的页面：没有题注，署名的日期写成汉字，整章在一个 <p> 里用 <br> 分段
OLD = page(
    "<p align=\"center\"><strong>中华人民共和国国务院令</strong></p>",
    "<p align=\"center\">第　<strong>610</strong>　号</p>",
    "<p>　　《中华人民共和国船舶吨税暂行条例》已经2011年11月23日国务院第182次常务会议通过，现予公布，自2012年1月1日起施行。<br>\n</p>",
    "<p style=\"text-align: right;\">总　理　　温家宝　　　<br>\n二○一一年十二月五日　　</p>",
    "<p align=\"center\"><strong>中华人民共和国船舶吨税暂行条例</strong></p>",
    "<p>　　<strong>第一条</strong>　自境外港口进入境内港口的船舶，应当依照本条例缴纳船舶吨税。<br>\n"
    "　　<strong>第二条</strong>　吨税的税目、税率依照本条例所附的《吨税税目税率表》执行。<br>\n"
    "　　本条例自2012年1月1日起施行。</p>",
)

# 修改决定和修改后的全文排在同一页，决定里有「本决定自…起施行。」
AMENDED = page(
    "中华人民共和国国防科学技术工业委员会令", "第 22 号",
    "《国防科工委关于修改〈国防科学技术工业委员会行政复议实施办法〉的决定》已经2007年1月26日国防科工委第47次主任办公会议审议通过，"
    "现予公布，自2007年3月10日起施行。",
    "主 任 张云川", "二○○七年二月七日",
    "国防科工委关于修改《国防科学技术工业委员会", "行 政 复 议 实 施 办 法 》的 决 定",
    "一、删去第十五条。", "本决定自2007年3月10日起施行。",
    "国防科学技术工业委员会行政复议实施办法",
    "第一条　为规范行政复议工作，制定本办法。",
)

# 题注只有通过日期，公布日期在令里；「自公布之日起施行」
PASSED_ONLY = page(
    "中华人民共和国国土资源部令", "第 63 号",
    "《不动产登记暂行条例实施细则》已经2015年6月29日国土资源部第3次部务会议审议通过，现予公布，自公布之日起施行。",
    "部 长 姜大明", "2016年1月1日",
    "不动产登记暂行条例实施细则", "（2015年6月29日国土资源部第3次部务会议通过）",
    "第一条　为规范不动产登记行为，制定本实施细则。",
)

# 「现予发布施行」，标题拆成两段
SPLIT_TITLE = page(
    "中华人民共和国铁道部令", "第 5 号",
    "《合资铁路与地方铁路行车安全管理办法》已经2000年8月7日铁道部部长办公会议通过，现予发布施行。",
    "部 长 傅志寰", "二○○○年十月一日",
    "合资铁路与地方铁路", "行车安全管理办法",
    "第一条　为规范行车安全管理，制定本办法。",
)


# 2026 年的页面没有令，题注按版面折成两段
SPLIT_NOTE = page(
    "网络销售重点工业产品质量安全", "监督管理规定",
    "（2025年11月7日经市场监管总局局务会议通过 2025年12月8日市场监",
    "管总局令第110号公布 自2026年12月1日起施行）",
    "第一章　总　　则", "第一条　为了加强监督管理，制定本规定。",
)

# 修改决定后面依次是修改后的几部规章，各有题注；决定的标题、题注都折行
SEVERAL = page(
    "市场监管总局关于修改《个体工商户", "年度报告办法》等两部规章的决定",
    "（2025年11月17日经市场监管总局第25次局务会议通过 2025年11月21",
    "日市场监管总局令第108号公布 自2025年12月25日起施行）",
    "一、对《个体工商户年度报告办法》作出修改", "本决定自2025年12月25日起施行。",
    "个体工商户年度报告办法",
    "（2014年8月19日国家工商行政管理总局令第69号公布 根据2025年11月21日国家市场监督管理总局令第108号修正）",
    "第一条　为了规范个体工商户年度报告，制定本办法。", "第二条　本办法自2014年10月1日起施行。",
    "企业经营异常名录管理办法",
    "（2014年8月19日国家工商行政管理总局令第68号公布 根据2025年11月21日国家市场监督管理总局令第108号修正）",
    "第一条　为了规范企业经营异常名录管理，制定本办法。",
)

# 修改决定后面按附件重新公布各部规章的全文，没有题注（海关总署令第262号）。
# 第一部带着自己的附件（申请书格式），第二部的标题折成两段
ATTACHMENTS = page(
    "海关总署关于修改部分规章的决定", "（2023年3月9日海关总署令第262号公布 自2023年4月15日起施行）",
    "本决定自2023年4月15日起施行。",
    "附件13", "出入境邮轮检疫管理办法",
    "第一章　总　　则", "第一条　为了规范出入境邮轮检疫，制定本办法。", "第二条　申请人应当提交申请书。",
    "附件1", "出入境邮轮检疫申请书（格式）",
    "第四十五条　本办法自2017年1月1日起施行。",
    "附件14", "中华人民共和国海关关于", "境内公路承运海关监管货物的运输企业及其车辆的管理办法",
    "第一章　总　　则", "第一条　为加强管理，制定本办法。",
)

# 决定后面重新公布的全文没有自己的题注
REPUBLISHED = page(
    "公安部关于修改《警车管理规定》的决定",
    "（2025年10月29日经第2次公安部部务会议审议通过 2025年11月25日",
    "公安部令第174号公布 自2025年12月29日起施行）",
    "一、将第一条修改为某某。", "本决定自2025年12月29日起施行。",
    "《警车管理规定》根据本决定作相应修改，重新公布。",
    "警车管理规定",
    "第一条　为了加强对警车使用的管理，制定本规定。",
)


class DatesTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, html: str) -> Path:
        path = Path(self.tmp.name) / "page.html"
        path.write_text(html, encoding="utf-8")
        return path

    def item(self, html: str, title: str) -> LawItem:
        _, lines = page_lines(self.write(html))
        info = gongbao.order_info([text for text, _ in lines], title)
        item = LawItem(id="x", title=title, released_by="", folder="行政法规")
        return gongbao.item_with_dates(item, info)

    def dates(self, html: str, title: str):
        item = self.item(html, title)
        return item.publication_date, item.in_effect_date, item.note

    def test_revised(self):
        self.assertEqual(self.dates(REVISED, "基金会管理条例"), (
            "2026-10-13", "2027-01-01",
            "（2004年3月8日中华人民共和国国务院令第400号公布 2026年10月13日中华人民共和国国务院令第848号修订"
            "　自2027年1月1日起施行）"))

    def test_old_page_without_note(self):
        self.assertEqual(self.dates(OLD, "中华人民共和国船舶吨税暂行条例"), (
            "2011-12-05", "2012-01-01", "（2011年12月5日中华人民共和国国务院令第610号公布　自2012年1月1日起施行）"))

    def test_decision_before_full_text(self):
        # 「本决定自2007年3月10日起施行。」不是署名的日期
        self.assertEqual(self.dates(AMENDED, "国防科学技术工业委员会行政复议实施办法"), (
            "2007-02-07", "2007-03-10",
            "（2007年2月7日中华人民共和国国防科学技术工业委员会令第22号公布　自2007年3月10日起施行）"))

    def test_note_with_only_passing_date(self):
        self.assertEqual(self.dates(PASSED_ONLY, "不动产登记暂行条例实施细则"), (
            "2016-01-01", "2016-01-01",
            "（2015年6月29日国土资源部第3次部务会议通过　2016年1月1日中华人民共和国国土资源部令第63号公布）"))

    def test_published_and_effective_at_once(self):
        self.assertEqual(self.dates(SPLIT_TITLE, "合资铁路与地方铁路行车安全管理办法"), (
            "2000-10-01", "2000-10-01", "（2000年10月1日中华人民共和国铁道部令第5号公布）"))

    def test_split_note(self):
        self.assertEqual(self.dates(SPLIT_NOTE, "网络销售重点工业产品质量安全监督管理规定"), (
            "2025-12-08", "2026-12-01",
            "（2025年11月7日经市场监管总局局务会议通过 2025年12月8日市场监管总局令第110号公布 自2026年12月1日起施行）"))
        doc = parse_file(self.write(SPLIT_NOTE), "网络销售重点工业产品质量安全监督管理规定")
        self.assertTrue(doc.note.endswith("自2026年12月1日起施行）"), doc.note)
        self.assertEqual(doc.lines[0], "第一章 总 则")

    def test_note_not_starting_with_date(self):
        # 联合发布：题注以「经…」开头，折成三段
        html = page(
            "永久基本农田保护红线管理办法",
            "（经自然资源部2024年12月6日第4次部务会议和农业农村部2025年7月7",
            "日第8次常务会议审议通过 2025年8月29日自然资源部、农业农村部令第17",
            "号公布 自2025年10月1日起施行）",
            "第一条　为了落实最严格的耕地保护制度，制定本办法。",
        )
        item = self.item(html, "永久基本农田保护红线管理办法")
        self.assertEqual((item.publication_date, item.in_effect_date), ("2025-08-29", "2025-10-01"))
        lines = build("永久基本农田保护红线管理办法", item.note, ["第一条 为了落实最严格的耕地保护制度，制定本办法。"])
        self.assertEqual(lines[1:5], ["2024年12月6日 经自然资源部第4次部务会议和农业农村部", "2025年7月7日 第8次常务会议审议通过",
                                      "2025年8月29日 自然资源部、农业农村部令第17号公布", "2025年10月1日 施行"])

    def test_abolition_in_note(self):
        """题注末尾的「…《旧目录》同时废止」不算这部的日期，也不写进头部。"""
        for note, expected in [
            ("（2025年12月15日国家发展改革委、商务部令第37号公布 自2026年2月1日起施行 2022年10月26日国家发展改革委、"
             "商务部公布的《鼓励外商投资产业目录（2022年版）》同时废止）",
             ("2025-12-15", "2026-02-01", "（2025年12月15日国家发展改革委、商务部令第37号公布 自2026年2月1日起施行）")),
            # 「经…同意」说完了，后面的日期是公布的
            ("（经国家发展改革委委务会议审议通过和商务部审签并经国务院同意2025年12月15日国家发展改革委、商务部令第37号公布"
             "　自2026年2月1日起施行）",
             ("2025-12-15", "2026-02-01", "（2025年12月15日经国家发展改革委委务会议审议通过和商务部审签并经国务院同意，"
                                          "国家发展改革委、商务部令第37号公布　自2026年2月1日起施行）")),
            ("（2024年11月27日国家发展改革委令第28号公布 自2025年1月1日起施行，《西部地区鼓励类产业目录（2020年本）》同时废止）",
             ("2024-11-27", "2025-01-01", "（2024年11月27日国家发展改革委令第28号公布 自2025年1月1日起施行）")),
        ]:
            item = gongbao.item_with_dates(LawItem(id="x", title="某目录", released_by="", folder=""),
                                           gongbao.OrderInfo(note=note))
            self.assertEqual((item.publication_date, item.in_effect_date, item.note), expected)

    def test_long_split_notes(self):
        """修改历史长的题注折成五六段；折开的地方可以在日期中间，第一段里没有完整的日期。"""
        html = page(
            "某某办法",
            "（2008年3月24日中国证券监督管理委员会第224次主席办公会议审议通",
            "过 根据2011年8月1日中国证券监督管理委员会《关于修改某某办法的决定》修正 2014年7月7日中国证券监督管理",
            "委员会第52次主席办公会议修订 根据2016年9月8日中国证券监督管理委员",
            "会《关于修改〈某某办法〉的决定》、2019年10月18日中",
            "国证券监督管理委员会《关于修改〈某某办法〉的决定》修正）",
            "第一条　为了规范某事，制定本办法。",
            "第二条　本办法自公布之日起施行。",
            "另一办法",
            "（中国银行保险监督管理委员会令2020年第4号公布 根据2025年5月15",
            "日《国家金融监督管理总局关于修改部分规章的决定》第一次修正）",
            "第一条　另一部。",
        )
        item = self.item(html, "某某办法")
        self.assertEqual(item.publication_date, "2019-10-18")
        doc = parse_file(self.write(html), "某某办法")
        self.assertTrue(doc.note.endswith("的决定》修正）"), doc.note)
        self.assertEqual(doc.lines, ["第一条 为了规范某事，制定本办法。", "第二条 本办法自公布之日起施行。"])
        doc = parse_file(self.write(html), "另一办法")
        self.assertTrue(doc.note.startswith("（中国银行保险监督管理委员会令2020年第4号公布"), doc.note)
        self.assertEqual(doc.lines, ["第一条 另一部。"])

    def test_typo_in_note_year(self):
        item = gongbao.item_with_dates(LawItem(id="x", title="某办法", released_by="", folder=""), gongbao.OrderInfo(
            note="（2013年10月8日某会议修订 根据2015年12月30日、2 017年9月7日某《决定》修正）"))
        self.assertEqual((item.publication_date, item.note),
                         ("2017-09-07", "（2013年10月8日某会议修订 根据2015年12月30日、2017年9月7日某《决定》修正）"))

    def test_bracketed_paragraphs_not_joined(self):
        # 正文里以括号开头、自己配平的段，即使和下一段拼起来像题注也不接
        _, lines = page_lines(self.write(page(
            "（100℉）。在海平面以上，温度递减率为每1000米下降6.5℃（1000英尺，温度下降3.6℉）。",
            "（c）修正系数（气缸筒不适用）",
        )))
        self.assertEqual(len(lines), 2)

    def test_several_on_one_page(self):
        # 修正后的全文没写施行日期，取同一页决定的
        self.assertEqual(self.dates(SEVERAL, "企业经营异常名录管理办法"), (
            "2025-11-21", "2025-12-25",
            "（2014年8月19日国家工商行政管理总局令第68号公布 根据2025年11月21日国家市场监督管理总局令第108号修正"
            "　自2025年12月25日起施行）"))
        # 正文到下一部规章的标题为止
        doc = parse_file(self.write(SEVERAL), "个体工商户年度报告办法")
        self.assertEqual(doc.lines, ["第一条 为了规范个体工商户年度报告，制定本办法。", "第二条 本办法自2014年10月1日起施行。"])
        doc = parse_file(self.write(SEVERAL), "企业经营异常名录管理办法")
        self.assertEqual(doc.lines, ["第一条 为了规范企业经营异常名录管理，制定本办法。"])

    def test_attachments_on_one_page(self):
        # 正文到下一个附件里的规章为止，自己的附件留着
        doc = parse_file(self.write(ATTACHMENTS), "出入境邮轮检疫管理办法")
        lines = gongbao.own_lines(doc.lines)
        self.assertEqual(lines[-3:], ["附件1", "出入境邮轮检疫申请书（格式）", "第四十五条 本办法自2017年1月1日起施行。"])
        self.assertFalse(any("境内公路" in line for line in lines))
        # 最后一个附件一直到页尾
        doc = parse_file(self.write(ATTACHMENTS), "中华人民共和国海关关于境内公路承运海关监管货物的运输企业及其车辆的管理办法")
        self.assertEqual(gongbao.own_lines(doc.lines), doc.lines)
        self.assertEqual(doc.lines[-1], "第一条 为加强管理，制定本办法。")
        # 没有第一条之前的「附件N」不算：决定本身的附件
        self.assertEqual(gongbao.own_lines(["附件1", "某某办法", "第一条 甲。"]), ["附件1", "某某办法", "第一条 甲。"])

    def test_republished_without_note(self):
        self.assertEqual(self.dates(REPUBLISHED, "警车管理规定"), (
            "2025-11-25", "2025-12-29",
            "（根据2025年11月25日《公安部关于修改〈警车管理规定〉的决定》修正　自2025年12月29日起施行）"))

    def test_mixed_breaks(self):
        # html.parser 把 <br> 之后的 <br/> 后面的文字当成它的子节点，换掉 <br/> 会丢正文
        _, lines = page_lines(self.write(page("<p>第一条 甲。<br>第二条 乙。</p>", "<p>第三条 丙。<br/>第四条 丁。</p>")))
        self.assertEqual([text for text, _ in lines], ["第一条 甲。", "第二条 乙。", "第三条 丙。", "第四条 丁。"])

    def test_title_not_found(self):
        self.assertEqual(self.dates(REVISED, "另一部条例"), (None, None, None))

    def test_parse_from_title(self):
        """标题前面的令不进正文，<br> 分开的条文各占一行，拆成两段的标题也认得出。"""
        for html, title, first in [
            (REVISED, "基金会管理条例", "## 第一章 总则"),
            (OLD, "中华人民共和国船舶吨税暂行条例", "第一条 自境外港口进入境内港口的船舶，应当依照本条例缴纳船舶吨税。"),
            (AMENDED, "国防科学技术工业委员会行政复议实施办法", "第一条 为规范行政复议工作，制定本办法。"),
            (SPLIT_TITLE, "合资铁路与地方铁路行车安全管理办法", "第一条 为规范行车安全管理，制定本办法。"),
        ]:
            with self.subTest(title):
                doc = parse_file(self.write(html), title)
                lines = build(doc.title, doc.note, doc.lines)
                body = lines[lines.index("<!-- INFO END -->") + 1:]
                self.assertEqual(body[0], first)
                self.assertEqual(doc.title, title)
        doc = parse_file(self.write(OLD), "中华人民共和国船舶吨税暂行条例")
        self.assertEqual(doc.lines[-2:], ["第二条 吨税的税目、税率依照本条例所附的《吨税税目税率表》执行。", "本条例自2012年1月1日起施行。"])


class ProviderTest(unittest.IsolatedAsyncioTestCase):
    """列目录时读文章页的日期，下载时用缓存里的同一个文件，写进 out/ 的头部是拼好的题注。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.provider = GazetteProvider(DownloadCache(root / "cache"))
        html = root / "cache" / "html"
        html.mkdir(parents=True)
        (html / "gongbao_content_2.html").write_text(REVISED, encoding="utf-8")
        self.out = root / "out"
        patcher = mock.patch.object(pipeline, "OUT_DIR", self.out)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_issue_to_file(self):
        listing = issue_page(("./202611/content_2.html", "中华人民共和国国务院令（第848号）<br/>　　基金会管理条例"))
        with mock.patch("lawref.fetch.net.get_text", return_value=listing) as get_text, \
             mock.patch("lawref.fetch.net.download", side_effect=AssertionError("文章页应该已经在缓存里")):
            items = await self.provider.issue_items(Issue(2026, 32, ISSUE_URL))
            self.assertEqual(get_text.call_args.args[1], ISSUE_URL)
            self.assertEqual(get_text.call_args.kwargs["marker"], "国务院公报")
            self.assertEqual([(i.title, i.publication_date, i.in_effect_date) for i in items],
                             [("基金会管理条例", "2026-10-13", "2027-01-01")])
            path = await pipeline.process_item(self.provider, items[0])
        self.assertEqual(path, self.out / "行政法规" / "基金会管理条例(2026-10-13).md")
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(
            "# 基金会管理条例\n\n2004年3月8日 中华人民共和国国务院令第400号公布\n\n"
            "2026年10月13日 中华人民共和国国务院令第848号修订\n\n2027年1月1日 施行\n\n<!-- INFO END -->\n\n## 第一章 总则\n\n"
        ), text[:300])
        self.assertNotIn("现予公布", text)


if __name__ == "__main__":
    unittest.main()
