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
