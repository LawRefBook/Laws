import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lawref import organize as organize_module
from lawref.organize import NEWER, OLDER, SAME, UNSURE, compare_versions, law_version, organize


class CompareVersionsTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def version(self, filename, *header):
        path = self.dir / filename
        path.write_text("# 某条例\n\n" + "\n\n".join(header) + "\n\n<!-- INFO END -->\n\n第一条 内容。\n",
                        encoding="utf-8")
        return law_version(path)

    def assertCompare(self, new, old, expected):
        self.assertEqual(compare_versions(new, old), expected)
        reverse = {OLDER: NEWER, NEWER: OLDER}.get(expected, expected)
        self.assertEqual(compare_versions(old, new), reverse)

    def test_old_version_listed_in_history(self):
        # 新版本的头部列着旧版本的日期，以前会被当成已收录
        old = self.version("某条例(2011-07-19).md",
                           "1994年1月28日 国务院令第142号发布",
                           "2011年7月19日 《国务院关于修改〈某条例〉的决定》第三次修订")
        new = self.version("某条例(2018-12-18).md",
                           "1994年1月28日 国务院令第142号发布",
                           "2011年7月19日 《国务院关于修改〈某条例〉的决定》第三次修订",
                           "2018年12月18日 国务院令第707号第四次修订",
                           "2019年1月1日 施行")
        self.assertCompare(old, new, OLDER)

    def test_original_version(self):
        original = self.version("某条例(2000-07-24).md", "2000年7月24日 国务院令第288号公布", "2001年8月1日 零时施行")
        revised = self.version("某条例(2001-07-27).md",
                               "2000年7月24日 国务院令第288号公布",
                               "2001年7月27日 《国务院关于修改〈某条例〉的决定》修订")
        self.assertCompare(original, revised, OLDER)

    def test_same_version_named_by_different_dates(self):
        a = self.version("某条例(1989-06-16).md", "1989年5月5日 国务院常务会议通过", "1989年6月17日 国务院令第37号发布")
        b = self.version("某条例(1989-06-17).md", "1989年5月5日 国务院常务会议通过",
                         "1989年6月17日 国务院令第37号发布 自发布之日施行")
        self.assertCompare(a, b, SAME)

    def test_same_revision_numbered_differently(self):
        a = self.version("某条例(2019-03-02).md", "2011年7月26日 国务院令第601号公布",
                         "2019年3月2日 《国务院关于修改部分行政法规的决定》修订")
        b = self.version("某条例(2019-03-02).md", "2011年7月26日 国务院令第601号公布",
                         "2019年3月2日 《国务院关于修改部分行政法规的决定》第一次修订")
        self.assertCompare(a, b, SAME)

    def test_header_missing_latest_revision(self):
        # 仓库文件名是修订日，头部只写到公布
        old = self.version("某条例(2014-11-24).md", "2014年11月24日 国务院令第656号公布", "2015年3月1日 施行")
        repo = self.version("某条例(2019-03-24).md", "2014年11月24日 国务院令第656号公布")
        self.assertCompare(old, repo, OLDER)

    def test_revision_recorded_as_passed_and_published(self):
        old = self.version("某条例(2008-05-25).md", "1997年12月19日 国务院令第238号发布",
                           "2007年12月19日 国务院第201次常务会议修订通过")
        new = self.version("某条例(2021-06-25).md", "1997年12月19日 国务院令第238号公布",
                           "2008年5月25日 国务院令第525号第一次修订",
                           "2021年6月25日 国务院令第742号第四次修订")
        self.assertCompare(old, new, OLDER)

    def test_two_revisions_in_one_year(self):
        old = self.version("某条例(2013-07-18).md", "2009年9月9日 国务院令第561号公布",
                           "2013年7月18日 《国务院关于废止和修改部分行政法规的决定》第一次修订")
        new = self.version("某条例(2013-12-07).md", "2009年9月9日 国务院令第561号公布",
                           "2013年7月18日 《国务院关于废止和修改部分行政法规的决定》第一次修订",
                           "2013年12月7日 《国务院关于修改部分行政法规的决定》第二次修订")
        self.assertCompare(old, new, OLDER)

    def test_reenacted(self):
        repealed = self.version("某条例(1997-01-02).md", "1997年1月2日 国务院令第210号公布")
        reenacted = self.version("某条例(2011-03-19).md", "2001年12月25日 国务院令第343号公布",
                                 "2011年3月19日 《国务院关于修改〈某条例〉的决定》第一次修订")
        self.assertCompare(reenacted, repealed, NEWER)

    def test_unsure_when_filename_far_from_header(self):
        # 头部一样，文件名却差了五个月：可能仓库头部漏了一次修订
        a = self.version("某条例(2017-10-07).md", "1988年6月10日 国务院令第3号发布",
                         "2017年10月7日 《国务院关于修改部分行政法规的决定》第三次修订")
        b = self.version("某条例(2018-03-19).md", "1988年6月10日 国务院令第3号发布",
                         "2017年10月7日 《国务院关于修改部分行政法规的决定》第三次修订")
        self.assertCompare(a, b, UNSURE)


if __name__ == "__main__":
    unittest.main()


class OrganizeTest(unittest.TestCase):
    """organize 整体：按 title_key 找仓库里的同名法规。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.repo, self.out = root / "repo", root / "out"
        for name, value in [("ROOT", self.repo), ("OUT_DIR", self.out), ("CACHE_DIR", root),
                            ("DIFF_DIR", root / "diff")]:
            patcher = mock.patch.object(organize_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(organize_module, "law_files",
                                    lambda include_dlc=False: sorted(self.repo.rglob("*.md")))
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, base: Path, rel: str, title: str, *header: str, body: str = "第一条 内容。"):
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {title}\n\n" + "\n\n".join(header) + f"\n\n<!-- INFO END -->\n\n{body}\n", encoding="utf-8")
        return path

    def test_same_version_with_other_brackets(self):
        self.write(self.repo, "部门规章/某局/某董事(理事)管理办法(2025-04-22).md", "某董事(理事)管理办法",
                   "2025年4月22日 某局令2025年第1号公布")
        new = self.write(self.out, "部门规章/某局/某董事（理事）管理办法(2025-04-22).md", "某董事（理事）管理办法",
                         "2025年3月31日 经某局局务会议审议通过", "2025年4月22日 某局令2025年第1号公布")
        report, moved = organize(apply=True)
        # 按仓库的写法找到了同名同日期的文件，头部不一样，写 diff，不覆盖也不新增
        self.assertEqual((report["新增"], moved), ([], 0))
        self.assertEqual(len(report["有变化"]), 1, report)
        self.assertTrue(report["有变化"][0].startswith("部门规章/某局/某董事(理事)管理办法(2025-04-22).md（diff："))
        self.assertTrue(new.exists())
        self.assertEqual(len(list(self.repo.rglob("*.md"))), 1)

    def test_same_version_same_body(self):
        self.write(self.repo, "部门规章/某局/某董事(理事)管理办法(2025-04-22).md", "某董事(理事)管理办法",
                   "2025年4月22日 某局令2025年第1号公布")
        new = self.write(self.out, "部门规章/某局/某董事（理事）管理办法(2025-05-01).md", "某董事（理事）管理办法",
                         "2025年4月22日 某局令2025年第1号公布")
        report, moved = organize(apply=True)
        self.assertEqual((report["新增"], moved), ([], 0))
        self.assertEqual(len(report["已收录"]), 1, report)
        self.assertFalse(new.exists())

    def test_new_version_keeps_repo_spelling(self):
        self.write(self.repo, "部门规章/某局/某董事(理事)管理办法(2013-11-18).md", "某董事(理事)管理办法",
                   "2013年11月18日 某局令2013年第3号公布", body="第一条 旧的。")
        self.write(self.out, "部门规章/某局/某董事（理事）管理办法(2025-04-22).md", "中华人民共和国某董事（理事）管理办法",
                   "2025年4月22日 某局令2025年第1号公布", body="第一条 新的。")
        report, moved = organize(apply=True)
        self.assertEqual(moved, 1)
        self.assertEqual(report["新增"], ["部门规章/某局/某董事(理事)管理办法(2025-04-22).md"
                                          "（沿用仓库里的名称，原名 某董事（理事）管理办法(2025-04-22).md）"])
        moved_file = self.repo / "部门规章/某局/某董事(理事)管理办法(2025-04-22).md"
        # 标题只改括号，「中华人民共和国」留着
        self.assertTrue(moved_file.read_text(encoding="utf-8").startswith("# 中华人民共和国某董事(理事)管理办法\n"))
        self.assertFalse((self.repo / "部门规章/某局/某董事（理事）管理办法(2025-04-22).md").exists())
        self.assertEqual(list(self.out.rglob("*.md")), [])

    def test_unrelated_law_unchanged(self):
        new = self.write(self.out, "部门规章/某局/另一办法(2025-01-01).md", "另一办法", "2025年1月1日 某局令第2号公布")
        report, moved = organize(apply=False)
        self.assertEqual((report["新增"], moved), (["部门规章/某局/另一办法(2025-01-01).md"], 0))
        self.assertTrue(new.exists())
