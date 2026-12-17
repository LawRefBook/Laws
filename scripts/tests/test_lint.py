"""`make test` 运行全部测试。"""
import unittest
from pathlib import Path

from lawref.lint import fix_text, lint_text


def doc(*header, body="第一条 内容"):
    return "\n\n".join(["# 某条例", *header, "<!-- INFO END -->", body]) + "\n"


class FixTextTest(unittest.TestCase):

    def assertFixed(self, before, after):
        fixed = fix_text(before)
        self.assertEqual(fixed, after)
        self.assertEqual([p for p in lint_text(Path("某条例.md"), fixed) if p.error], [])
        self.assertEqual(fix_text(fixed), fixed)  # 再修一次不变

    def test_dangling_and_trailing_paren(self):
        self.assertFixed(
            doc("2000年1月1日 某会议通过　", "2010年1月1日 某会议第一次修正  根据", "2020年1月1日 某会议第二次修正）"),
            doc("2000年1月1日 某会议通过", "2010年1月1日 某会议第一次修正", "2020年1月1日 某会议第二次修正"))

    def test_leading_paren(self):
        self.assertFixed(doc("（2000年1月1日 某会议通过", "2010年1月1日 某会议修正）"),
                         doc("2000年1月1日 某会议通过", "2010年1月1日 某会议修正"))

    def test_balanced_paren_kept(self):
        line = "1994年5月12日 某会议《关于修改（某条例）的决定》修正"
        self.assertEqual(fix_text(doc(line)), doc(line))

    def test_merged_header_split(self):
        self.assertFixed(
            doc("2012年7月27日 某会议《某决定》第四次修正  2022年12月2日某会议修订）"),
            doc("2012年7月27日 某会议《某决定》第四次修正", "2022年12月2日 某会议修订"))
        self.assertFixed(doc("1988年7月1日 某会议通过根据1994年5月12日某会议修正"),
                         doc("1988年7月1日 某会议通过", "1994年5月12日 某会议修正"))

    def test_date_inside_text_not_split(self):
        line = "2000年1月1日 某会议通过 自2000年3月1日起施行"
        self.assertEqual(fix_text(doc(line)), doc(line))

    def test_space_after_date(self):
        self.assertFixed(doc("2010年12月23日北京市某会议修正"), doc("2010年12月23日 北京市某会议修正"))

    def test_invisible_chars_removed_but_not_replacement_char(self):
        self.assertEqual(fix_text(doc("2000年1月1日 通过", body="第一条​ 内容﻿")),
                         doc("2000年1月1日 通过", body="第一条 内容"))
        text = doc("2000年1月1日 通过", body="第一条 内容�")
        self.assertEqual(fix_text(text), text)

    def test_private_use_chars(self):
        self.assertEqual(fix_text(doc("2000年1月1日 通过", body="（GB9959\ue0102-2001）不低于1\ue0104米。\ue004\n\n第二条 \ue5f9内容\n\n\uf0b7保障")),
                         doc("2000年1月1日 通过", body="（GB9959.2-2001）不低于1.4米。\n\n第二条 内容\n\n保障"))
        # 夹在两个字中间的可能是生僻字，不动
        text = doc("2000年1月1日 通过", body="第一条 张\ue123三")
        self.assertEqual(fix_text(text), text)

    def test_body_untouched(self):
        text = doc("2000年1月1日 通过", body="第一条 依照本条例，根据")
        self.assertEqual(fix_text(text), text)


def table(*rows):
    return "\n".join(["<!-- TABLE -->", rows[0], "|-----|-----|", *rows[1:], "<!-- TABLE END -->"])


class TableTest(unittest.TestCase):

    def rules(self, body):
        return {p.rule: p.error for p in lint_text(Path("某条例.md"), doc("2000年1月1日 通过", body=body))}

    def fixed(self, body):
        return fix_text(doc("2000年1月1日 通过", body=body))

    def test_empty_table_removed(self):
        body = "第一条 内容\n\n<!-- TABLE -->\n| |\n|-----|\n<!-- TABLE END -->"
        self.assertTrue(self.rules(body)["table-empty"])
        self.assertEqual(self.fixed(body), doc("2000年1月1日 通过", body="第一条 内容"))

    def test_flattened_nested_table(self):
        # 外层格子的全部文字 + 内层的每一格挤在第一行；外层自己的文字放到表格前后
        body = "第一条 内容\n\n" + table(
            "| 附表 名称 学名 黑麦 Secale cereale L. 注：按学名排序 |名称 |学名 |黑麦 |Secale cereale L. |",
            "| 名称 |学名 |", "| 黑麦 |Secale cereale L. |")
        self.assertTrue(self.rules(body)["table-nested"])
        want = "第一条 内容\n\n附表\n\n<!-- TABLE -->\n| 名称 |学名 |\n|-----|-----|\n| 黑麦 |Secale cereale L. |\n<!-- TABLE END -->\n\n注：按学名排序"
        self.assertEqual(self.fixed(body), doc("2000年1月1日 通过", body=want))
        self.assertNotIn("table-nested", self.rules(want))

    def test_colspan_duplicate_is_not_nested(self):
        body = table("| 办公场所 |办公场所 | | |", "| 通讯地址 | | | |")
        self.assertNotIn("table-nested", self.rules(body))

    def test_full_row_merged(self):
        body = table("| 序号 |科目 |", "| （一）资产类 | （一）资产类 |", "| 1 |存款 |", "| | |")
        # 空行是表单的填写栏，保留
        self.assertEqual(self.fixed(body), doc("2000年1月1日 通过", body=table("| 序号 |科目 |", "| （一）资产类  |", "| 1 |存款 |", "| | |")))

    def test_ragged_is_warning(self):
        rules = self.rules(table("| 甲 |乙 |丙 |", "| 一、分类 |", "| 1 |2 |"))
        self.assertFalse(rules["table-ragged"])


class SectionLevelTest(unittest.TestCase):

    def test_inverted_sections_fixed(self):
        body = "### 第一章 总则\n\n第一条 内容\n\n### 第二章 办理\n\n## 第一节 一般规定\n\n第二条 内容"
        rules = {p.rule for p in lint_text(Path("某条例.md"), doc("2000年1月1日 通过", body=body)) if p.error}
        self.assertIn("section-above-chapter", rules)
        want = "## 第一章 总则\n\n第一条 内容\n\n## 第二章 办理\n\n### 第一节 一般规定\n\n第二条 内容"
        self.assertEqual(fix_text(doc("2000年1月1日 通过", body=body)), doc("2000年1月1日 通过", body=want))

    def test_normal_levels_untouched(self):
        # 合同法：总则、分则下面是章
        body = "## 总则\n\n### 第一章 一般规定\n\n#### 第一节 内容\n\n第一条 内容\n\n## 第一编 某编\n\n### 第二章 某章\n\n第二条 内容"
        text = doc("2000年1月1日 通过", body=body)
        self.assertNotIn("section-above-chapter", {p.rule for p in lint_text(Path("某条例.md"), text)})
        self.assertEqual(fix_text(text), text)


if __name__ == "__main__":
    unittest.main()


class DuplicateHeadingTest(unittest.TestCase):

    def rules(self, body):
        return [p.rule for p in lint_text(Path("某条例.md"), doc(body=body))]

    def test_same_section_under_different_chapters(self):
        body = "\n\n".join(["## 第一章 总则", "### 第一节 一般规定", "第一条 内容",
                            "## 第二章 运行", "### 第一节 一般规定", "第二条 内容"])
        self.assertNotIn("duplicate-heading", self.rules(body))

    def test_toc_leaked_into_body(self):
        toc = ["## 第一章 总则", "### 第一节 一般规定"]
        body = "\n\n".join([*toc, *toc, "第一条 内容"])
        self.assertIn("duplicate-heading", self.rules(body))


class StructureNotHeadingTest(unittest.TestCase):

    def rules(self, name, body):
        return [p.rule for p in lint_text(Path(name), doc(body=body))]

    def test_plain_chapter_in_law(self):
        self.assertIn("structure-not-heading", self.rules("某条例(2000-01-01).md", "第五章 附则\n\n第一条 内容"))

    def test_republished_text_in_amending_decision(self):
        name = "某部关于修改《某办法》的决定(2000-01-01).md"
        self.assertNotIn("structure-not-heading", self.rules(name, "第五章 附则\n\n第一条 内容"))


class FixArticlesTest(unittest.TestCase):

    def fixed_body(self, body, title="# 某条例"):
        text = "\n\n".join([title, "2000年1月1日 某会议通过", "<!-- INFO END -->", body])
        return fix_text(text).split("<!-- INFO END -->\n\n", 1)[1]

    def test_split_merged_article(self):
        self.assertEqual(self.fixed_body("第一条 甲。 第二条 乙；第三条 丙。\n"),
                         "第一条 甲。\n\n第二条 乙；\n\n第三条 丙。\n")

    def test_reference_not_split(self):
        body = "第一条 甲。第二条规定的除外。 第五条 乙。\n"
        self.assertEqual(self.fixed_body(body), body)

    def test_quoted_article_not_split(self):
        body = "第一条 将其修改为：“甲。 第二条 乙。”\n"
        self.assertEqual(self.fixed_body(body), body)

    def test_amending_decision_untouched(self):
        body = "一、将第一条修改为：甲。 第二条 乙。\n"
        self.assertEqual(self.fixed_body(body, "# 某会关于修改《某条例》的决定"), body)

    def test_spaced_and_bare_numbers(self):
        self.assertEqual(self.fixed_body("第一条 甲。\n\n第 二 条 乙。\n\n三条 丙。\n"),
                         "第一条 甲。\n\n第二条 乙。\n\n第三条 丙。\n")

    def test_unnumbered_first_article(self):
        self.assertEqual(self.fixed_body("为了某目的，制定本条例。\n\n第二条 乙。\n"),
                         "第一条 为了某目的，制定本条例。\n\n第二条 乙。\n")


class FixHeaderEntriesTest(unittest.TestCase):

    def header(self, *entries, body="第一条 内容", name="某条例(2000-01-01).md"):
        text = doc(*entries, body=body)
        fixed = fix_text(text, Path(name))
        return [x for x in fixed.split("<!-- INFO END -->")[0].split("\n")[1:] if x]

    def test_join_broken_line(self):
        self.assertEqual(self.header("2000年1月1日 某会议《关于修改〈甲", "〉的决定》修正", name="x.md"),
                         ["2000年1月1日 某会议《关于修改〈甲〉的决定》修正"])

    def test_complete_lines_not_joined(self):
        self.assertEqual(self.header("1990年1月1日 某会议通过", "某省会议批准", name="x.md"),
                         ["1990年1月1日 某会议通过", "某省会议批准"])

    def test_zero_padded_date(self):
        self.assertEqual(self.header("2000年01月01日 某会议通过"), ["2000年1月1日 某会议通过"])

    def test_publish_day(self):
        self.assertEqual(self.header("1999年3月1日 国务院发布", "发布之日施行", name="x.md"),
                         ["1999年3月1日 国务院发布", "1999年3月1日 施行"])

    def test_in_force_line_from_body(self):
        self.assertEqual(self.header("1999年12月1日 某会议通过", body="第一条 本条例自2000年1月1日起施行。"),
                         ["1999年12月1日 某会议通过", "2000年1月1日 施行"])

    def test_no_in_force_line_before_later_amendment(self):
        entries = ["1999年12月1日 某会议通过", "2010年1月1日 某会议修正"]
        self.assertEqual(self.header(*entries, body="第一条 本条例自2000年1月1日起施行。"), entries)
