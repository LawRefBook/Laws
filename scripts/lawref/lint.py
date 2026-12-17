"""检查法规 markdown 的格式，见 `laws lint --help`。

error 是会在 App 里直接显示出来的格式问题；warning 可能是原文本身如此，只报告。
"""
import difflib
import itertools
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from lawref.dates import to_cn
from lawref.document import INFO_END, MAX_FILENAME_BYTES, split_stem
from lawref.numerals import cn_to_int
from lawref.parse.table import TABLE_END, TABLE_START
from lawref.paths import ROOT
from lawref.repo import law_files, pack_files
from lawref.text import fix_private_use, norm

CN = "零〇一二三四五六七八九十百千"
ARTICLE = re.compile(rf"^第([{CN}]+)条(?:之[{CN}]+)?(?:\s|$)")
STRUCTURE = re.compile(rf"^第[{CN}0-9]+(?:编|分编|章|节)")
DATE = re.compile(r"^\d{4}年\d{1,2}月\d{1,2}日 \S")
BAD_CHAR = re.compile("[\ufffd\ufeff\u200b\u200c\u200d\u2060\xad\x00-\x08\x0b\x0c\x0e-\x1f]")
PUA = re.compile("[\ue000-\uf8ff]")
HTML = re.compile(r"<(?!!--)/?[a-zA-Z][^>]*>|&(nbsp|amp|lt|gt|quot|#\d+);")


@dataclass
class Problem:
    file: Path
    line: int
    rule: str
    text: str
    error: bool

    def __str__(self) -> str:
        level = "error" if self.error else "warning"
        try:
            name = self.file.relative_to(ROOT)
        except ValueError:
            name = self.file
        return f"{name}:{self.line}: {level} {self.rule}: {self.text[:80]}"


def lint_text(path: Path, text: str) -> list[Problem]:
    problems: list[Problem] = []

    def add(line: int, rule: str, content: str = "", error: bool = True):
        problems.append(Problem(path, line, rule, content, error))

    if len(path.name.encode()) > MAX_FILENAME_BYTES:
        add(1, "filename-too-long", f"{len(path.name.encode())} 字节")

    lines = text.split("\n")
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is None:
        add(1, "empty-file")
        return problems
    if not lines[first].startswith("# "):
        add(first + 1, "no-title", lines[first])
    info = next((i for i, line in enumerate(lines) if line.strip().startswith(INFO_END)), None)
    if info is None:
        add(1, "no-info-end")
        return problems

    # 头部：每行「日期 事件」
    header = [(i, line.strip()) for i, line in enumerate(lines[first + 1:info], first + 2) if line.strip()]
    if not header:
        add(first + 1, "header-empty", error=False)
    for n, line in header:
        if line.startswith("#"):
            continue
        if line.count("）") + line.count(")") > line.count("（") + line.count("("):
            add(n, "header-unbalanced-paren", line)
        elif line.startswith(("（", "(")):
            add(n, "header-leading-paren", line)
        elif not DATE.match(line):
            # 司法解释的文号、案例的来源等也写在头部，只提示
            add(n, "header-not-date", line, error=False)
        if re.search(r"(根据|并经|[，,；;、])$", line):
            add(n, "header-dangling", line)

    date = split_stem(path.stem)[1]
    if date and header and not any(to_cn(date) in norm(line) for _, line in header):
        add(1, "filename-date-not-in-header", f"({date})", error=False)

    # 正文
    body = [(i, line) for i, line in enumerate(lines[info + 1:], info + 2) if line.strip()]
    if not body:
        add(info + 1, "empty-body")
    headings = []
    articles = []
    # 修改决定、修正案里的章节是引述或重新公布的条文，按惯例不做标题
    amending = bool(re.search(r"(修改|修正|废止).*决定|修正案", split_stem(path.stem)[0]))
    for n, raw in body:
        line = raw.strip()
        if BAD_CHAR.search(raw):
            add(n, "bad-char", repr(BAD_CHAR.search(raw).group(0)) + " " + line)
        if HTML.search(line):
            add(n, "html", line)
        if PUA.search(line):
            # 私用区字符可能是生僻字，也可能是乱码，只提示
            add(n, "private-use-char", repr(PUA.search(line).group(0)) + " " + line, error=False)
        if line.startswith("#"):
            title = line.lstrip("#").strip()
            if not re.match(r"^#+ ", line):
                add(n, "heading-no-space", line)
            if not title:
                add(n, "heading-empty", line)
            if re.fullmatch("目录", norm(title)):
                add(n, "toc", line)
            if line.startswith("# "):
                add(n, "title-in-body", line)
            headings.append((n, len(line) - len(line.lstrip("#")), norm(title)))
            continue
        if re.fullmatch("目录[：:]?", norm(line)):
            add(n, "toc", line)
        if re.fullmatch("序言", norm(line)):
            add(n, "preface-not-heading", line)
        if (not amending and STRUCTURE.match(norm(line)) and len(norm(line)) <= 30
                and not re.search("[，。；：]", line)):
            # 正文里也可能引述「第七节 监察委员会」这类章节名，只提示
            add(n, "structure-not-heading", line, error=False)
        a = ARTICLE.match(line)
        if a and "之" not in line.split()[0]:
            articles.append((n, cn_to_int(a.group(1)), line))

    for n, rule, content, error in lint_tables(lines):
        add(n, rule, content, error)
    for i in inverted_sections(lines):
        add(i + 1, "section-above-chapter", lines[i].strip())

    # 目录漏进正文：同一个标题出现两次，第一次后面紧跟的还是标题。
    # 比的是连同上级标题的整条路径：不同章下面各有「第一节 一般规定」不算重复
    seen = {}
    parents: list[tuple[int, str]] = []
    for n, level, title in headings:
        while parents and parents[-1][0] >= level:
            parents.pop()
        key = (*(t for _, t in parents), title)
        if key in seen:
            add(n, "duplicate-heading", title, error=False)
        seen.setdefault(key, n)
        parents.append((level, title))

    if len(articles) >= 3:
        if articles[0][1] != 1:
            add(articles[0][0], "article-not-from-1", articles[0][2], error=False)
        for (_, a, _), (n, b, line) in itertools.pairwise(articles):
            if b == a:
                add(n, "article-duplicate", line, error=False)
            elif b != a + 1:
                add(n, "article-gap", f"{a} -> {b}: {line}", error=False)
    return problems


# ---------- 表格 ----------

# 「|-----|-----|」，全是空格的「| | |」是表格里的空行（表单的填写栏），不算
TABLE_SEPARATOR = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+$")
# 超过这么多列手机上基本没法看，多半是嵌套表格被拆成了一行
WIDE_TABLE = 12


@dataclass
class Table:
    start: int  # <!-- TABLE --> 所在行，从 0 数
    end: int | None  # <!-- TABLE END --> 所在行，没有结束标记时为 None
    rows: list[tuple[int, list[str]]]  # 各行（不含分隔行）所在的行号和格子


def table_cells(line: str) -> list[str]:
    """和 App 一样按「|」拆格子：「| 甲  |乙  |」→ ["甲", "乙"]。"""
    line = line.strip()
    line = line[1:] if line.startswith("|") else line
    line = line[:-1] if line.endswith("|") else line
    return [cell.strip() for cell in line.split("|")]


def find_tables(lines: list[str]) -> list[Table]:
    tables = []
    current = None
    for i, raw in enumerate(lines):
        line = raw.strip()
        if line.startswith(TABLE_START):
            if current:
                tables.append(current)
            current = Table(i, None, [])
        elif line.startswith(TABLE_END) and current:
            current.end = i
            tables.append(current)
            current = None
        elif current and line.startswith("|") and not TABLE_SEPARATOR.match(line):
            current.rows.append((i, table_cells(line)))
    if current:
        tables.append(current)
    return tables


def flattened_row(table: Table, index: int) -> tuple[str, str] | None:
    """以前网页里嵌套的表格会被拆进外层表格的一行：第一格是外层格子的全部文字，后面跟着内层的每一格，
    比别的行都长。是这样的行时，返回外层格子自己的文字（内层文字之前、之后的部分）。"""
    _, cells = table.rows[index]
    others = [len(c) for k, (_, c) in enumerate(table.rows) if k != index]
    inner = norm("".join(cells[1:]))
    outer = norm(cells[0])
    if len(cells) < 3 or not others or len(cells) <= max(others) or len(inner) < 4 or inner not in outer:
        return None
    # norm 去掉了空白，按保留的字找回原文里的位置
    kept = [i for i, ch in enumerate(cells[0]) if norm(ch)]
    a = outer.index(inner)
    b = a + len(inner)
    before = cells[0][:kept[a]].strip()
    after = cells[0][kept[b - 1] + 1:].strip()
    return before, after


def lint_tables(lines: list[str]) -> list[tuple[int, str, str, bool]]:
    """(行号, 规则, 内容, 是否 error)，行号从 1 数。"""
    problems = []
    for table in find_tables(lines):
        head = lines[table.start].strip()
        if table.end is None:
            problems.append((table.start + 1, "table-unclosed", head, True))
        if not any(any(c) for _, c in table.rows):
            problems.append((table.start + 1, "table-empty", head, True))
            continue
        for k, (n, _) in enumerate(table.rows):
            if flattened_row(table, k):
                problems.append((n + 1, "table-nested", lines[n].strip(), True))
        width = max(len(c) for _, c in table.rows)
        if width > WIDE_TABLE:
            problems.append((table.start + 1, "table-wide", f"{width} 列", False))
        # 只有一格的是整行合并（分类标题这类），App 显示成通栏
        ragged = [n for n, c in table.rows if len(c) not in (1, width)]
        if ragged:
            problems.append((ragged[0] + 1, "table-ragged", f"{len(ragged)} 行不是 {width} 列：{lines[ragged[0]].strip()}", False))
    return problems


def _row_line(cells: list[str]) -> str:
    return "| " + "".join(f"{cell}  |" for cell in cells)


def fix_tables(lines: list[str]) -> list[str]:
    """删掉空表格，拆开被并进一行的嵌套表格（外层格子自己的文字放到表格前后），整行相同的格子合成一格。"""
    replace: dict[int, list[str]] = {}
    for table in find_tables(lines):
        if table.end is None:
            continue
        if not any(any(c) for _, c in table.rows):
            for i in range(table.start, table.end + 1):
                replace[i] = []
            # 表格前后各有一个空行，删掉一个，不留下连续的空行
            if table.start > 0 and not lines[table.start - 1].strip():
                replace[table.start - 1] = []
            continue
        before, after = [], []
        dropped = set()
        for k, (n, _) in enumerate(table.rows):
            if (own := flattened_row(table, k)) is not None:
                dropped.add(n)
                before += [own[0], ""] if own[0] else []
                after += ["", own[1]] if own[1] else []
        rows = [(n, c) for n, c in table.rows if n not in dropped]
        if not rows:
            continue
        width = max(len(c) for _, c in rows)
        for n, cells in rows:
            if width > 1 and len(cells) == width and cells[0] and len(set(cells)) == 1:
                replace[n] = [_row_line(cells[:1])]
        if dropped:
            for i in range(table.start + 1, table.end):
                if TABLE_SEPARATOR.match(lines[i].strip()) or i in dropped:
                    replace[i] = []
            first = rows[0][0]
            replace[first] = [*replace.get(first, [lines[first]]), "|" + "-----|" * width]
            replace[table.start] = [*before, lines[table.start]]
            replace[table.end] = [lines[table.end], *after]
    if not replace:
        return lines
    ret = []
    for i, line in enumerate(lines):
        ret.extend(replace.get(i, [line]))
    return ret


# ---------- 章节级别 ----------

STRUCTURE_HEADING = re.compile(rf"^(#+) +第[{CN}0-9]+(编|分编|章|节)")


def inverted_sections(lines: list[str]) -> list[int]:
    """节的级别不低于所在的章（「### 第一章」下面是「## 第一节」）的行，从 0 数。

    以前的数据里有，App 的目录和正文标题会把节排到章的外面。"""
    ret = []
    chapter = None
    for i, line in enumerate(lines):
        m = STRUCTURE_HEADING.match(line)
        if not m:
            continue
        level, kind = len(m.group(1)), m.group(2)
        if kind in ("编", "分编"):
            chapter = None
        elif kind == "章":
            chapter = level
        elif chapter is not None and level <= chapter:
            ret.append(i)
    return ret


def fix_sections(lines: list[str]) -> list[str]:
    """没有编、分编的文件，章节级别颠倒时统一成「## 第X章」「### 第X节」。有编的文件层级复杂，留给人工处理。"""
    if not inverted_sections(lines):
        return lines
    kinds = [m.group(2) for line in lines if (m := STRUCTURE_HEADING.match(line))]
    if "编" in kinds or "分编" in kinds:
        return lines
    ret = []
    for line in lines:
        m = STRUCTURE_HEADING.match(line)
        if m and m.group(2) in ("章", "节"):
            line = ("## " if m.group(2) == "章" else "### ") + line[len(m.group(1)):].lstrip()
        ret.append(line)
    return ret


# ---------- 自动修复 ----------

# 能直接删掉的字符；� 是解码时丢失的原文，删了也找不回来，留给人工处理
REMOVABLE_CHAR = re.compile("[\ufeff\u200b\u200c\u200d\u2060\xad\x00-\x08\x0b\x0c\x0e-\x1f]")
DATE_ANYWHERE = r"\d{4}年\d{1,2}月\d{1,2}日"
# 两条头部挤在一行：「…第四次修正  2022年12月2日四川省…」，「根据」原本连着下一条
MERGED_HEADER = re.compile(rf"(?<=通过|修正|修订|批准|公布)[\s　]*(?:根据)?[\s　]*(?={DATE_ANYWHERE})")
DANGLING = re.compile(r"[\s　]*(?:根据|根|并经|[，,；;、])$")
CLOSE, OPEN = "）)", "（("


def _unbalanced(line: str) -> int:
    return sum(line.count(c) for c in CLOSE) - sum(line.count(c) for c in OPEN)


def fix_header_line(line: str) -> list[str]:
    """一行头部修成一行或几行。"""
    if line.lstrip().startswith("#"):
        return [line]
    ret = []
    parts = MERGED_HEADER.split(line)
    for part in parts:
        # 「2022年12月2日四川省…」补上日期后面的空格，「…日起施行」不算
        part = re.sub(rf"^([\s　]*{DATE_ANYWHERE})(?=[^\s　起])", r"\1 ", part)
        while True:
            fixed = part.strip(" \t　")
            fixed = DANGLING.sub("", fixed)
            # 原文整段头部包在括号里，按日期拆开后括号落在首行开头和末行结尾
            if _unbalanced(fixed) > 0 and fixed.endswith(tuple(CLOSE)):
                fixed = fixed[:-1]
            if _unbalanced(fixed) < 0 and fixed.startswith(tuple(OPEN)):
                fixed = fixed[1:]
            if fixed == part:
                break
            part = fixed
        if part:
            ret.append(part)
    return ret or [""]


HEADER_DATE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
# 头部一条的结尾：以这些词结束的行是完整的一条，后面不是断开的续行
HEADER_EVENT_END = re.compile(r"(通过|修正|修订|批准|公布|发布|颁布|施行|实施|废止|印发|决定|号)[）)]?$")
PUBLISH_DAY = re.compile(r"^自?(发布|公布)之日起?施行$")
AMENDING = re.compile(r"(修改|修正|废止).*决定|修正案")
QUOTES = ("“”", "「」", "《》", "（）")


def fix_header_entries(entries: list[str], path: Path | None, body: str) -> list[str]:
    """头部各条：接上断开的续行、去掉日期里补的 0、「发布之日施行」写成日期，
    文件名的日期是正文「自…起施行」的日期而头部没有时补一行「…施行」。"""
    out: list[str] = []
    for entry in entries:
        entry = HEADER_DATE.sub(lambda m: f"{m[1]}年{int(m[2])}月{int(m[3])}日", entry)
        prev = out[-1] if out else ""
        if (out and not HEADER_DATE.match(entry) and HEADER_DATE.match(prev)
                and not HEADER_EVENT_END.search(prev)):
            out[-1] = prev + entry
            continue
        if PUBLISH_DAY.match(entry) and (m := HEADER_DATE.match(prev)) and re.search("发布|公布", prev):
            entry = f"{m[0]} 施行"
        out.append(entry)
    date = split_stem(path.stem)[1] if path else None
    if date and out and not any(re.search(r"\s施行$", e) for e in out):
        cn = to_cn(date)
        dates = [d for e in out if (m := HEADER_DATE.match(e))
                 for d in [f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}"]]
        if (not any(cn in norm(e) for e in out) and dates and date >= max(dates)
                and re.search(rf"自{cn}起(施行|实施|执行)", norm(body))):
            out.append(f"{cn} 施行")
    return out


def _balanced(text: str) -> bool:
    return all(text.count(a) == text.count(b) for a, b in QUOTES)


def fix_articles(lines: list[str]) -> list[str]:
    """正文条文：「第二十 九条」去掉空格，缺「第」的补上，挤进上一行的下一条拆成一段，
    第二条前面没编号的第一条补上编号。只认紧接着上一条的条号，修改决定不动（里面引述的条号不连续）。"""
    out: list[str] = []
    last = 0
    spaced = re.compile(rf"^第[\s　]*([{CN}][{CN}\s　]*?)[\s　]*条(?=[\s　])")
    bare = re.compile(rf"^([{CN}]+)条(?=[\s　])")
    merged = re.compile(rf"(?<=[。；])[\s　]*(?=第([{CN}]+)条[\s　])")
    for line in lines:
        if not line.strip() or line.startswith(("#", "|", "<!--")):
            out.append(line)
            continue
        if (m := spaced.match(line)) and re.search(r"[\s　]", m[0][1:]):
            line = "第" + re.sub(r"[\s　]", "", m[1]) + "条" + line[m.end():]
        elif (m := bare.match(line)) and cn_to_int(m[1]) == last + 1:
            line = "第" + line
        if (a := ARTICLE.match(line)) and "之" not in line.split()[0]:
            n = cn_to_int(a[1])
            if n == 2 and last == 0:
                i = next((i for i in range(len(out) - 1, -1, -1) if out[i].strip()), None)
                if (i is not None and not out[i].startswith(("#", "|", "<!--", "第"))
                        and re.match("为|根据|依据", out[i]) and re.search("制定本|特制定", out[i])):
                    out[i] = "第一条 " + out[i]
            last = n
        while True:
            for m in merged.finditer(line):
                if cn_to_int(m[1]) == last + 1 and _balanced(line[:m.start()]):
                    out.extend([line[:m.start()].rstrip(), ""])
                    line = line[m.end():]
                    last += 1
                    break
            else:
                break
        out.append(line)
    return out


def fix_text(text: str, path: Path | None = None) -> str:
    """能按规则修好的格式问题：不可见字符、私用区字符、头部多出的括号、行尾悬空的「根据」、挤在一行的两条头部，
    断开的头部、日期补的 0、缺的施行日期，正文里挤在一起或编号写错的条文，
    以及 fix_tables 能修的表格问题、fix_sections 能修的章节级别。path 用来读文件名里的日期。"""
    text = fix_private_use(REMOVABLE_CHAR.sub("", text))
    lines = fix_sections(fix_tables(text.split("\n")))
    text = "\n".join(lines)
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    info = next((i for i, line in enumerate(lines) if line.strip().startswith(INFO_END)), None)
    if first is None or info is None or info <= first:
        return text
    body = lines[info:]
    if not AMENDING.search(lines[first]):
        body = fix_articles(body)
    header = []
    entries = []
    for line in lines[first + 1:info]:
        if not line.strip():
            header.append(line)
            continue
        fixed = fix_header_line(line)
        entries.extend(fixed)
        # 头部每条之间空一行
        header.append("\n\n".join(fixed))
    fixed_entries = fix_header_entries([e for e in entries if e], path, "\n".join(body))
    if fixed_entries != [e for e in entries if e]:
        header = ["", *itertools.chain.from_iterable((e, "") for e in fixed_entries)]
    return "\n".join(lines[:first + 1] + header + body)


def lint_file(path: Path) -> list[Problem]:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        return [Problem(path, 1, "not-utf8", str(e), True)]
    return lint_text(path, text)


def iter_files(targets: Iterable[Path], dlc: bool) -> Iterable[Path]:
    """要检查的文件：仓库根目录按本体（dlc 时加上 DLC）的法规文件，其他目录取其下全部法规文件。"""
    for target in targets:
        if target.is_file():
            yield target
        elif target.resolve() == ROOT:
            yield from law_files(include_dlc=dlc)
        else:
            yield from pack_files(target)


def run(paths: list[Path], dlc: bool = False, show_warnings: bool = False, diff: bool = False, fix: bool = False) -> int:
    """检查（diff 时只列出能自动修复的改动，fix 时先修复再检查），返回退出码：有 error 时为 1。"""
    files = list(iter_files(paths or [ROOT], dlc))
    if diff or fix:
        changed = 0
        for f in files:
            try:
                old = f.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            new = fix_text(old, f)
            if new == old:
                continue
            changed += 1
            if fix:
                f.write_text(new, encoding="utf-8")
            else:
                try:
                    name = f.relative_to(ROOT)
                except ValueError:
                    name = f
                sys.stdout.writelines(difflib.unified_diff(
                    old.splitlines(True), new.splitlines(True), f"a/{name}", f"b/{name}", n=0))
        print(f"{'已修复' if fix else '可以自动修复'} {changed} 个文件", file=sys.stderr)
        if diff:
            return 0
        print("修复后重新检查：", file=sys.stderr)

    errors = warnings = 0
    for f in files:
        for p in lint_file(f):
            if p.error:
                errors += 1
            else:
                warnings += 1
            if p.error or show_warnings:
                print(p)
    print(f"{len(files)} 个文件，{errors} 个 error，{warnings} 个 warning", file=sys.stderr)
    return 1 if errors else 0

