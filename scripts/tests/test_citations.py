import tempfile
import unittest
from pathlib import Path

from lawref.db import Citation, Database, Law, update
from lawref.db.citations import (
    BARE,
    CONTEXT,
    NAMED,
    SELF,
    LawRef,
    Resolver,
    abbreviations,
    article_index,
    mentions,
    paragraphs,
)


def law_text(title, body, header=("2020年1月1日 通过",)):
    return "\n\n".join([f"# {title}", *header, "<!-- INFO END -->", *body]) + "\n"


class ParagraphTest(unittest.TestCase):
    """分段和段落号要和 App 的 LawContentParser 一致。"""

    def lines(self, text):
        return [(p.line, p.text) for p in paragraphs(text)]

    def test_headings_take_a_number(self):
        text = law_text("某法", ["## 第一章 总则", "第一条 甲", "乙", "第二条 丙", "## 第二章 附则", "第三条 丁"])
        self.assertEqual(self.lines(text), [(1, "第一条 甲\n乙"), (2, "第二条 丙"), (4, "第三条 丁")])

    def test_untitled_section_takes_a_number(self):
        # 没有标题时 App 先建一个空标题的章节，占掉 0
        text = law_text("某规定", ["第一条 甲", "第二条 乙"])
        self.assertEqual(self.lines(text), [(1, "第一条 甲"), (2, "第二条 乙")])

    def test_info_is_not_numbered(self):
        self.assertEqual(self.lines("# 某法\n\n2020年1月1日 通过\n\n第一条 没有 INFO END 时全文都是信息\n"), [])

    def test_first_lines_of_section_join(self):
        text = law_text("某意见", ["各省高级人民法院：", "现通知如下。", "一、甲", "二、乙"])
        self.assertEqual(self.lines(text), [(1, "各省高级人民法院：\n现通知如下。"), (2, "一、甲"), (3, "二、乙")])

    def test_force_break_and_table(self):
        text = law_text("某办法", [
            "第一条 甲", "<!-- FORCE BREAK -->", "附件", "<!-- TABLE -->", "| 一 | 二 |", "| 三 | 四 |",
            "<!-- TABLE END -->", "注：表后", "第二条 乙"])
        result = paragraphs(text)
        self.assertEqual([(p.line, p.is_table) for p in result], [(1, False), (2, False), (3, True), (4, False)])
        self.assertEqual(result[2].text, "<!-- TABLE -->\n| 一 | 二 |\n| 三 | 四 |\n注：表后")

    def test_amendment_breaks_every_line(self):
        text = law_text("刑法修正案（九）", ["一、在刑法第三十七条后增加一条", "- 第三十七条之一 内容", "二、将刑法第五十条修改为"])
        self.assertEqual(self.lines(text), [
            (1, "一、在刑法第三十七条后增加一条\n- 第三十七条之一 内容"), (2, "二、将刑法第五十条修改为")])

    def test_article_index(self):
        text = law_text("某法", ["第一条 甲", "第一百二十条之一 乙", "第一条 重复的不算", "依照第九条"])
        self.assertEqual(article_index(text), {(1, 0): 1, (120, 1): 2})


class MentionTest(unittest.TestCase):

    def kinds(self, text):
        return [(m.seq, m.article, m.sub, m.kind) for m in mentions(text)]

    def test_own_heading_takes_a_seq(self):
        # 「依照」是不是名称由 Resolver 判断
        self.assertEqual(self.kinds("第五条 违反本法第三条规定的，依照第四条处罚；第六条"),
                         [(1, 3, 0, SELF), (2, 4, 0, NAMED), (3, 6, 0, BARE)])

    def test_list_continues_the_same_law(self):
        found = list(mentions("依照刑法第一百五十一条第二款、第一百五十二条和第三百四十七条之一的规定，本解释第二条"))
        self.assertEqual([(m.article, m.sub, m.kind) for m in found],
                         [(151, 0, NAMED), (152, 0, NAMED), (347, 1, NAMED), (2, 0, SELF)])
        self.assertTrue(all(m.name.endswith("刑法") for m in found[:3]))

    def test_quoted_name(self):
        m = next(mentions("根据《中华人民共和国公司法》（2018年修正）第二十条的规定"))
        self.assertEqual((m.kind, m.name, m.quoted), (NAMED, "中华人民共和国公司法", True))
        m = next(mentions("《最高人民法院关于适用〈中华人民共和国民事诉讼法〉的解释》第九十条"))
        self.assertEqual(m.name, "最高人民法院关于适用〈中华人民共和国民事诉讼法〉的解释")

    def test_self_words(self):
        for text in ("本条例第三条", "本暂行办法第三条", "本《实施细则》第三条", "本法第二章第三条", "本编第三条"):
            self.assertEqual(self.kinds(text), [(0, 3, 0, SELF)], text)

    def test_context_and_item_marks(self):
        self.assertEqual(self.kinds("依照该法第三条"), [(0, 3, 0, CONTEXT)])
        self.assertEqual(self.kinds("下列情形：\n（二）第三条规定的"), [(0, 3, 0, BARE)])

    def test_positional_numerals_are_skipped(self):
        # 逐位写的条号 App 读不出来，但仍然占一个 seq
        self.assertEqual(self.kinds("第一二四条 参照本法第一二三条、第十条规定办理"), [(2, 10, 0, BARE)])
        self.assertEqual(article_index(law_text("某法", ["第一二三条 甲", "第十条 乙"])), {(10, 0): 2})

    def test_abbreviations(self):
        text = "《中华人民共和国民法典》（以下简称民法典）、《某解释（一）》（以下简称《解释》）"
        self.assertEqual(abbreviations(text), {"民法典": "中华人民共和国民法典", "解释": "某解释（一）"})


class ResolverTest(unittest.TestCase):

    def setUp(self):
        self.texts = {}
        self.laws = []

    def add(self, name, body, level="法律", date=None, code="", order=0):
        law = LawRef(len(self.laws), name, level, date, date, code, order)
        self.laws.append(law)
        self.texts[law.id] = law_text(name, body)
        return law

    def resolve(self, law):
        resolver = Resolver(self.laws, lambda ref: self.texts.get(ref.id))
        found = [(c.line, c.seq, c.target_id, c.article, c.approx) for c in resolver.resolve(law, self.texts[law.id])]
        return found, resolver

    def test_self_and_bare(self):
        law = self.add("某法", ["第一条 甲", "第二条 违反本法第一条、第九条的，依照第一条处理。本法第二条另有规定的除外。"])
        found, resolver = self.resolve(law)
        # 第九条不存在；提到自己这一条的不链接
        self.assertEqual(found, [(2, 1, None, 1, False), (2, 3, None, 1, False)])
        self.assertEqual(sum(resolver.dropped.values()), 1)

    def test_version_at_source_date(self):
        old = self.add("公司法", ["第一条 甲", "第二条 乙"], date="2005-10-27")
        new = self.add("公司法", ["第一条 甲"], date="2023-12-29")
        source = self.add("某解释", ["第一条 依照公司法第二条、《中华人民共和国公司法》第一条"], "司法解释", "2010-01-01")
        self.assertEqual(self.resolve(source)[0], [(1, 1, old.id, 2, False), (1, 2, old.id, 1, False)])
        # 之后的解释指向新版本，新版本没有第二条
        late = self.add("另一解释", ["第一条 依照公司法第二条、第一条"], "司法解释", "2024-07-01")
        self.assertEqual(self.resolve(late)[0], [(1, 2, new.id, 1, False)])

    def test_approx_when_only_later_version(self):
        target = self.add("商标法", ["第一条 甲"], date="2019-04-23")
        source = self.add("某规定", ["第一条 依照商标法第一条"], "司法解释", "2009-05-01")
        self.assertEqual(self.resolve(source)[0], [(1, 1, target.id, 1, True)])

    def test_code_parts(self):
        general = self.add("民法典 总则", ["第一条 甲", "第二条 依照本法第五百条"], code="民法典", order=1)
        contract = self.add("民法典 合同编", ["第五百条 乙，适用本编第五百零一条", "第五百零一条 丙"], code="民法典", order=2)
        source = self.add("某解释", ["一、民法典第五百条和《民法典》第一条"], "司法解释", "2021-01-01")
        self.assertEqual(self.resolve(general)[0], [(2, 1, contract.id, 500, False)])
        self.assertEqual(self.resolve(contract)[0], [(1, 1, None, 501, False)])
        self.assertEqual(self.resolve(source)[0], [(1, 0, contract.id, 500, False), (1, 1, general.id, 1, False)])

    def test_unknown_and_old_names_are_dropped(self):
        self.add("刑法", ["第一条 甲"], date="1997-03-14")
        self.add("登记管理条例", ["第一条 甲"], "行政法规", "2000-01-01")
        source = self.add("某解释", [
            "一、原刑法第一条、1979年刑法第一条、《某某法》第一条、该法第一条、第一条",
            "二、企业法人登记管理条例第一条，依照登记管理条例第一条，构成刑法第一条",
        ], "司法解释", "2000-01-01")
        found, resolver = self.resolve(source)
        self.assertEqual([(line, seq, article) for line, seq, _, article, _ in found], [(2, 1, 1), (2, 2, 1)])
        self.assertEqual(resolver.unknown_names, {"某某法": 1})

    def test_abbreviation_and_bare_levels(self):
        target = self.add("最高人民法院关于适用《民法典》有关担保制度的解释", ["第一条 甲"], "司法解释", "2021-01-01")
        source = self.add("某规定", [
            "第一条 《最高人民法院关于适用〈中华人民共和国民法典〉有关担保制度的解释》（以下简称《担保解释》）",
            "第二条 依照《担保解释》第一条、担保解释第一条",
        ], "部门规章", "2022-01-01")
        self.assertEqual(self.resolve(source)[0], [(2, 1, target.id, 1, False), (2, 2, target.id, 1, False)])

    def test_amendments_are_skipped(self):
        self.add("刑法", ["第一条 甲"], date="1997-03-14")
        for name in ("刑法修正案（九）", "国务院关于修改部分行政法规的决定"):
            self.assertEqual(self.resolve(self.add(name, ["一、将刑法第一条修改为"], date="2015-08-29"))[0], [])


class UpdateCitationsTest(unittest.TestCase):

    def test_update_writes_citations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "经济法").mkdir()
            (root / "司法解释").mkdir()
            (root / "经济法" / "某法(2020-01-01).md").write_text(
                law_text("某法", ["第一条 甲", "第二条 依照本法第一条"]), encoding="utf-8")
            (root / "司法解释" / "关于适用《某法》的解释(2021-01-01).md").write_text(
                law_text("关于适用《某法》的解释", ["第一条 某法第二条所称"]), encoding="utf-8")
            with Database(root / "db.sqlite3") as db:
                count = update(db)
                ids = {law.name: law.id for law in Law.select()}
                rows = {(r.source_id, r.line, r.seq, r.target_id, r.article, r.approx) for r in Citation.select()}
            self.assertEqual(count["citations"], 2)
            self.assertEqual(rows, {
                (ids["某法"], 2, 1, None, 1, 0),
                (ids["关于适用《某法》的解释"], 1, 1, ids["某法"], 2, 0),
            })


if __name__ == "__main__":
    unittest.main()
