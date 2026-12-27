"""把文章 PDF 转成 article.md 的正文。按字号、颜色、竖条和底色判断标题、引用、公式、列表和表格。

去掉的只有页眉页脚、首页的标题和署名，全部记在 removed 里供核对。
"""
import io
import re
import statistics
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

import pdf_layout
from pdf_layout import PdfError

CJK = r"\u3400-\u9fff"
BREAK = 1.8  # 行距超过字号的这个倍数就是另起一段；段内一般 1.4 到 1.7，段间 2.0 以上
BYLINE = re.compile(r"胡祥恩|xiangenhu|胡思有迹|胡教授工作室", re.I)


def norm(s):
    """比对用：统一全半角，去掉空白。"""
    return re.sub(r"[\s\u200b\u00ad]", "", unicodedata.normalize("NFKC", s))


@dataclass
class Line:
    page: int
    y: float
    runs: list
    kind: str = "text"  # text / quote / box / cell
    group: tuple = ()  # 同一竖条或底框
    marker: str = ""  # - 或 1.

    @property
    def x(self):
        return self.runs[0].x

    @property
    def x1(self):
        return max(r.x1 for r in self.runs)

    @property
    def size(self):
        return max((len(r.text.strip()), r.size) for r in self.runs)[1]

    @property
    def text(self):
        return "".join(r.text for r in self.runs)

    @property
    def style(self):
        """整行一致时返回 (粗体, 颜色, 字体类别)，混排时取第一个字的。"""
        r = next((r for r in self.runs if r.text.strip() and not r.sup), self.runs[0])
        return r.bold, r.color, "sans" if "sans" in r.font.lower() else "serif"

    @property
    def bold(self):
        return all(r.bold for r in self.runs if r.text.strip() and not r.sup)

    @property
    def words(self):
        """不含注释编号的文字。"""
        return "".join(r.text for r in self.runs if not r.sup)


@dataclass
class Result:
    body: str = ""
    removed: list = field(default_factory=list)  # [(页码, 文字, 这些文字是该页第几次绘制)]
    moved: list = field(default_factory=list)  # 移到文末的脚注 [(页码, 这些文字是该页第几次绘制)]
    notes: list = field(default_factory=list)
    images: dict = field(default_factory=dict)  # 文件名 -> 内容
    cover_inside: bool = False


def fix_text(run, notes=None):
    if "\u2e3a" in run.text:
        run.text = run.text.replace("\u2e3a", "——")
        if notes is not None:
            notes.add("PDF 里有字形没有标明文字，按宽度还原成了破折号“——”，请对照原文看一眼")
    # 部首写法的汉字换回普通汉字，看起来一样，但搜索和复制会出错
    run.text = re.sub(r"[\u2e80-\u2fdf\uf900-\ufaff]", lambda m: unicodedata.normalize("NFKC", m[0]), run.text)


def to_lines(runs, page):
    """基线相近的文字并成一行，按从左到右排列。"""
    lines = []
    for r in sorted((r for r in runs if r.text), key=lambda r: -r.y):
        if lines and abs(lines[-1].y - r.y) < max(r.size, lines[-1].runs[0].size) * 0.45:
            lines[-1].runs.append(r)
        else:
            lines.append(Line(page, r.y, [r]))
    for l in lines:
        l.runs.sort(key=lambda r: r.x)
        l.y = max(l.runs, key=lambda r: (r.size, len(r.text))).y
        for r in l.runs:
            r.sup = bool(re.fullmatch(r"\s*\d{1,3}(?:[,，–-]\d{1,3})*\s*", r.text)) and r.size < l.size * 0.8 and r.y > l.y + l.size * 0.12
    return [l for l in lines if l.text.strip()]


def warm(c):
    return len(c) == 3 and c[0] > 0.4 and c[0] > c[1] + 0.2 and c[0] > c[2] + 0.2


def join(a, b, spaced):
    """两行接成一句。中英文之间是否留空格，跟随全文习惯。"""
    if not a or not b or a[-1].isspace() or b[0].isspace():
        return a + b
    latin = lambda ch: ch.isascii() and ch.isalnum()
    han = lambda ch: bool(re.match(f"[{CJK}]", ch))
    if (latin(a[-1]) or a[-1] in ",.;:!?)%") and latin(b[0]) or spaced and (latin(a[-1]) and han(b[0]) or han(a[-1]) and latin(b[0])):
        return a + " " + b
    return a + b


def inline(lines, spaced, emphasis=True):
    """把几行文字接起来，加上加粗和链接标记。"""
    parts = []
    for l in lines:
        first = True
        for r in l.runs:
            text = re.sub(r"[ \t]+", " ", r.text)
            key = (emphasis and r.bold and not r.sup, r.url, r.sup)
            if first and parts:
                joined = join(parts[-1][0], text.lstrip(" "), spaced)
                text = joined[len(parts[-1][0]) :]
            first = False
            if parts and (parts[-1][1] == key or not text.strip() and not r.url):
                parts[-1][0] += text
            else:
                parts.append([text, key])
    out = ""
    for text, (bold, url, sup) in parts:
        lead, core, tail = re.fullmatch(r"([ ]*)(.*?)([ ]*)", text, re.S).groups()
        if core and sup:
            core, url = f"^{core}^", ""
        if core and bold:
            core = f"**{core}**"
        if core and url:
            core = f"[{core}]({url})"
        out += lead + core + tail
    return re.sub(r" {2,}", " ", out).strip(" ")


def drop(removed, lines, order):
    removed += [(l.page + 1, l.text.strip(), [order[id(r)] for r in l.runs]) for l in lines]


def footnotes(pages, by_page, body):
    """找出每页底部的脚注：以抬高的小编号开头、比正文小的几行。返回 [[脚注的各行], …]，并从正文里拿走。"""
    out = []
    for i, ls in enumerate(by_page):
        got = []
        for l in sorted(ls, key=lambda l: -l.y):
            starts = next(r for r in l.runs if r.text.strip()).sup
            if got:
                last = got[-1][-1]
                if abs(l.size - last.size) > 0.6 or (last.y - l.y) / l.size >= BREAK * (1.4 if starts else 1):
                    break
                got.append([l]) if starts else got[-1].append(l)
            elif starts and l.size < body * 0.92 and l.y < pages[i].height * 0.6:
                got.append([l])
        by_page[i] = [l for l in ls if not any(l is x for n in got for x in n)]
        out += got
    return out


def furniture(pages, by_page, body, removed, order):
    """去掉页眉页脚：靠近纸边、比正文小、在多数页的同一高度重复出现，而且外侧没有正文。"""
    def edge(l):
        h = pages[l.page].height
        return (l.y < h * 0.12 or l.y > h * 0.88) and all(r.size < body * 0.92 for r in l.runs)

    def alike(l):
        """别的页同一高度有没有相近的文字：数字不算，开头或结尾至少四个字相同，或整行相同。"""
        me = re.sub(r"\d+", "#", norm(l.text))
        for other in edges:
            if other.page != l.page and abs(other.y - l.y) < 1.5:
                it = re.sub(r"\d+", "#", norm(other.text))
                if me == it or min(len(me), len(it)) >= 4 and (me[:4] == it[:4] or me[-4:] == it[-4:]):
                    return True
        return False

    need = max(2, len(pages) * 0.6)
    edges = [l for ls in by_page for l in ls if edge(l)]
    bands = Counter(round(y) for ls in by_page for y in {l.y for l in ls if edge(l)})
    for i, ls in enumerate(by_page):
        gone = []
        for order_in in (sorted(ls, key=lambda l: -l.y), sorted(ls, key=lambda l: l.y)):  # 从上往下、从下往上
            for l in order_in:
                same = sum(bands[round(l.y) + d] for d in (-1, 0, 1)) >= need and edge(l) and alike(l)
                number = l.y < pages[i].height * 0.12 and re.fullmatch(r"(第)?\d+(页|/\d+)?", norm(l.text))
                if not edge(l) or not (same or number):
                    break  # 碰到正文就停，里侧再像页眉也不算
                if l not in gone:
                    gone.append(l)
        drop(removed, gone, order)
        by_page[i] = [l for l in ls if l not in gone]


def opening(lines, title, removed, notes, order):
    """处理首页：去掉标题和署名，返回 (副标题的各行, 其余行)。"""
    want, got, n = norm(title), "", 0
    while n < len(lines) and got != want and want.startswith(got + norm(lines[n].text)):
        got += norm(lines[n].text)
        n += 1
    if got != want:
        notes.add("PDF 首页的标题和网站上的不完全一样，保留在正文开头，请看一眼")
        return [], lines
    drop(removed, lines[:n], order)
    head, rest = [], lines[n:]
    credit = [i for i, l in enumerate(rest[:8]) if len(norm(l.text)) < 45 and BYLINE.search(norm(l.text))]
    if credit:
        end = credit[0]
        while end + 1 in credit:
            end += 1
        # 标题和署名之间是副标题；太长就不是，说明署名在正文里
        if sum(len(norm(l.text)) for l in rest[: credit[0]]) <= 80:
            head = rest[: credit[0]]
            drop(removed, rest[credit[0] : end + 1], order)
            rest = rest[end + 1 :]
    return head, rest


def table(rows, page, lines, checks):
    """rows 是自上而下的色带；返回 Markdown 表格。列按文字左右范围是否重叠来分。"""
    cells = [[l for l in lines if b.y0 <= l.y + l.size * 0.3 <= b.y1] for b in rows]
    runs = [[r for l in c for r in l.runs if r.text.strip()] for c in cells]
    boxes = [[s for s in checks if b.y0 <= (s.y0 + s.y1) / 2 <= b.y1] for b in rows]
    spans = []
    for a, b in sorted([(r.x, r.x1) for row in runs for r in row] + [(s.x0, s.x1) for row in boxes for s in row]):
        if spans and a < spans[-1][1] + 2:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    col = lambda x: next(i for i, (a, b) in enumerate(spans) if a - 1 <= x <= b + 1)
    out = []
    for row, box in zip(cells, boxes):
        got = [""] * len(spans)
        for l in row:
            for r in l.runs:
                if r.text.strip():
                    c = col(r.x)
                    same = got[c] and any(q.x1 <= r.x + 1 and col(q.x) == c for q in l.runs if q is not r and q.text.strip())
                    got[c] = got[c] + r.text if same else join(got[c], r.text.strip(), True)
        for s in box:
            got[col(s.x0)] += "☐"
        if any("|" in g for g in got):
            raise PdfError(f"第 {page + 1} 页的表格里有竖线符号，无法转换")
        out.append([g.strip() for g in got])
    if len(spans) < 2:
        raise PdfError(f"第 {page + 1} 页的表格分不出列")
    md = ["| " + " | ".join(r) + " |" for r in out]
    return "\n".join([md[0], "| " + " | ".join(["---"] * len(spans)) + " |", *md[1:]])


def save_image(doc_get, name, page):
    from PIL import Image

    d, raw = doc_get
    f = d.get("Filter")
    f = f[0] if isinstance(f, list) and len(f) == 1 else f
    if f == "DCTDecode":
        return f"{name}.jpg", raw
    space = d.get("ColorSpace")
    if f == "FlateDecode" and not d.get("DecodeParms") and d.get("BitsPerComponent") == 8 and space in ("DeviceRGB", "DeviceGray"):
        buf = io.BytesIO()
        Image.frombytes("RGB" if space == "DeviceRGB" else "L", (int(d["Width"]), int(d["Height"])), raw).save(buf, "PNG")
        return f"{name}.png", buf.getvalue()
    raise PdfError(f"第 {page} 页的图片格式还不支持")


def convert(data, title):
    pages = pdf_layout.read(data)
    res, notes = Result(), set()
    for p in pages:
        for r in p.runs:
            fix_text(r, notes)
    bad = [(i + 1, r.text) for i, p in enumerate(pages) for r in p.runs if "\ufffd" in r.text]
    if bad:
        raise PdfError(f"第 {bad[0][0]} 页有读不出来的字，在“{bad[0][1][:20]}”里")
    order = {id(r): n for p in pages for n, r in enumerate(p.runs)}
    by_page = [to_lines(p.runs, i) for i, p in enumerate(pages)]
    sizes = Counter()
    for ls in by_page:
        for l in ls:
            for r in l.runs:
                if not r.bold:
                    sizes[round(r.size, 1)] += len(r.text)
    half, seen, body = sum(sizes.values()) / 2, 0, 0
    for s in sorted(sizes):  # 全文正文字号的中位数
        seen += sizes[s]
        if seen >= half:
            body = s
            break
    feet = footnotes(pages, by_page, body)
    res.moved = [(l.page + 1, [order[id(r)] for r in l.runs]) for n in feet for l in n]
    furniture(pages, by_page, body, res.removed, order)
    lead, by_page[0] = opening(by_page[0], title, res.removed, notes, order)
    ink = Counter()
    for ls in by_page:
        for l in ls:
            for r in l.runs:
                ink[r.color] += len(r.text)
    hidden = set()
    for ls in [*by_page, *feet]:
        for l in ls:
            for r in l.runs:
                if r.url and r.color == ink.most_common(1)[0][0]:  # 和正文同色，读者看不出是链接
                    hidden.add(r.url)
                    r.url = ""
    if hidden:
        notes.add("PDF 里有和正文同色、看不出来的链接，没有保留：" + " ".join(sorted(hidden)))
    alltext = "\n".join(l.text for ls in by_page for l in ls)
    spaced = len(re.findall(rf"[{CJK}] [A-Za-z0-9]", alltext)) > len(re.findall(rf"[{CJK}][A-Za-z0-9]", alltext))
    blocks = []  # (类型, 内容, 附加)
    if lead:
        blocks.append(("lead", inline(lead, spaced, False), None))

    repeated = Counter(int(ref) for p in pages for _, ref in p.images)
    figure = 0
    ratios = []
    for i, (p, lines) in enumerate(zip(pages, by_page)):
        plain = Counter()
        for l in lines:
            for r in l.runs:
                if not r.bold and not any(s.fill and s.h > 8 and s.y0 <= r.y <= s.y1 and s.h < p.height * 0.9 for s in p.shapes):
                    plain[round(r.size, 1)] += len(r.text)
        base = plain.most_common(1)[0][0] if plain else body
        solid = [s for s in p.shapes if not s.curved and s.h < p.height * 0.9 and s.w < p.width * 0.98]
        bars = [s for s in solid if s.w <= 5 and s.h >= 8]
        fills = sorted((s for s in solid if s.fill and s.w > p.width * 0.3 and s.h >= 12), key=lambda s: -s.y1)
        dots = [s for s in p.shapes if s.curved and s.fill and s.w <= 7 and s.h <= 7]
        checks = [s for s in solid if not s.fill and 5 <= s.w <= 14 and abs(s.w - s.h) < 1]
        used = set()

        # 上下相接、同宽的色带是表格；单独一块是底框
        stacks = []
        for s in fills:
            t = stacks[-1][-1] if stacks else None
            if t and abs(t.y0 - s.y1) < 1.5 and abs(t.x0 - s.x0) < 1 and abs(t.w - s.w) < 1:
                stacks[-1].append(s)
            else:
                stacks.append([s])
        items = []  # (y, 类型, 数据)
        for st in stacks:
            inside = [l for l in lines if st[-1].y0 <= l.y + l.size * 0.3 <= st[0].y1]
            if len(st) > 1 and inside:
                items.append((st[0].y1, "table", table(st, i, inside, checks)))
                used.update(map(id, inside))
            elif inside:
                b = st[0]
                center = all(abs((l.x + l.x1) / 2 - (b.x0 + b.x1) / 2) < 6 and l.x - b.x0 > 20 for l in inside)
                for l in inside:
                    l.kind, l.group = ("formula" if center and l.bold else "quote"), (i, id(b))
        for l in lines:
            if id(l) in used:
                continue
            if l.kind == "text":
                bar = next((b for b in bars if b.y0 - 2 <= l.y + l.size * 0.3 <= b.y1 + 2 and 0 < l.x - b.x1 < 30), None)
                if bar:
                    l.kind, l.group = "quote", (i, id(bar))
            if l.kind == "text":
                if any(abs((d.y0 + d.y1) / 2 - (l.y + l.size * 0.35)) < l.size * 0.35 and 0 < l.x - d.x1 < 25 for d in dots):
                    l.marker = "-"
                elif m := re.match(r"\s*([•●▪])\s*", l.text):
                    l.marker = "-"
                    strip(l, m.end())
                elif m := re.match(r"\s*(\d{1,2})\.[\s\u3000]+(?=\S)", l.text):
                    if not l.bold:
                        l.marker = m[1] + "."
                        strip(l, m.end())
            items.append((l.y, "line", l))
        outer = [c for c in checks if not any(b.y0 <= c.y0 <= b.y1 for st in stacks if len(st) > 1 for b in st)]
        if outer or any(s.curved and s not in dots for s in p.shapes):
            notes.add(f"第 {i + 1} 页有图形没有转换，请对照原文看一眼")
        for shape, ref in p.images:
            if i == 0 and shape.w > p.width * 0.5:
                res.cover_inside = True
            elif repeated[int(ref)] >= 3 or shape.w < 24:
                notes.add("PDF 每页重复的小图（如标志）没有放进正文")
            else:
                figure += 1
                name, raw = save_image(p.image_data[int(ref)], f"fig-{figure}", i + 1)
                res.images[name] = raw
                items.append((shape.y1, "image", f"fig-{figure}"))
        items.sort(key=lambda t: -t[0])

        para = []

        def flush():
            if para:
                blocks.append(("para", list(para), base))
                para.clear()

        for _, what, value in items:
            if what != "line":
                flush()
                blocks.append((what, value, None))
                continue
            if para:
                last = para[-1]
                gap = (last.y - value.y) / max(last.size, value.size)
                same = (last.kind, last.group) == (value.kind, value.group) and not value.marker and abs(last.size - value.size) < 0.6
                if same and last.style[:2] == value.style[:2] and last.bold == value.bold:
                    ratios.append(gap)
                    same = gap < BREAK
                elif same:  # 同一段里可以有粗有细，但标题和正文字号不同，已在上面分开
                    same = gap < BREAK and not (last.bold != value.bold and (last.bold and len(para) == 1 and last.x1 < p.width * 0.6))
                if not same:
                    flush()
            para.append(value)
        flush()
    if any(1.72 < r < 1.95 for r in ratios):
        notes.add("有的行距介于段内和段间之间，分段可能不准，请对照原文看一眼")
    res.body = write(merge_pages(blocks), spaced)
    marks = []
    for n in feet:
        mark = re.match(r"\^([^^]+)\^\s*", text := inline(n, spaced))
        marks.append(mark[1])
        res.body += f"\n\n[^{mark[1]}]: {text[mark.end():]}"
    cited = re.findall(r"\^([\d,，–-]+)\^", res.body.split("\n\n[^")[0])
    if feet:
        notes.add(f"页面底部的 {len(feet)} 条脚注移到了文末")
    if len(set(marks)) < len(marks) or set(marks) != set(cited):
        notes.add("正文里的注释编号和注释没有一一对上，请对照原文看一眼")
    res.notes = sorted(notes)
    return res


def strip(line, n):
    """去掉行首 n 个字符（列表符号）。"""
    while n and line.runs:
        r = line.runs[0]
        k = min(n, len(r.text))
        r.text, n = r.text[k:], n - k
        if not r.text and len(line.runs) > 1:
            line.runs.pop(0)
        elif not r.text:
            break


def merge_pages(blocks):
    """段落跨页时接起来：上一页最后一行没有句末标点，下一页样式相同。"""
    out = []
    for b in blocks:
        if out and b[0] == out[-1][0] == "para":
            a, c = out[-1][1][-1], b[1][0]
            if a.page != c.page and not c.marker and a.kind == c.kind and a.style == c.style and not a.bold and not re.search(r"[。！？…：；”」）.!?:]\s*$", a.words):
                out[-1] = ("para", out[-1][1] + b[1], b[2])
                continue
        out.append(b)
    return out


def write(blocks, spaced):
    # 标题：粗体、比正文大一截，按大小排出级别
    def heading(ls, base):
        l = ls[0]
        return l.kind == "text" and not l.marker and all(x.bold for x in ls) and l.size / base >= 1.12 and not warm(l.style[1])

    ranks = []
    for r in sorted((ls[0].size / base for k, ls, base in blocks if k == "para" and heading(ls, base)), reverse=True):
        if not ranks or ranks[-1][-1] - r > 0.08:
            ranks.append([])
        ranks[-1].append(r)
    level = lambda r: min(2 + next(i for i, g in enumerate(ranks) if g[-1] - 1e-6 <= r), 4)

    out, last = [], None
    for kind, value, base in blocks:
        tag = kind
        if kind == "lead":
            text = f"*{value}*"
        elif kind == "image":
            text = f"![](./images/{value}.jpg)"
        elif kind == "table":
            text = value
        else:
            l, whole = value[0], all(x.bold for x in value)
            plain = inline(value, spaced, False)
            tag = l.kind if l.kind != "text" else "list" + l.marker[-1:] if l.marker else "text"
            if tag == "formula":
                text = f"`{plain}`"
            elif tag == "quote":
                sign = ">!" if warm(l.style[1]) else ">"
                tag += sign
                text = sign + " " + (f"**{plain}**" if whole else inline(value, spaced))
            elif l.marker:
                text = f"{l.marker} {inline(value, spaced)}"
            elif heading(value, base):
                text = "#" * level(l.size / base) + " " + plain
            elif whole and not any(r.url for x in value for r in x.runs):
                small = l.size / base < 0.95 and len(plain) < 25
                sentence = value[-1].words.rstrip()[-1:] in ("。", "！", "!") or len(plain) > 45
                text = f"#### {plain}" if small or not sentence and not warm(l.style[1]) else f"**{plain}**"
            else:
                text = inline(value, spaced)
        if tag.startswith("quote") and last == tag:
            out[-1] += f"\n{tag[5:]}\n" + text
        elif tag.startswith("list") and tag == last:
            out[-1] += "\n" + text
        else:
            out.append(text)
        last = tag
    return "\n\n".join(out)


def source_text(data, removed, moved=()):
    """重新读一遍 PDF，按绘制顺序给出除 removed 以外的全部文字，moved 里的脚注排在最后，供逐字比对。"""
    gone = {(page, n) for page, _, ns in removed for n in ns}
    later = {(page, n) for page, ns in moved for n in ns}
    out, tail = [], []
    for i, p in enumerate(pdf_layout.read(data), 1):
        for n, r in enumerate(p.runs):
            fix_text(r)
            if (i, n) not in gone:
                (tail if (i, n) in later else out).append(r.text)
    return "".join(out + tail)


def misplaced(data, removed):
    """核对 removed：除首页的标题署名外，去掉的文字必须整个在当页正文的上方或下方。"""
    for i, p in enumerate(pdf_layout.read(data), 1):
        gone = {n for page, _, ns in removed if page == i for n in ns}
        kept = [r.y for n, r in enumerate(p.runs) if n not in gone and r.text.strip()]
        for n in gone:
            if kept and i > 1 and min(kept) < p.runs[n].y < max(kept):
                return i, p.runs[n].text.strip()
    return None
