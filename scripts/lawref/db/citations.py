"""条文引用：正文里的「本法第十条」「刑法第二百六十三条」指向哪部法规的哪一条。都是纯函数，入库在 sync.update_citations。

App 按「段落号 + 段落里第几个条号」找到引用的位置，所以这里的分段和数条号必须和 App 一致
（App 的单元测试会核对）：
- paragraphs 的分段、段落号和 App 的 LawContentParser 相同
- ARTICLE 和 App 的 LawArticleReference.tokenPattern 相同，seq 是它在段落里从 0 数起的第几个匹配，
  段落开头自己的条号也数在内
"""
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from lawref.document import INFO_END
from lawref.numerals import cn_to_int
from lawref.text import title_key

_N = "[零一二三四五六七八九十百千]+"
ARTICLE = re.compile(rf"第({_N})条(?:之({_N}))?")

_LINE_START = re.compile(r"^(?:第[一二三四五六七八九十零百千万]+条|[一二三四五六七八九十零百千万]+、)")


@dataclass
class Paragraph:
    line: int
    text: str
    is_table: bool = False


def paragraphs(content: str) -> list[Paragraph]:
    """正文的段落和段落号，和 App 的 LawContentParser.parse 一致。

    标题（##、### …）也占一个段落号，但不是段落，不在返回值里。段落里的各行用换行接起来；
    App 在长行前面多加一个换行、修正案去掉行首的「- 」，都不影响条号的个数和顺序。
    """
    is_desc, is_fix, is_table, force_break = True, False, False, False
    no = 0
    has_section = False
    # 当前章节里的段落；新章节开始时清空
    current: list[Paragraph] = []
    ret: list[Paragraph] = []

    for line in content.split("\n"):
        text = line.strip()
        if not text:
            continue
        head = text.split(" ", 1)[0]
        if head == "#":
            is_fix = is_fix or "修正" in text
            continue
        if text.startswith(INFO_END):
            is_desc = False
            continue
        if text.startswith("<!-- FORCE BREAK -->"):
            force_break = True
            continue
        if is_table:
            if text.startswith("<!-- TABLE END -->"):
                is_table = False
                continue
            if text.startswith("|") and current:
                current[-1].text += "\n" + text
                continue
            is_table = False

        if is_fix:
            is_new = not text.startswith("-")
        else:
            is_new = bool(_LINE_START.match(text))
        is_new = is_new or force_break
        force_break = False

        starts_table = text.startswith("<!-- TABLE -->")
        if starts_table:
            is_table = True
            is_new = True

        if is_desc:
            continue

        if head.startswith("#"):
            has_section = True
            current = []
            no += 1
            continue

        if not has_section:
            has_section = True
            current = []
            no += 1

        if not current or is_new:
            paragraph = Paragraph(no, text, starts_table)
            current.append(paragraph)
            ret.append(paragraph)
            no += 1
        else:
            current[-1].text += "\n" + text
    return ret


def article_index(content: str) -> dict[tuple[int, int], int]:
    """这份文件里的条文：(条号, 之几；没有是 0) → 段落号。同一个条号出现几次的取第一次。"""
    ret: dict[tuple[int, int], int] = {}
    for paragraph in paragraphs(content):
        if (m := ARTICLE.match(paragraph.text)) and (key := _key(m)):
            ret.setdefault(key, paragraph.line)
    return ret


def _key(m: re.Match) -> tuple[int, int] | None:
    """(条号, 之几)。「第一二三条」这样逐位写的（1951 年的暂行海关法）App 读不出来，不算。"""
    if any(len(g) > 1 and not any(unit in g for unit in "十百千") for g in m.groups() if g):
        return None
    return cn_to_int(m.group(1)), cn_to_int(m.group(2)) if m.group(2) else 0


# ---------- 找出引用 ----------

# 指自己：「本法第十条」「本解释第三条」「本编第五百条」
_SELF = re.compile(
    r"本《?(?:暂行|试行|实施|补充|管理){0,2}"
    r"(?:法典|法|条例|规定|解释|办法|细则|规则|决定|意见|通知|批复|准则|章程|规程|规范|制度|标准|通则|安排|分编|编|章|节)》?$")
# 条号前面的编、章、节：「本法第三章第二十条」「《某条例》第十一章第四十七条」，看它前面写的是谁
_DIVISION = re.compile(rf"第{_N}(?:分编|编|章|节)$")
# 指上文提过的另一部法规，要看上下文，不解析
_CONTEXT = re.compile(r"(?:该|同|上述|前述|上列|原|旧)(?:法|条例|规定|解释|办法|细则|规则|决定|通则)$")
# 「《某法》」后面跟着的版本、文号、简称说明：「《刑法》（2017年修正）第十条」
_QUOTED = re.compile(r"《([^《》]*(?:《[^《》]*》[^《》]*)*)》(?:[（(][^（）()]{0,40}[）)])?$")
# 没有书名号的名称往前最多看这么多字，只看名称里会出现的字符
_NAME_CHARS = re.compile(r"[一-鿿〈〉（）()·]{2,40}$")
# 「原刑法第十条」「1979年刑法第十条」「修订前的公司法第十条」说的是旧版本，按日期找不准，不解析
_OLD_VERSION = re.compile(r"(?:原|旧|\d{2,4}年|[零〇一二三四五六七八九]{2,4}年|修[订正改]前的?|修[订正改]以前的?)$")
# 一个条号后面的款、项，以及接着下一个条号的连接词：「第十条第一款、第二款和第十二条」
_TAIL = re.compile(
    rf"(?:第{_N}款(?:[、和及或至]第{_N}款)*)?"
    rf"(?:第[（(]?{_N}[）)]?项(?:[、和及或至]第[（(]?{_N}[）)]?项)*)?"
    r"(?:规定)?(?:、|和|及|以及|或者|或|至|到|，)?$")
# 简称：「《中华人民共和国民法典》（以下简称民法典）」
_ABBREVIATION = re.compile(r"《([^《》]+)》[^。；《》]{0,30}?[（(](?:以下)?简称[“《\"]?([^”》\"）)，。]{2,20})[”》\"]?[）)]")

_ITEM_MARK = re.compile(r"(?:^|[\s；。：，、])[（(][一二三四五六七八九十百甲乙丙丁\d]+[）)]$")

SELF = "self"
BARE = "bare"
NAMED = "named"
CONTEXT = "context"


@dataclass
class Mention:
    """段落里的一个条号。kind 是它前面写的是谁：自己、没写、写了名称、要看上下文。"""
    seq: int
    article: int
    sub: int
    kind: str
    # kind 是 NAMED 时：书名号里的原文，或者没有书名号时条号前面的那段文字（名称在它的结尾，见 match_name）
    name: str = ""
    quoted: bool = False
    # 名称前面紧挨着的文字，用来判断说的是不是旧版本
    prefix: str = ""


def mentions(text: str) -> Iterator[Mention]:
    """段落里的每个条号，段落开头自己的条号除外（它占一个 seq）。"""
    matches = list(ARTICLE.finditer(text))
    previous: Mention | None = None
    previous_end = 0
    for seq, m in enumerate(matches):
        if m.start() == 0:
            previous, previous_end = None, m.end()
            continue
        key = _key(m)
        if key is None:
            previous, previous_end = None, m.end()
            continue
        article, sub = key
        before = text[:m.start()]
        between = text[previous_end:m.start()] if previous else None
        # 接在上一个条号后面的，和上一个是同一部：「刑法第十条、第十二条」
        if previous and between is not None and _TAIL.fullmatch(between):
            mention = Mention(seq, article, sub, previous.kind, previous.name, previous.quoted, previous.prefix)
        else:
            mention = _classify(seq, article, sub, before)
        yield mention
        previous, previous_end = mention, m.end()


def _classify(seq: int, article: int, sub: int, before: str) -> Mention:
    while m := _DIVISION.search(before):
        before = before[:m.start()]
    if _SELF.search(before):
        return Mention(seq, article, sub, SELF)
    if _CONTEXT.search(before):
        return Mention(seq, article, sub, CONTEXT)
    if m := _QUOTED.search(before):
        return Mention(seq, article, sub, NAMED, m.group(1), True, before[:m.start()][-12:])
    # 「（二）第十三条」：项的编号不是名称
    if _ITEM_MARK.search(before):
        return Mention(seq, article, sub, BARE)
    if m := _NAME_CHARS.search(before):
        return Mention(seq, article, sub, NAMED, m.group(0), False, before[:m.start()][-12:])
    return Mention(seq, article, sub, BARE)


def abbreviations(content: str) -> dict[str, str]:
    """这份文件里定义的简称 → 全称（书名号里的原文）。"""
    return {m.group(2): m.group(1) for m in _ABBREVIATION.finditer(content)}


def match_name(text: str, known: Callable[[str], bool]) -> tuple[str, str] | None:
    """没有书名号时，条号前面那段文字的结尾是不是一部法规的名称：取能认出来的最长的。

    返回 (名称, 名称前面的文字)。「依照刑法」→ ("刑法", "依照")。
    """
    for start in range(len(text) - 1):
        if known(text[start:]):
            return text[start:], text[:start]
    return None


def is_old_version(prefix: str) -> bool:
    return bool(_OLD_VERSION.search(prefix))


# ---------- 引用的是哪部法规的哪个版本 ----------

# 不解析的原因，报告里按这个分类
DROP_CONTEXT = "指上文提过的法规（该法、上述规定）"
DROP_OLD = "说的是旧版本（原刑法、1979年刑法）"
DROP_UNKNOWN = "名称不在库里"
DROP_UNCLEAR = "前面像是法规名称，但认不出来"
DROP_NO_ARTICLE = "引用的版本里没有这一条"
DROP_SELF_MISSING = "自己没有这一条"
DROP_BARE_SOURCE = "没写是哪部法规（司法解释、案例里不猜）"

# 条号前面以这些结尾、又认不出名称的，多半是库里没有的法规，不能当成没写名称
_NAME_LIKE = re.compile(r"(?:法典|法|条例|规定|解释|办法|细则|规则|决定|通则|意见|公约|协定|章程|[》〉）)])$")
# 没有书名号、又不是法律的名称，前面要是这些字才算数：「依照出版管理条例」。法律在库里是全的，
# 「海洋环境保护法」不会被认成环境保护法；行政法规、规章不全，「企业法人登记管理条例」不在库里时，
# 不能因为结尾是「登记管理条例」就算作另一部
_NAME_LEAD = re.compile(r"(?:^|[依按遵参比援适引违反据照用合于在以对和与及或同是为由将把的指即如见受经过被属、，。；：（(“\s]|规定|符合|构成|触犯|属于|执行|实施|通过|修改|修正|修订|删去|增加)$")
# 没写名称的条号，这些层级里不当作指自己：司法解释通篇在讲别的法律，案例是引述
_NO_BARE_LEVELS = ("司法解释", "案例")
# 修改决定、修正案里的条号说的是被修改的法规，整份不解析
_AMENDMENT = re.compile(r"修正案|修改.*决定|决定.*修改")


@dataclass(frozen=True)
class LawRef:
    """解析引用要用到的一部法规。code 是按编拆开的法典的名称（「民法典 合同编」是 "民法典"），否则为空。"""
    id: object
    name: str
    level: str
    # 施行日期，没有时是公布日期
    date: str | None
    publish: str | None = None
    code: str = ""
    order: int = 0


@dataclass(frozen=True)
class Citation:
    line: int
    seq: int
    # None 是引用自己
    target_id: object | None
    article: int
    sub: int
    # 库里没有引用时的版本，指向的是之后的版本，条号可能已经变了
    approx: bool = False


def normalize_name(name: str) -> str:
    """书名号里的名称 → 库里的写法。"""
    return title_key(name).replace("(", "（").replace(")", "）")


class Resolver:
    """把一份法规里的条号解析成引用。laws 是能被引用的全部法规（DLC 还包括本体的），
    read 返回一部法规的正文，读不到返回 None。"""

    def __init__(self, laws: list[LawRef], read: Callable[[LawRef], str | None]) -> None:
        self.read = read
        self.by_name: dict[str, list[LawRef]] = {}
        self.parts: dict[str, list[LawRef]] = {}
        for law in laws:
            if law.level == "案例":
                continue
            self.by_name.setdefault(law.name, []).append(law)
            if law.code:
                self.parts.setdefault(law.code, []).append(law)
        for versions in self.by_name.values():
            versions.sort(key=lambda v: v.publish or "")
        for parts in self.parts.values():
            parts.sort(key=lambda v: v.order)
        self._articles: dict[object, dict[tuple[int, int], int]] = {}
        # 原因 → 次数；DROP_UNKNOWN 另记名称
        self.dropped: dict[str, int] = {}
        self.unknown_names: dict[str, int] = {}

    def articles(self, law: LawRef) -> dict[tuple[int, int], int]:
        if law.id not in self._articles:
            content = self.read(law)
            self._articles[law.id] = article_index(content) if content else {}
        return self._articles[law.id]

    def known(self, name: str) -> bool:
        return name in self.by_name or name in self.parts

    def _complete(self, name: str) -> bool:
        """这个名称是法律、宪法：库里收全了，不会是另一部没收录的法律名称的结尾。"""
        versions = self.by_name.get(name) or self.parts.get(name) or []
        return any(v.level in ("法律", "宪法") for v in versions)

    def _drop(self, reason: str, name: str = "") -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1
        if name:
            self.unknown_names[name] = self.unknown_names.get(name, 0) + 1

    def _version(self, name: str, date: str | None) -> LawRef:
        """引用时的版本：source 生效时已公布的最新版本；source 没有日期的取最新版本，都晚于 source 的取最早的。"""
        versions = self.by_name[name]
        if date is None:
            return versions[-1]
        published = [v for v in versions if v.publish and v.publish <= date]
        return published[-1] if published else versions[0]

    def _in_code(self, code: str, key: tuple[int, int]) -> LawRef | None:
        return next((part for part in self.parts.get(code, []) if key in self.articles(part)), None)

    def resolve(self, source: LawRef, content: str) -> list[Citation]:
        if _AMENDMENT.search(source.name):
            return []
        short = {abbr: normalize_name(full) for abbr, full in abbreviations(content).items()}
        own = self.articles(source)
        ret = []
        for paragraph in paragraphs(content):
            if paragraph.is_table:
                continue
            head = ARTICLE.match(paragraph.text)
            own_key = _key(head) if head else None
            for mention in mentions(paragraph.text):
                key = (mention.article, mention.sub)
                target = self._target(source, mention, key, short, own)
                if target is None:
                    continue
                is_self = target.id == source.id
                # 条文里提到自己这一条，不用链接
                if is_self and key == own_key:
                    continue
                # 案例没有日期，取的是最新版本，裁判时适用的可能是更早的版本
                approx = not is_self and not target.code and (
                    source.level == "案例" or bool(source.date and target.publish and target.publish > source.date))
                ret.append(Citation(paragraph.line, mention.seq, None if is_self else target.id, *key, approx))
        return ret

    def _target(self, source: LawRef, mention: Mention, key: tuple[int, int],
                short: dict[str, str], own: dict[tuple[int, int], int]) -> LawRef | None:
        kind, name, prefix = mention.kind, mention.name, mention.prefix
        if kind == CONTEXT:
            return self._drop(DROP_CONTEXT)

        if kind == NAMED and mention.quoted:
            name = normalize_name(name)
            name = short.get(name, name)
            if not self.known(name):
                return self._drop(DROP_UNKNOWN, name)
        elif kind == NAMED:
            found = match_name(name, lambda n: n in short or self.known(n))
            if found and (found[0] in short or self._complete(found[0])
                          or _NAME_LEAD.search(found[1] or prefix[-4:])):
                name, prefix = short.get(found[0], found[0]), prefix + found[1]
                if not self.known(name):
                    return self._drop(DROP_UNKNOWN, name)
            elif found or _NAME_LIKE.search(name):
                return self._drop(DROP_UNCLEAR)
            else:
                kind = BARE

        if kind == NAMED and name not in (source.name, source.code):
            if is_old_version(prefix):
                return self._drop(DROP_OLD)
            if name in self.by_name:
                target = self._version(name, source.date)
                found_article = key in self.articles(target)
            else:
                target = self._in_code(name, key)
                found_article = target is not None
            return target if found_article else self._drop(DROP_NO_ARTICLE)

        # 指自己：写了「本法」、写了自己的名称，或者没写
        if kind == BARE and source.level in _NO_BARE_LEVELS:
            return self._drop(DROP_BARE_SOURCE)
        if key in own:
            return source
        # 按编拆开的法典，条在另一编里
        if source.code and (part := self._in_code(source.code, key)):
            return part
        return self._drop(DROP_SELF_MISSING)
