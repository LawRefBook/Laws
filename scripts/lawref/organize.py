"""把抓取到 __cache__/out/ 的法规整理进仓库：定目录、按头部信息判断版本去重、lint，已有的文件不覆盖。"""
import difflib
import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from lawref import lint
from lawref.dates import SPACED_DATE_RE, iso_of
from lawref.document import body_of, canonical_filename, header_lines, law_filename, split_filename
from lawref.paths import CACHE_DIR, DIFF_DIR, OUT_DIR, ROOT
from lawref.repo import is_manual_law, law_files
from lawref.text import title_key

# 报告的各部分，按这个顺序列出
SECTIONS = ("新增", "相同", "已收录", "有变化", "疑似已收录", "lint 未通过", "无法确定目录", "跳过")
Report = dict[str, list[str]]


# 头部信息里表示新版本的事件。「通过」「公布」「批准」「施行」是同一版本的不同环节，各来源记的日期不一样
_REVISION = re.compile(r"修正|修订|修改")
# 书名号里的「关于修改……的决定」不算
_QUOTED = re.compile(r"《[^》]*》")
_DATE = re.compile(SPACED_DATE_RE)
# 文件名日期比头部最晚的日期还晚这么多天，就当头部漏了一次修改，文件名日期是那次修改。
# 通过、批准到公布一般在两三个月内；仓库里有些头部只写到公布，文件名却是之后的修订日
MISSING_REVISION_GAP = 180
# 头部认定是同一版本时，两边文件名日期（通过日、公布日等）最多差这么多天，再远多半是有一边头部漏了修改
SAME_VERSION_GAP = 60

SAME, OLDER, NEWER, UNSURE = "同一版本", "旧版本", "新版本", "无法判断"


@dataclass(frozen=True)
class Version:
    """一个文件对应法规的哪个版本，由头部信息推断。"""
    path: Path
    date: str | None          # 文件名里的日期
    header: frozenset[str]    # 头部信息里的日期
    revision: str | None      # 最近一次修正、修订的日期；没有时是最初的版本

    @property
    def dates(self) -> frozenset[str]:
        return self.header | {self.date} if self.date else self.header


def law_version(path: Path) -> Version:
    header, revisions = set(), set()
    for line in header_lines(path.read_text(encoding="utf-8")):
        header |= {iso_of(m) for m in _DATE.finditer(line)}
        unquoted = _QUOTED.sub("", line)
        if _REVISION.search(unquoted):
            # 「2010年12月4日公布 根据2011年1月8日……修订」这样一行写了两件事，修订是后面那个
            dates = [iso_of(m) for m in _DATE.finditer(unquoted)] or [iso_of(m) for m in _DATE.finditer(line)]
            if dates:
                revisions.add(max(dates))
    filename_date = split_filename(path.name)[1]
    revision = max(revisions, default=None)
    if filename_date and header and _days(max(header), filename_date) > MISSING_REVISION_GAP:
        revision = filename_date
    return Version(path, filename_date, frozenset(header), revision)


def _precedes(a: Version, b: Version) -> bool:
    """能证明 a 是比 b 更早的版本：b 有更晚的修改，而且 a 最近一次修改（没修改过时是 a 的日期）记在 b 的历史里，
    或者早得多，不会是同一次修改记成了通过日和公布日。"""
    if b.revision is None or not a.dates:
        return False
    if a.revision is None:
        # 施行日可能比 b 的第一次修改还晚，只看 b 的历史里有没有 a
        return bool(a.dates & b.dates) or _days(max(a.dates), b.revision) > MISSING_REVISION_GAP
    if a.revision >= b.revision:
        return False
    return a.revision in b.dates or _days(a.revision, b.revision) > MISSING_REVISION_GAP


def _days(a: str, b: str) -> int:
    """a 到 b 的天数。"""
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def compare_versions(new: Version, old: Version) -> str:
    """new 相对仓库里同名的 old 是哪个版本：SAME、OLDER、NEWER，头部对不上时 UNSURE。"""
    if new.dates and old.dates and not new.dates & old.dates:
        # 日期毫不沾边、前后又隔得远：同名的另一部法规，比如废止后重新制定的
        if _days(max(old.dates), min(new.dates)) > MISSING_REVISION_GAP:
            return NEWER
        if _days(max(new.dates), min(old.dates)) > MISSING_REVISION_GAP:
            return OLDER
    if new.revision == old.revision:
        if new.date and old.date and abs(_days(new.date, old.date)) > SAME_VERSION_GAP:
            return UNSURE
        return SAME
    if _precedes(new, old):
        return OLDER
    if _precedes(old, new):
        return NEWER
    return UNSURE


def _body_lines(path: Path) -> list[str]:
    return [line.strip() for line in body_of(path.read_text(encoding="utf-8")).splitlines() if line.strip()]


def _write_diff(old: Path, new: Path, rel: Path) -> Path:
    diff_file = DIFF_DIR / rel.with_suffix(".diff")
    diff_file.parent.mkdir(parents=True, exist_ok=True)
    diff_file.write_text("".join(difflib.unified_diff(
        old.read_text(encoding="utf-8").splitlines(True), new.read_text(encoding="utf-8").splitlines(True),
        f"仓库/{old.relative_to(ROOT)}", f"抓取/{rel}")), encoding="utf-8")
    return diff_file


def organize_target(rel: Path, folders: dict[str, set[Path]]) -> tuple[Path | None, str]:
    """out/ 里的文件应该放到仓库哪里。返回 (目标路径, 无法确定时的原因)。"""
    top = rel.parts[0]
    name = canonical_filename(rel.name)
    if top.endswith("地方法规"):
        return ROOT / "DLC" / rel.parent / name, ""
    if top == "部门规章":
        return ROOT / rel.parent / name, ""
    candidates = folders.get(title_key(split_filename(name)[0]), set())
    if len(candidates) == 1:
        return ROOT / next(iter(candidates)) / name, ""
    if len(candidates) > 1:
        return None, "同名法规在多个目录：" + "、".join(sorted(map(str, candidates)))
    if top in ("行政法规", "司法解释"):
        return ROOT / top / name, ""
    return None, "新法规，需要手动选择目录"


def existing_spelling(target: Path, existing: list[Path]) -> Path | None:
    """仓库里同一部法规的名称写法和 target 不一样时（括号全角半角、空白），改用仓库里的写法，
    数据库按名称把各个版本连成修订链。写法一样或仓库里没有时返回 None。"""
    name, date = split_filename(target.name)
    spellings = [split_filename(f.name)[0] for f in existing]
    if not spellings or name in spellings:
        return None
    spelling = max(set(spellings), key=lambda s: (spellings.count(s), s))
    return target.with_name(law_filename(spelling, date))


def _retitled(text: str, spelling: str) -> str:
    """第一行 # 标题里的括号改成和仓库里的名称 spelling 一样的全角或半角。

    标题保留「中华人民共和国」等文件名里省掉的部分，所以只改括号，不整个换掉。
    """
    first, sep, rest = text.partition("\n")
    if not first.startswith("# "):
        return text
    if "(" in spelling and "（" not in spelling:
        first = first.replace("（", "(").replace("）", ")")
    elif "（" in spelling and "(" not in spelling:
        first = first.replace("(", "（").replace(")", "）")
    return f"{first}{sep}{rest}"


def organize(apply: bool = False, force: bool = False) -> tuple[Report, int]:
    """列出 out/ 里每个文件的去向，apply 时移入仓库。返回 (报告, 移入的部数)。

    同名法规已有文件时按头部信息判断版本：旧版本、新版本照常移入；同一版本的正文相同就丢掉，
    不同就和同名文件一样写 diff 到 __cache__/diff/，不覆盖；头部对不上判断不了的列为疑似已收录。
    force 时疑似已收录、lint 有 error 的也移入。
    """
    # 按 title_key 找同名法规：「董事(理事)」和「董事（理事）」是同一部
    folders: dict[str, set[Path]] = {}
    for f in law_files():
        folders.setdefault(title_key(split_filename(f.name)[0]), set()).add(f.parent.relative_to(ROOT))
    paths: dict[str, list[Path]] = {}
    for f in law_files(include_dlc=True):
        paths.setdefault(title_key(split_filename(f.name)[0]), []).append(f)
    versions: dict[str, list[Version]] = {}

    def existing_versions(key: str) -> list[Version]:
        if key not in versions:
            versions[key] = [law_version(f) for f in paths.get(key, [])]
        return versions[key]

    report: Report = {k: [] for k in SECTIONS}
    moved = 0
    for f in sorted(OUT_DIR.rglob("*.md")):
        rel = f.relative_to(OUT_DIR)
        if is_manual_law(split_filename(rel.name)[0]):
            report["跳过"].append(f"{rel}：刑法、民法典在仓库里手动维护")
            continue
        target, reason = organize_target(rel, folders)
        if target is None:
            report["无法确定目录"].append(f"{rel}：{reason}")
            continue
        key = title_key(split_filename(target.name)[0])
        renamed = existing_spelling(target, paths.get(key, []))
        target = renamed or target
        shown = target.relative_to(ROOT)

        if target.exists():
            if target.read_text(encoding="utf-8").strip() == f.read_text(encoding="utf-8").strip():
                report["相同"].append(str(shown))
                if apply:
                    f.unlink()
                continue
            diff_file = _write_diff(target, f, rel)
            report["有变化"].append(f"{shown}（diff：{diff_file.relative_to(CACHE_DIR.parent)}）")
            continue

        new = law_version(f)
        compared = [(compare_versions(new, old), old) for old in existing_versions(key)]
        if same := next((old for result, old in compared if result == SAME), None):
            old_shown = same.path.relative_to(ROOT)
            if _body_lines(same.path) == _body_lines(f):
                report["已收录"].append(f"{rel}：与 {old_shown} 是同一版本，正文相同")
                if apply:
                    f.unlink()
            else:
                diff_file = _write_diff(same.path, f, rel)
                report["有变化"].append(
                    f"{rel}：与 {old_shown} 是同一版本（diff：{diff_file.relative_to(CACHE_DIR.parent)}）")
            continue
        unsure = [old.path.relative_to(ROOT) for result, old in compared if result == UNSURE]
        if unsure and not force:
            report["疑似已收录"].append(
                f"{rel}：头部判断不出与 {'、'.join(map(str, unsure))} 是否同一版本，确认后加 --force")
            continue

        errors = [p for p in lint.lint_file(f) if p.error]
        if errors and not force:
            report["lint 未通过"].append(f"{rel}：" + "；".join(f"{p.line} 行 {p.rule}" for p in errors[:3]))
            continue
        older = any(result == OLDER for result, _ in compared)
        notes = [*(["旧版本"] if older else []), *([f"沿用仓库里的名称，原名 {rel.name}"] if renamed else [])]
        report["新增"].append(f"{shown}（{'，'.join(notes)}）" if notes else str(shown))
        # out/ 里同一部法规的其他文件也要和它比
        versions[key].append(replace(new, path=target if apply else f))
        paths.setdefault(key, []).append(target if apply else f)
        if apply:
            target.parent.mkdir(parents=True, exist_ok=True)
            if renamed:
                target.write_text(_retitled(f.read_text(encoding="utf-8"), split_filename(target.name)[0]),
                                  encoding="utf-8")
                f.unlink()
            else:
                f.rename(target)
            moved += 1
    return report, moved
