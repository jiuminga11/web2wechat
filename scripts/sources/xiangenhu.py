"""抓取胡思有迹（web.xiangenhu.info）的一篇中文文章，网页和 PDF 都可以。只读公开接口，一次一篇。

  python3 -I xiangenhu.py fetch <文章链接> [--version N] [--name 英文短名]
      生成 articles/xiangenhu/<编号>[-短名]/ 下的 source/、article.md 和 导入记录.md。
      版本依次取自 --version、链接里的 ?version=、网站上的最新版
  python3 -I xiangenhu.py check <文章目录>
      运行 build.py 之后，把 draft.html 与 source/ 里的原文逐字比对

全部通过才写文件；目标文件夹已存在时停止。英文文章不处理。
"""
import argparse
import datetime
import difflib
import html
import importlib.util
import io
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / f"scripts/{name}.py")
    module = sys.modules[name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build, _, pdf = load("build"), load("pdf_layout"), load("pdf_article")

SITE = "https://web.xiangenhu.info"
SLUG = r"essay-([0-9a-f]{8})[0-9a-f]{16}"
AUTHORS = {"Xiangen Hu and his AI Agents": "胡祥恩"}  # 网站署名 → 公众号署名
LIMIT = 40_000_000


class Stop(Exception):
    pass


# ---------- 抓取 ----------

def get(stage, url, progress=None):
    """progress(已下载, 总大小) 用来显示进度；网站传大文件时很慢。"""
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            if urllib.parse.urlsplit(r.geturl())[:2] != urllib.parse.urlsplit(url)[:2]:
                raise Stop(f"[{stage}] 失败：被转到了别的网站，没有采用")
            total, data = int(r.headers.get("Content-Length") or 0), b""
            while len(data) <= LIMIT and (part := r.read(65536)):
                data += part
                if progress:
                    progress(len(data), total)
            if len(data) < total:
                raise Stop(f"[{stage}] 失败：没有下载完整，请重试")
    except urllib.error.HTTPError as e:
        raise Stop(f"[{stage}] 失败：HTTP {e.code}{'，没有这篇文章或这个版本' if e.code == 404 else ''}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise Stop(f"[{stage}] 失败：网络错误 {type(e).__name__}") from None
    if len(data) > LIMIT:
        raise Stop(f"[{stage}] 失败：内容超过 {LIMIT // 1_000_000}MB")
    return data


def get_entry(stage, url, slug):
    raw = get(stage, url)
    try:
        entry = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise Stop(f"[{stage}] 失败：返回内容不是 JSON") from None
    if not isinstance(entry, dict) or entry.get("slug") != slug:
        raise Stop(f"[{stage}] 失败：返回的不是这篇文章")
    return raw, entry


def parse_link(link):
    u = urllib.parse.urlsplit(link)
    m = re.fullmatch(rf"/writings/({SLUG})/?", u.path)
    if f"{u.scheme}://{u.netloc}" != SITE or not m:
        raise Stop(f"[链接] 应为 {SITE}/writings/essay-… 形式的文章链接")
    v = urllib.parse.parse_qs(u.query).get("version", [None])[-1]
    if v is not None and not re.fullmatch(r"[1-9]", v):
        raise Stop("[链接] version 参数不是有效的版本号")
    return m[1], m[2], v and int(v)


# ---------- 网页正文 → article.md ----------

def end_of_span(s, start):
    """从 start 处的 <span 开始，找到与它配对的 </span> 之后的位置。"""
    depth = 0
    for m in re.compile(r"<span\b|</span>").finditer(s, start):
        depth += 1 if m[0] == "<span" else -1
        if not depth:
            return m.end()
    raise Stop("[转换] 公式的标签不配对")


def each_formula(s, opening, make):
    """把 s 里每个以 opening 开头的 span 整体换成 make(片段)。"""
    out, pos = "", 0
    while (i := s.find(opening, pos)) >= 0:
        end = end_of_span(s, i)
        out += s[pos:i] + make(s[i:end])
        pos = end
    return out + s[pos:]


KATEX = '<span class="katex">'


def tidy(s):
    return re.sub(r"[ \t\r\n\f]+", " ", s).strip()


def safe_url(u):
    """编码会打断 Markdown 链接写法的字符，不改变网址指向。"""
    return re.sub(r'[\s()<>"*\[\]]', lambda m: urllib.parse.quote(m[0], safe=""), u)


class Converter(HTMLParser):
    """只认识下面这些标签、属性和样式，遇到别的就停。"""

    ALIGN = r"text-align:(left|center|right|justify);?"
    WEIGHT = r"font-weight:(400|700);?"
    TAGS = {
        "p": {"id", "style"}, "h2": {"id", "style"}, "h3": {"id", "style"}, "h4": {"id", "style"},
        "ul": set(), "ol": set(), "li": {"style"}, "div": set(),
        "strong": set(), "b": set(), "em": set(), "i": set(), "span": {"style", "class"}, "a": {"href", "rel", "target"},
        "table": set(), "caption": set(), "thead": set(), "tbody": set(), "tr": set(), "th": {"scope"}, "td": set(),
    }
    BLOCKS = {"p", "h2", "h3", "h4", "li", "caption", "th", "td"}
    INSIDE = {"li": ("ul", "ol"), "caption": ("table",), "th": ("tr",), "td": ("tr",), "tr": ("thead", "tbody", "table"), "thead": ("table",), "tbody": ("table",)}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.stack, self.block, self.runs = [], [], None, []
        self.items, self.seen, self.notes = [], "", set()
        self.rows, self.formulas = [], []

    def fail(self, what):
        raise Stop(f"[转换] 不认识的结构：{what}，位置在“{tidy(self.seen)[-20:] or '正文开头'}”之后")

    def handle_starttag(self, tag, attrs):
        if tag not in self.TAGS:
            self.fail(f"<{tag}>")
        attrs = dict(attrs)
        if extra := set(attrs) - self.TAGS[tag]:
            self.fail(f"<{tag}> 的属性 {'、'.join(sorted(extra))}")
        parent = self.stack[-1][0] if self.stack else None
        style = (attrs.get("style") or "").replace(" ", "")
        if attrs.get("class") not in (None, "katex-display"):
            self.fail(f"<{tag}> 的类别 {attrs['class']}")
        bold = "b" if tag in ("strong", "b") else "i" if tag in ("em", "i") else ""
        if style:
            m = re.fullmatch(self.WEIGHT if tag == "span" else self.ALIGN, style)
            if not m:
                self.fail(f"<{tag}> 的样式 {style}")
            bold = "b" if m[1] == "700" else ""
            if m[1] in ("center", "right"):
                self.notes.add("原文有居中或靠右的段落，排版时改成了左对齐")
        if tag in self.BLOCKS:
            if self.block or (parent not in self.INSIDE[tag] if tag in self.INSIDE else parent not in (None, "div")):
                self.fail(f"<{parent}> 里的 <{tag}>")
            self.block, self.runs = tag, []
        elif tag in ("ul", "ol", "div", "table", "thead", "tbody", "tr"):
            if self.block or (parent not in self.INSIDE[tag] if tag in self.INSIDE else parent not in (None, "div")):
                self.fail(f"<{parent}> 里的 <{tag}>")
            if tag == "tr":
                self.rows.append([])
        elif not self.block:
            self.fail(f"段落外的 <{tag}>")
        href = None
        if tag == "a":
            href = attrs.get("href") or ""
            if not re.match(r"https?://", href) or any(h for _, _, h in self.stack):
                self.fail(f"链接 {href[:60] or '（空）'}")
        self.stack.append((tag, bold, href))

    def handle_startendtag(self, tag, attrs):
        self.fail(f"<{tag}/>")

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1][0] != tag:
            self.fail(f"没有配对的 </{tag}>")
        self.stack.pop()
        if tag in self.BLOCKS:
            self.close_block()
        elif tag in ("ul", "ol"):
            if self.items:
                self.out.append("\n".join(f"{'-' if tag == 'ul' else f'{i}.'} {x}" for i, x in enumerate(self.items, 1)))
            self.items = []
        elif tag == "table":
            if not self.rows or len({len(r) for r in self.rows}) != 1:
                self.fail("各行列数不同的表格")
            lines = ["| " + " | ".join(r) + " |" for r in self.rows]
            self.out.append("\n".join([lines[0], "|" + " --- |" * len(self.rows[0]), *lines[1:]]))
            self.rows = []

    def handle_data(self, data):
        if not self.block:
            if data.strip():
                self.fail(f"段落外的文字“{data.strip()[:20]}”")
            return
        self.seen += data
        marks = {b for _, b, _ in self.stack if b}
        if self.block[0] in "ht" and self.block != "td" or self.block == "caption":  # 标题和表头本来就是粗体
            marks.discard("b")
        if len(marks) > 1:
            self.fail("又粗又斜的文字")
        bold = "".join(marks)
        href = next((h for _, _, h in self.stack if h), None)
        if self.runs and self.runs[-1][1:] == (bold, href):
            data = self.runs.pop()[0] + data
        self.runs.append((data, bold, href))

    def other(self, *_):
        self.fail("注释或声明")

    handle_comment = handle_decl = handle_pi = unknown_decl = other

    def close_block(self):
        text = ""
        for s, bold, href in self.runs:
            s = re.sub(r"[ \t\r\n\f]+", " ", s)
            if s.strip() and bold:
                a, core, z = re.fullmatch(r"( *)(.*?)( *)", s, re.S).groups()
                s = a + (f"**{core}**" if bold == "b" else f"*{core}*") + z
            if s.strip() and href:
                s = f"[{s}]({safe_url(href)})"
            text += s
        text = tidy(text)
        if m := re.fullmatch("\ue000(\\d+)\ue001", text):
            if self.block == "p":
                text = rf"\[{self.formulas[int(m[1])]}\]"
        text = re.sub("\ue000(\\d+)\ue001", lambda m: rf"\({self.formulas[int(m[1])]}\)", text)
        if self.block in ("th", "td"):
            if "|" in text:
                self.fail("表格里的竖线符号")
            self.rows[-1].append(text)
        elif text and self.block == "caption":
            self.out.append(f"#### {text}")
        elif text and self.block == "li":
            self.items.append(text)
        elif text:
            self.out.append("#" * int(self.block[1]) + " " + text if self.block[0] == "h" else text)
        self.block = None


def convert(source):
    c = Converter()

    def formula(piece):
        tex = re.findall(r'<annotation encoding="application/x-tex">([^<]*)</annotation>', piece)
        if len(tex) != 1:
            raise Stop("[转换] 不认识的公式写法")
        c.formulas.append(tidy(html.unescape(tex[0])))
        return f"\ue000{len(c.formulas) - 1}\ue001"

    c.feed(each_formula(source, KATEX, formula))
    c.close()
    if c.stack:
        c.fail(f"没有闭合的 <{c.stack[-1][0]}>")
    if not c.out:
        raise Stop("[转换] 正文是空的")
    return "\n\n".join(c.out), sorted(c.notes)


# ---------- 逐字比对：两侧各自取出 (类型, 文字, 加粗文字, 链接)，不经过上面的转换器 ----------

def strip_tags(s):
    return tidy(html.unescape(re.sub(r"<[^>]+>", "", s)))


def mathml_text(piece):
    """按 MathML 写出公式的结构：分数 ⟦上/下⟧，下标 _⟨⟩，上标 ^⟨⟩。"""
    def walk(e):
        tag, kids = e.tag.split("}")[-1], list(e)
        if tag in ("annotation", "mspace"):
            return ""
        if tag in ("mi", "mn", "mo", "mtext"):
            return e.text or ""
        got = [walk(k) for k in kids]
        if tag in ("math", "semantics", "mrow", "mstyle"):
            return "".join(got)
        if tag == "mfrac":
            return f"⟦{got[0]}/{got[1]}⟧"
        if tag in ("msub", "msup"):
            return f"{got[0]}{'_' if tag == 'msub' else '^'}⟨{got[1]}⟩"
        if tag == "msubsup":
            return f"{got[0]}_⟨{got[1]}⟩^⟨{got[2]}⟩"
        raise Stop(f"[逐字比对] 不认识的公式结构 {tag}")

    return html.escape(re.sub(r"[\s\u2061\u200b]", "", walk(ET.fromstring(re.search(r"<math\b.*</math>", piece, re.S)[0]))))


def rendered_math(piece):
    """从排好版的公式按样式还原出同样的写法。"""
    def walk(e):
        got, style = (e.text or "") + "".join(walk(k) + (k.tail or "") for k in e), e.get("style")
        if style == build.FRAC:
            return f"⟦{walk(e[0])}/{walk(e[1])}⟧"
        return f"_⟨{got}⟩" if e.tag == "sub" else f"^⟨{got}⟩" if e.tag == "sup" else got

    return html.escape(re.sub(r"\s", "", walk(ET.fromstring(piece))))


def source_blocks(source):
    source = each_formula(source, KATEX, mathml_text)
    out, marker, count, rest, pos = [], "", 0, "", 0
    for m in re.finditer(r"<(ul|ol)\b[^>]*>|<(p|h\d|li|caption|th|td)\b[^>]*>(.*?)</\2>", source, re.S):
        rest += source[pos:m.start()]
        pos = m.end()
        if m[1]:
            marker, count = m[1], 0
            continue
        kind, inner = m[2], m[3]
        if not strip_tags(inner):
            continue
        if kind == "li":
            count += 1
            kind = "li •" if marker == "ul" else f"li {count}."
        kind = {"caption": "h4", "th": "td"}.get(kind, kind)
        bold = "" if kind[0] == "h" or m[2] == "th" else "".join(
            strip_tags(b[1] or b[2]) for b in re.finditer(r'<(?:strong|b)>(.*?)</(?:strong|b)>|<span style="font-weight:\s*700;?">(.*?)</span>', inner, re.S)
        ) + "".join("/" + strip_tags(b) for b in re.findall(r"<(?:em|i)>(.*?)</(?:em|i)>", inner, re.S))
        urls = [safe_url(html.unescape(u)) for u in re.findall(r'<a\b[^>]*?href="([^"]*)"', inner)]
        out.append((kind, strip_tags(inner), re.sub(r"\s", "", bold), urls))
    if left := strip_tags(rest + source[pos:]):
        out.append(("段落外", left, "", []))
    return out


def rendered_blocks(rendered):
    heads = {s: f"h{n}" for n, s in build.H.items()}
    rendered = rendered.replace(f'{build.MATHGAP}<span style="{build.MATH}">', f'<span style="{build.MATH}">')
    rendered = each_formula(rendered, f'<span style="{build.MATH}">', rendered_math)
    body, _, refs = rendered.partition(f'<section style="{build.REFS}">')
    urls = {int(n): html.unescape(u) for n, u in re.findall(r">\[(\d+)\] ([^<]*)</p>", refs)}
    out = []
    for tag, style, inner in re.findall(r'<(p|td) style="([^"]*)">(.*?)</\1>', body, re.S):
        kind = "td" if tag == "td" else heads.get(style, "p")
        if style == build.ITEM:
            mark, inner = re.fullmatch(r"<span [^>]*>(.*?)</span>(.*)", inner, re.S).groups()
            kind = f"li {mark}"
        sup = rf'<sup style="{re.escape(build.SUP)}">\[(\d+)\]</sup>'
        cited = [urls.get(int(n), "缺少网址") for n in re.findall(sup, inner)]
        inner = re.sub(sup, "", inner)
        text = strip_tags(inner)
        if not text:
            continue
        bold = text if style == build.KEY else "/" + text if style == build.LEAD else "".join(
            strip_tags(b) for b in re.findall(r"<strong [^>]*>(.*?)</strong>", inner, re.S)) + "".join("/" + strip_tags(b) for b in re.findall(r"<em>(.*?)</em>", inner, re.S))
        out.append((kind, text, "" if kind[0] == "h" else re.sub(r"\s", "", bold), cited))
    return out


def compare(source, rendered):
    """返回 (段落数, 字数, 差异说明列表)。只忽略段首段尾空白、连续空格、空段落和对齐方式。"""
    a, b = source_blocks(source), rendered_blocks(rendered)
    show = lambda bs: " / ".join(f"<{k}>{t}" + (f"（加粗：{s}）" if s else "") + (f"（链接：{' '.join(u)}）" if u else "") for k, t, s, u in bs)
    key = lambda bs: [json.dumps(x, ensure_ascii=False) for x in bs]
    ops = difflib.SequenceMatcher(None, key(a), key(b), autojunk=False).get_opcodes()
    diffs = [f"原文[{show(a[i:j])}]\n  排版[{show(b[k:l])}]" for op, i, j, k, l in ops if op != "equal"]
    return len(a), sum(len(re.sub(r"\s", "", t)) for _, t, _, _ in a), diffs


def compare_pdf(data, removed, rendered, moved=()):
    """PDF 除去 removed 后的文字与排版结果逐字比对，返回 (字数, 差异说明列表)。忽略空白、全半角和列表圆点。"""
    body = rendered.partition(f'<section style="{build.REFS}">')[0]
    body = re.sub(rf'<sup style="{re.escape(build.SUP)}">\[\d+\]</sup>', "", body)
    body = re.sub(rf'<p style="{re.escape(build.NOTEHEAD)}">.*?</p>|<span style="{re.escape(build.NOTEURL)}">.*?</span>', "", body)
    if wrong := pdf.misplaced(data, removed):
        return 0, [f"第 {wrong[0]} 页的“{wrong[1]}”被当成了页眉页脚，但它夹在正文中间"]
    a = pdf.norm(pdf.source_text(data, removed, moved))
    b = pdf.norm(html.unescape(re.sub(r"<[^>]+>", "", body)))
    drawn = lambda s: re.sub("[•☐]", "", s)  # 圆点和勾选框在 PDF 里是图形
    a, b = drawn(a), drawn(b)
    if a == b:
        return len(a), []
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    return len(a), [f"PDF[{a[i:j]}]  排版[{b[k:l]}]  位置在“{a[max(0, i - 10):i]}”之后" for op, i, j, k, l in ops if op != "equal"]


# ---------- 命令 ----------

def record(meta, entry, version, latest, notes, removed):
    today = datetime.date.today().isoformat()
    title, url = meta["title"], meta["source_url"]
    dated = f"原文日期 {entry.get('date', '未标')}"
    if version > 1:
        dated += f"，第 {version} 版日期 {entry.get(f'version{version}Date', '未标')}"
    edition = f"第 {version} 版（网站共 {latest} 版）" if latest > 1 else "网站只有一版"
    ai = f"网站署名为“{entry['author']}”"
    if version > 1:
        ai += "，网页把这一版标为“AI-assisted rewrite”（AI 辅助改写）"
    kind = "PDF" if entry["format"] == "pdf" else "网页正文"
    same = "转换后逐字一致"
    if removed:
        same += f"。去掉了页眉页脚和首页的标题、署名，共 {len(removed)} 处，逐条列在 source/removed.json"
    if "](http" in re.split(r"\n\n\[\^", meta["body"])[0]:
        same += "。文中链接改为编号，网址列在文末"
    lines = [
        "# 导入记录", "",
        f"- 标题：{title}",
        f"- 来源：{url} （{kind}，{edition}，{dated}，{today} 抓取）",
        f"- 作者：公众号署名“{meta['author']}”；网站署名为“{entry['author']}”",
        "- 授权：待填写",
        f"- AI 参与：{ai}，发表时须声明",
        f"- 与原文比对：{same}",
        *[f"- 排版取舍：{n}" for n in notes],
        "- 导入：未导入", "- 发表：未发表", "",
        "## 待作者确认", "",
        "- 是否已通读定稿", "- 署名用法", "- 摘要和封面是否适合这一版", "",
    ]
    return "\n".join(lines)


def saved_versions(articles, short):
    """这篇已经抓取过的各个版本：[(文件夹, 版本号)]。"""
    out = []
    for p in sorted(articles.glob("*/*")):
        if p.name.split("-")[0] == short and (p / "article.md").is_file():
            m = re.search(r"^source_url: \S+\?version=(\d+)$", (p / "article.md").read_text("utf-8"), re.M)
            out.append((p, int(m[1]) if m else 1))
    return out


def from_html(chosen):
    source = chosen.get("html")
    if chosen.get("format") != "html" or not isinstance(source, str):
        raise Stop("[取正文] 失败：返回里没有网页正文")
    body, notes = convert(source)
    try:
        paragraphs, chars, diffs = compare(source, build.render(body))
    except (SystemExit, IndexError, TypeError, AttributeError) as e:
        raise Stop(f"[逐字比对] 失败：转换出的正文无法排版（{type(e).__name__}：{e}）") from None
    if diffs:
        raise Stop("[逐字比对] 不一致，没有写入文件。常见原因是原文含有 * # > ` 等排版符号\n" + "\n".join(diffs[:5]))
    print(f"[逐字比对] 通过：{paragraphs} 段，{chars} 字，加粗和链接也一致")
    return body, notes


def from_pdf(data, title, alt):
    try:
        got = pdf.convert(data, title)
        if got.cover_inside and alt is not None:  # PDF 首页的大图就是网站配图
            got.body = f"![{re.sub(r'[^\w，。、；：？！“”（） .,-]', '', alt)}](./images/card.jpg)\n\n{got.body}"
        chars, diffs = compare_pdf(data, got.removed, build.render(got.body), got.moved)
    except pdf.PdfError as e:
        raise Stop(f"[读取 PDF] 失败：{e}") from None
    except SystemExit as e:
        raise Stop(f"[逐字比对] 失败：转换出的正文无法排版（{e}）") from None
    if diffs:
        raise Stop(f"[逐字比对] 有 {len(diffs)} 处不一致，没有写入文件\n" + "\n".join(d[:200] for d in diffs[:5]))
    print(f"[逐字比对] 通过：{chars} 字")
    return got


def fetch(link, version=None, name=None, articles=REPO / "articles", site=SITE, other_versions=False, progress=None):
    """other_versions=True 时，同一篇的不同版本可以各存一份；同一版本始终不重复抓。"""
    slug, short, in_link = parse_link(link)
    if name and not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
        raise Stop("[链接] --name 只能用小写字母、数字和连字符")
    folder = f"{short}-{name}" if name else short

    api = f"{site}/api/writings/{slug}"
    raw, entry = get_entry("取文章信息", api, slug)
    if entry.get("format") not in ("html", "pdf"):
        raise Stop(f"[取文章信息] 这篇是 {entry.get('format')} 格式，只处理网页和 PDF")
    if not str(entry.get("language", "")).startswith("zh"):
        raise Stop(f"[取文章信息] 这篇的语言是 {entry.get('language')}，只处理中文文章")
    latest = max([1] + [int(m[1]) for k, v in entry.items() if v and (m := re.fullmatch(r"version(\d+)Date", k))])
    version = version or in_link or latest
    if not 1 <= version <= latest:
        raise Stop(f"[选版本] 没有第 {version} 版，网站上最新的是第 {latest} 版")
    print(f"[选版本] 第 {version} 版，网站共 {latest} 版")
    old = [p for p, v in saved_versions(articles, short) if v == version or not other_versions]
    if old := old or [p for p in articles.glob("*/*") if p.name == folder]:
        raise Stop(f"[写入] 这篇已有文件夹 {old[0].parent.name}/{old[0].name}，没有改动")
    files, chosen = {"meta.json": raw}, entry
    if version > 1:
        raw, chosen = get_entry("取正文", f"{api}?version={version}", slug)
        if chosen.get("edition") != version:
            raise Stop(f"[取正文] 失败：要的是第 {version} 版，返回的是第 {chosen.get('edition')} 版")
        files[f"version-{version}.json"] = raw

    author = AUTHORS.get(entry.get("author"))
    if not author:
        raise Stop(f"[取文章信息] 没见过的署名“{entry.get('author')}”，请先在 AUTHORS 里写明公众号署名")
    title, digest = tidy(chosen.get("title") or ""), tidy(entry.get("abstract") or entry.get("introduction") or "")
    if not title or not digest:
        raise Stop("[取文章信息] 失败：缺少标题或摘要")

    picture = entry.get("illustration") or {}
    art, removed, moved = picture.get("url"), [], []
    if chosen.get("format") == "pdf":
        if chosen.get("pdfUrl") != f"/api/writings/{slug}/pdf":
            raise Stop("[取 PDF] 失败：PDF 地址不是预期的形式")
        data = get("取 PDF", site + chosen["pdfUrl"], progress)
        got = from_pdf(data, title, (picture.get("alt") or "") if art else None)
        body, notes, removed, moved = got.body, got.notes, got.removed, got.moved
        files |= {"article.pdf": data, "removed.json": json.dumps(removed, ensure_ascii=False).encode(), **({"moved.json": json.dumps(moved).encode()} if moved else {}), **got.images}
    else:
        body, notes = from_html(chosen)

    if art:
        m = re.fullmatch(rf"/api/writings/{slug}/assets/[\w-]+\.(webp|png|jpe?g)", art)
        if not m:
            raise Stop("[取配图] 失败：图片地址不是预期的形式")
        blob = get("取配图", site + art)
        try:
            Image.open(io.BytesIO(blob)).verify()
        except Exception:
            raise Stop("[取配图] 失败：返回内容不是能识别的图片") from None
        files[f"card.{m[1]}"] = blob

    url = f"{SITE}/writings/{slug}" + (f"?version={version}" if version > 1 else "")
    meta = {"title": title, "author": author, "cover": "./images/card.jpg", "source_url": url, "digest": digest}
    front = "".join(f"{k}: {v}\n" for k, v in meta.items())
    note = record({**meta, "body": body}, entry, version, latest, notes, removed)

    root = articles / "xiangenhu" / folder
    (root / "source").mkdir(parents=True)
    for n, data in files.items():
        (root / "source" / n).write_bytes(data)
    (root / "article.md").write_text(f"---\n{front}---\n\n{body}\n", "utf-8")
    (root / "导入记录.md").write_text(note, "utf-8")
    print(f"[写入] 完成：{root}")
    for n in notes:
        print("提示：" + n)
    if not art:
        print("提示：这篇没有配图，请自备一张放到 source/card.jpg")
    for k, limit in (("title", 32), ("digest", 120)):
        if len(meta[k]) > limit:
            print(f"提示：{k} 有 {len(meta[k])} 字，超过 {limit} 字，请先在 article.md 里缩短")
    return root


def check(root):
    saved = sorted((root / "source").glob("version-*.json")) or [root / "source/meta.json"]
    draft = root / "draft.html"
    if not saved[-1].is_file() or not draft.is_file():
        raise Stop("[逐字比对] 缺少 source/ 里的原文或 draft.html，请先抓取并运行 build.py")
    if draft.stat().st_mtime < (root / "article.md").stat().st_mtime:
        raise Stop("[逐字比对] draft.html 比 article.md 旧，请先运行 build.py")
    source = json.loads(saved[-1].read_text("utf-8")).get("html")
    if not source and (root / "source/removed.json").is_file():
        moved = root / "source/moved.json"
        chars, diffs = compare_pdf((root / "source/article.pdf").read_bytes(), json.loads((root / "source/removed.json").read_text("utf-8")), draft.read_text("utf-8"),
                                   json.loads(moved.read_text("utf-8")) if moved.is_file() else [])
        if diffs:
            raise Stop(f"[逐字比对] 有 {len(diffs)} 处差异，请逐处确认\n" + "\n".join(diffs))
        return print(f"[逐字比对] 通过：{chars} 字")
    if not source:
        raise Stop("[逐字比对] 这篇是手工整理的 PDF，请用 check_pdf.py")
    paragraphs, chars, diffs = compare(source, draft.read_text("utf-8"))
    if diffs:
        raise Stop(f"[逐字比对] 有 {len(diffs)} 处差异，请逐处确认\n" + "\n".join(diffs))
    print(f"[逐字比对] 通过：{paragraphs} 段，{chars} 字，加粗和链接也一致")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("link")
    f.add_argument("--version", type=int)
    f.add_argument("--name")
    sub.add_parser("check").add_argument("root", type=Path)
    a = ap.parse_args()
    if a.cmd == "fetch":
        fetch(a.link, a.version, a.name)
    else:
        check(a.root.resolve())


if __name__ == "__main__":
    try:
        main()
    except Stop as e:
        print(e, file=sys.stderr)
        sys.exit(1)
