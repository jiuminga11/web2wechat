"""核对 PDF 与排版结果。不采用转换程序的判断，直接从 PDF 重新读一遍。

错误：文字对不上，或去掉了不像页眉页脚的文字。提醒：上标、加粗、链接、注释编号对不上。
"""
import difflib
import html
import re
from collections import Counter
from html.parser import HTMLParser

import build
import pdf_article
import pdf_layout

norm = pdf_article.norm
DRAWN = "•☐"  # 圆点和勾选框在 PDF 里是图形


class Rendered(HTMLParser):
    """逐字读出排版结果：[(字, 是否加粗, 是否上标)]，跳过排版时加上去的编号和网址。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.out, self.urls = [], [], set()

    def handle_starttag(self, tag, attrs):
        style = dict(attrs).get("style") or ""
        up = self.stack[-1] if self.stack else (None, False, False, False)
        skip = up[3] or style in (build.NOTEHEAD, build.NOTEURL, build.REFS) or style.startswith(build.SUP)
        if tag not in ("img", "br"):
            self.stack.append((tag, up[1] or tag == "strong" or "font-weight:bold" in style, up[2] or style.startswith(build.MARK), skip))

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1][0] == tag:
            self.stack.pop()

    def handle_data(self, data):
        self.urls |= set(re.findall(r"https?://[^\s<>\"]+", data))
        _, bold, sup, skip = self.stack[-1] if self.stack else (None, False, False, False)
        if not skip:
            self.out += [(c, bold, sup) for c in norm(data) if c not in DRAWN]


def raised(runs, n):
    """第 n 段文字是不是上标：数字，比前后的字小，位置又高。"""
    r = runs[n]
    near = [q for q in runs[max(0, n - 3) : n + 4] if q is not r and q.text.strip() and q.size > r.size * 1.25 and abs(q.y - r.y) < q.size * 0.6]
    return bool(re.fullmatch(r"\d{1,3}([,，–-]\d{1,3})*", r.text.strip())) and any(r.y > q.y + q.size * 0.12 for q in near)


def not_furniture(pages, removed, title):
    """逐行复查去掉的文字，返回不像页眉页脚、标题或署名的那些。"""
    lines = []
    for page, _, ns in removed:
        runs = [pages[page - 1].runs[n] for n in ns]
        lines.append((page, runs[0].y, norm("".join(r.text for r in runs)), pages[page - 1].height))
    bad = []
    for page, y, text, height in lines:
        edge = y < height * 0.12 or y > height * 0.88
        shape = re.sub(r"\d+", "#", text)
        twins = [re.sub(r"\d+", "#", t) for p, y2, t, _ in lines if p != page and abs(y2 - y) < 1.5]
        repeated = any(shape == t or min(len(shape), len(t)) >= 4 and (shape[:4] == t[:4] or shape[-4:] == t[-4:]) for t in twins)
        front = page == 1 and (text in norm(title) or len(text) < 45 and pdf_article.BYLINE.search(text))
        if not (edge and (repeated or re.fullmatch(r"第?#页?(/#)?", shape)) or front):
            bad.append((page, text))
    return bad


def check(data, removed, moved, rendered, title):
    """返回 (字数, 错误, 提醒)。"""
    pages = pdf_layout.read(data)
    for p in pages:
        for r in p.runs:
            pdf_article.fix_text(r)
    errors = [f"第 {p} 页的“{t[:60]}”被去掉了，但它不像页眉页脚" for p, t in not_furniture(pages, removed, title)]
    if wrong := pdf_article.misplaced(data, removed):
        errors.append(f"第 {wrong[0]} 页的“{wrong[1]}”被当成了页眉页脚，但它夹在正文中间")
    gone, later = {(p, n) for p, _, ns in removed for n in ns}, {(p, n) for p, ns in moved for n in ns}
    ink = Counter()
    main, tail, urls = [], [], {}
    for i, p in enumerate(pages, 1):
        for n, r in enumerate(p.runs):
            if (i, n) in gone:
                continue
            ink[r.color] += len(r.text)
            if r.url:
                urls.setdefault(r.url, set()).add(r.color)
            sup = raised(p.runs, n)
            (tail if (i, n) in later else main).extend((c, r.bold and not sup, sup) for c in norm(r.text) if c not in DRAWN)
    want, got = main + tail, Rendered()
    got.feed(rendered)
    got.close()
    a, b = "".join(c[0] for c in want), "".join(c[0] for c in got.out)
    if a != b:
        ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
        return len(a), errors + [f"PDF[{a[i:j]}]  排版[{b[k:l]}]  位置在“{a[max(0, i - 10):i]}”之后" for op, i, j, k, l in ops if op != "equal"], []

    warnings = []

    def differ(k, what, both, size):
        """在前 size 个字里，找出连着的几个字样式不同的地方。"""
        spots, i = [], 0
        while i < size:
            j = i
            while j < size and (want[j][k] != got.out[j][k] if both else want[j][k] and not got.out[j][k]):
                j += 1
            if j > i:
                spots.append(f"“{a[max(0, i - 6):i]}【{a[i:j][:20]}】”")
            i = j + 1
        if spots:
            warnings.append(f"{what}和 PDF 不一样，共 {len(spots)} 处：" + "、".join(spots[:5]))

    differ(2, "上标", True, len(main))  # 文末注释前的编号不用上标
    differ(1, "加粗", False, len(want))
    plain = ink.most_common(1)[0][0]
    if lost := [u for u, colors in urls.items() if colors != {plain} and html.unescape(u) not in got.urls]:
        warnings.append("有链接没有保留：" + " ".join(lost))
    cited = {n for m in re.finditer(rf'<sup style="{re.escape(build.MARK)}[^"]*">([^<]*)</sup>', rendered.partition(f'<section style="{build.NOTES}">')[0]) for n in re.split(r"[,，]", m[1])}
    listed = re.findall(rf'<p style="{re.escape(build.NOTE)}">(\S+) ', rendered)
    if tail and (cited != set(listed) or len(listed) != len(set(listed))):
        warnings.append(f"注释编号对不上：正文里有 {'、'.join(sorted(cited)) or '无'}，文末有 {'、'.join(listed) or '无'}")
    return len(a), errors, warnings
