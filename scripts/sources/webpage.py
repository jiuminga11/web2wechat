"""把一个单独的网页文件（.html）转成文章。不联网，也不运行网页里的脚本。

  python3 -I webpage.py add <网页文件>       生成 articles/upload/<编号>/
  python3 -I webpage.py check <文章目录>     运行 build.py 之后，把 draft.html 与原网页逐字比对

优先保留正文的安全样式。按钮、隐藏文字、重复的标题和正文区以外的内容另记，文字对不上就停止。
"""
import base64
import binascii
import datetime
import difflib
import hashlib
import html
import importlib.util
import io
import json
import re
import sys
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image, ImageDraw

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("build", REPO / "scripts/build.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)

LIMIT = 30_000_000
DETAIL = 30_000  # 字数超过这个数时不逐处列出差异，否则可能要算很久
Image.MAX_IMAGE_PIXELS = 40_000_000
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
SILENT = {"script", "style", "template", "noscript", "head", "title"}  # 本来就不显示
BLOCK = {"address", "article", "aside", "blockquote", "body", "center", "dd", "details", "dialog", "div", "dl", "dt", "fieldset", "figcaption", "figure",
         "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup", "html", "li", "main", "nav", "ol", "p", "pre", "section", "summary",
         "table", "ul", "tbody", "thead", "tfoot", "tr", "td", "th", "caption"}
CONTROLS = {"button": "按钮", "textarea": "输入框", "select": "输入框", "input": "输入框", "nav": "菜单", "option": "输入框"}
EMBEDS = {"iframe", "audio", "object", "embed", "canvas"}
EXT = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}


class Stop(Exception):
    pass


def norm(s):
    return re.sub(r"[\s\u200b\u00ad\ufeff\u2060]", "", unicodedata.normalize("NFKC", s))


def tidy(s):
    return re.sub(r"[\s\u200b\ufeff]+", " ", s.replace("\u3000", "\ue002")).replace("\ue002", "\u3000").strip()


# ---------- 网页 → 树 ----------

@dataclass(eq=False)
class Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    parent: object = None
    kids: list = field(default_factory=list)
    text: str = ""
    index: int = -1  # 第几段文字，供比对时对号

    def path(self):
        n = self
        while n:
            yield n
            n = n.parent


class Tree(HTMLParser):
    CLOSES = {"li": {"li"}, "td": {"td", "th"}, "th": {"td", "th"}, "tr": {"td", "th", "tr"}, "dt": {"dt", "dd"}, "dd": {"dt", "dd"}, "option": {"option"}}
    WALLS = {"li": {"ul", "ol"}, "td": {"tr", "table"}, "th": {"tr", "table"}, "tr": {"table"}, "dt": {"dl"}, "dd": {"dl"}, "option": {"select"}}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = self.now = Node("#root")
        self.css, self.count = [], 0

    def up_to(self, tags, walls):
        n = self.now
        while n.parent and n.tag not in walls:
            if n.tag in tags:
                self.now = n.parent
                return
            n = n.parent

    def handle_starttag(self, tag, attrs):
        if tag in self.CLOSES:
            self.up_to(self.CLOSES[tag], self.WALLS[tag])
        elif tag in BLOCK:
            self.up_to({"p"}, BLOCK - {"p"} | {"button"})
        n = Node(tag, {k: v or "" for k, v in attrs}, self.now)
        self.now.kids.append(n)
        if tag not in VOID:
            self.now = n

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and any(n.tag == "svg" for n in self.now.path()):
            self.now = self.now.parent  # 只有 SVG 里的自闭合写法有效

    def handle_endtag(self, tag):
        n = self.now
        while n.parent and n.tag != tag:
            n = n.parent
        if n.parent:
            self.now = n.parent

    def handle_data(self, data):
        if self.now.tag == "style" and not any(n.tag == "noscript" for n in self.now.path()):
            self.css.append(data)
        n = Node("#text", {}, self.now, text=data)
        n.index, self.count = self.count, self.count + 1
        self.now.kids.append(n)


def texts(node):
    if node.tag == "#text":
        yield node
    for k in node.kids:
        yield from texts(k)


def content(node):
    return tidy(" ".join(t.text for t in texts(node)))


# ---------- 样式表：把常见选择器作用到的样式转成行内样式 ----------

class Styles:
    PART = re.compile(r"(\*|[a-zA-Z][\w-]*)|\.([\w-]+)|#([\w-]+)|\[([\w-]+)(?:=[\"']?([^\"'\]]*)[\"']?)?\]")

    def __init__(self, css):
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        self.rules = []
        self.variables = {}
        self.partial = False
        for sel, body in self.top_level(css):
            if sel in (':root', 'html', 'body'):
                for key, value in re.findall(r'(--[\w-]+)\s*:\s*([^;]+)', body):
                    if len(value) <= 200:
                        self.variables[key] = value.strip()
                if sel == ':root':
                    sel = 'html'
            for s in sel.split(","):
                chain = self.selector(s.strip())
                if chain:
                    self.rules.append((self.weight(chain), len(self.rules), chain, body))
                else:
                    self.partial = True
        self.rules.sort(key=lambda r: r[:2])

    @staticmethod
    def top_level(css):
        """逐条给出规则，跳过 @media 等有条件的部分。"""
        i = 0
        while (a := css.find("{", i)) >= 0:
            depth, b = 1, a + 1
            while b < len(css) and depth:
                depth += (css[b] == "{") - (css[b] == "}")
                b += 1
            sel = css[i:a].split(";")[-1].strip()
            if not sel.startswith("@"):
                yield sel, css[a + 1 : b - 1]
            i = b

    def selector(self, s):
        """拆成 [(与上一级的关系, 条件列表)]；含伪类等不认识的写法时返回空。"""
        chain, rel = [], " "
        for piece in re.sub(r"\s*>\s*", " > ", s).split():
            if piece == ">":
                rel = ">"
                continue
            parts = list(self.PART.finditer(piece))
            if not parts or "".join(m[0] for m in parts) != piece:
                return []
            chain.append((rel, [m.groups() for m in parts]))
            rel = " "
        return chain

    @staticmethod
    def weight(chain):
        parts = [p for _, ps in chain for p in ps]
        return sum(bool(p[2]) for p in parts), sum(bool(p[1] or p[3]) for p in parts), sum(bool(p[0]) and p[0] != "*" for p in parts)

    @staticmethod
    def fits(node, parts):
        for tag, cls, ident, attr, value in parts:
            if tag and tag not in ("*", node.tag) or cls and cls not in node.attrs.get("class", "").split() or ident and ident != node.attrs.get("id"):
                return False
            if attr and (attr not in node.attrs or value is not None and value != node.attrs[attr]):
                return False
        return True

    def match(self, node, chain):
        if not self.fits(node, chain[-1][1]):
            return False
        candidates = {node}
        for i in range(len(chain) - 2, -1, -1):
            parents = set()
            for n in candidates:
                if n.parent and chain[i+1][0] == ">":
                    parents.add(n.parent)
                elif n.parent:
                    parents.update(n.parent.path())
            candidates = {n for n in parents if self.fits(n, chain[i][1])}
            if not candidates:
                return False
        return True

    def look(self, node):
        out, important = {}, set()
        rules = [body for _, _, chain, body in self.rules if self.match(node, chain)]
        for body in [*rules, node.attrs.get('style', '')]:
            for decl in body.split(';'):
                key, sep, value = decl.partition(':')
                key = key.strip().lower()
                if len(decl) > 1000:
                    self.partial = True
                    continue
                if not sep or not re.fullmatch(r'[a-z][a-z-]*', key):
                    continue
                value, priority = re.subn(r'\s*!important\s*$', '', value.strip(), flags=re.I)
                if priority:
                    important.add(key)
                elif key in important:
                    continue
                out.pop(key, None)
                out[key] = re.sub(r'var\((--[\w-]+)(?:,\s*([^()]+))?\)', lambda m: self.variables.get(m[1], m[2] or m[0]), value)
        return out


# ---------- 图片 ----------

def data_url(url):
    m = re.match(r"data:([\w/+.-]*)((?:;[\w=.-]+)*),", url)
    if not m:
        return None, b""
    raw = url[m.end() :]
    try:
        return m[1].lower(), base64.b64decode(re.sub(r"\s", "", urllib.parse.unquote(raw))) if ";base64" in m[2] else urllib.parse.unquote_to_bytes(raw)
    except (ValueError, binascii.Error):
        return m[1].lower(), b""


def draw_svg(raw):
    """把只由直线色块组成的 SVG（常见的二维码）画成 PNG。其他 SVG 返回 None。"""
    if len(raw) > 2_000_000 or b"<!ENTITY" in raw or b"<!DOCTYPE" in raw:
        return None
    try:
        root = ET.fromstring(raw)
        x0, y0, w, h = map(float, re.split(r"[\s,]+", root.get("viewBox", "").strip()))
    except (ET.ParseError, ValueError):
        return None
    if not 0 < max(w, h) <= 4000 or not 0.2 < w / h < 5:
        return None
    scale = max(1, round(740 / max(w, h)))
    img = Image.new("RGB", (round(w * scale), round(h * scale)), "white")
    pen = ImageDraw.Draw(img)

    def paint(points, fill):
        if len(points) > 2:
            xs, ys = [(p[0] - x0) * scale for p in points], [(p[1] - y0) * scale for p in points]
            box = min(xs), min(ys), max(xs), max(ys)
            slanted = any(xs[i] != xs[i - 1] and ys[i] != ys[i - 1] for i in range(len(xs)))
            if slanted or any(x not in box[::2] or y not in box[1::2] for x, y in zip(xs, ys)):
                raise ValueError  # 不是横平竖直的方块
            if box[2] > box[0] and box[3] > box[1]:
                pen.rectangle((round(box[0]), round(box[1]), round(box[2]) - 1, round(box[3]) - 1), fill=fill)

    def walk(e, fill, stroke):
        tag = e.tag.split("}")[-1]
        style = dict(re.findall(r"(fill|stroke)\s*:\s*([^;]+)", e.get("style", "")))
        fill, stroke = style.get("fill") or e.get("fill") or fill, style.get("stroke") or e.get("stroke") or stroke
        if e.get("transform") or e.get("opacity") or e.get("class") or tag not in ("svg", "g", "path", "rect", "title", "desc", "metadata", "defs") or tag == "defs" and len(e):
            raise ValueError
        if tag in ("path", "rect") and stroke != "none":
            raise ValueError
        if tag == "rect":
            num = lambda k: float(e.get(k, 0) if e.get(k) != "100%" else (w if k == "width" else h))
            if e.get("rx") or e.get("ry"):
                raise ValueError
            x, y, a, b = num("x"), num("y"), num("width"), num("height")
            if fill != "none":
                paint([(x, y), (x + a, y), (x + a, y + b), (x, y + b)], fill)
        elif tag == "path" and fill != "none":
            toks = re.findall(r"[A-Za-z]|[+-]?(?:\d+\.?\d*|\.\d+)", e.get("d", ""))
            i, cmd, x, y, pts = 0, "", 0.0, 0.0, []
            while i < len(toks):
                if toks[i].isalpha():
                    cmd, i = toks[i], i + 1
                    if cmd in "zZ":
                        paint(pts, fill)
                        x, y = pts[0] if pts else (x, y)
                        pts = []
                        continue
                rel = cmd.islower()
                if cmd in "mMlL" and cmd:
                    a, b = float(toks[i]), float(toks[i + 1])
                    i += 2
                    x, y = (x + a, y + b) if rel else (a, b)
                    if cmd in "mM":
                        paint(pts, fill)
                        pts, cmd = [], "l" if rel else "L"
                elif cmd in "hHvV" and cmd:
                    a, i = float(toks[i]), i + 1
                    x, y = (x + a if rel else a, y) if cmd in "hH" else (x, y + a if rel else a)
                else:
                    raise ValueError
                pts.append((x, y))
            paint(pts, fill)
        for k in e:
            walk(k, fill, stroke)

    try:
        walk(root, "black", "none")
    except (ValueError, IndexError):
        return None
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


# ---------- 树 → article.md ----------

@dataclass
class Page:
    title: str = ""
    author: str = ""
    digest: str = ""
    url: str = ""
    body: str = ""
    cover: str = ""
    covers: list = field(default_factory=list)  # 候选封面；不改变正文图片和顺序
    files: dict = field(default_factory=dict)  # source/ 下的文件名 -> 内容
    removed: list = field(default_factory=list)  # [(原因, 文字, [第几段文字])]
    notes: list = field(default_factory=list)


class Converter:
    def __init__(self, tree):
        self.tree, self.styles = tree, Styles("\n".join(tree.css))
        self.page, self.blocks = Page(), []  # blocks: [(类型, 内容)]
        self.runs, self.mode, self.seen = [], [], {}
        self.first_h1 = True

    def note(self, text):
        if text not in self.page.notes:
            self.page.notes.append(text)

    def remove(self, why, node):
        got = [t for t in texts(node) if t.text.strip() and not any(p.tag in SILENT for p in t.path())]
        if got:
            self.page.removed.append((why, tidy(" ".join(t.text for t in got)), [t.index for t in got]))

    # 段落
    def flush(self):
        runs, self.runs = self.runs, []
        text = self.inline(runs)
        if not text:
            return
        if self.mode and self.mode[-1][0] in ("item", "cell", "heading"):
            self.mode[-1][1].append(text)
        else:
            quote = any(m[0] == "quote" for m in self.mode)
            caption = any(m[0] == "caption" for m in self.mode)
            plain = "".join(r[0] for r in runs)
            self.blocks.append(("quote" if quote else "p", f"*{tidy(plain)}*" if caption and not quote and "[" not in text else text))

    def inline(self, runs):
        parts = []
        for text, bold, italic, url in runs:
            if parts and parts[-1][1:] == [bold, italic, url]:
                parts[-1][0] += text
            else:
                parts.append([text, bold, italic, url])
        heading = bool(self.mode) and self.mode[-1][0] == "heading"
        slant = not any(p[1] and p[0].strip() for p in parts)
        out = ""
        for text, bold, italic, url in parts:
            lead, core, tail = re.fullmatch(r"(\s*)(.*?)(\s*)", text, re.S).groups()
            core = tidy(core)
            if core and not heading:
                if bold:
                    core = f"**{core}**"
                elif italic and slant:
                    core = f"*{core}*"
            if core and url:
                if "[" in core or "]" in core:
                    self.note(f"有一处链接没有保留网址：{url}")
                else:
                    core = f"[{core}]({url})"
            out += (" " if lead else "") + core + (" " if tail else "")
        wide = "\u3000-\u303f\u3400-\u9fff\uff00-\uffef“”‘’"  # 汉字和中文标点之间的空格来自网页换行，去掉
        return re.sub(f"(?<=[{wide}]) (?=[{wide}])", "", tidy(out))

    def link(self, node):
        href = node.attrs.get("href", "").strip()
        if re.match(r"https?://", href):
            return re.sub(r'[\s()<>"*\[\]]', lambda m: urllib.parse.quote(m[0], safe=""), href)
        if href.startswith("mailto:"):
            if urllib.parse.unquote(href[7:].split("?")[0]).lower() not in content(node).lower():
                self.note(f"邮箱链接没有保留：{href[7:]}")
        elif href and not href.startswith(("#", "javascript:")):
            self.note(f"有一处链接指向网页自己的文件，没有保留：{href[:80]}")
        return ""

    # 图片和视频
    def picture(self, src, alt):
        kind, raw = data_url(src)
        if kind is None:
            where = "在别的网站上" if re.match(r"(https?:)?//", src) else "是单独的文件"
            return self.note(f"有一张图片{where}，没有放进来：{src[:80] or '（没有地址）'}")
        key = hashlib.sha256(raw).hexdigest()
        if key not in self.seen:
            if kind.startswith("image/svg"):
                raw = draw_svg(raw)
                if not raw:
                    return self.note("有一张矢量图（SVG）不能转换，没有放进来" + (f"：{alt}" if alt else ""))
            try:
                with Image.open(io.BytesIO(raw)) as img:
                    fmt, size, frames = img.format, img.size, getattr(img, "n_frames", 1)
                    img.load()
            except Exception:
                return self.note("有一张图片读不出来，没有放进来" + (f"：{alt}" if alt else ""))
            if max(size) < 32:
                return self.note("很小的图标没有放进来")
            if fmt not in EXT or frames > 1:
                return self.note(f"有一张{'动图' if frames > 1 else fmt + ' 图片'}不支持，没有放进来" + (f"：{alt}" if alt else ""))
            name = f"img-{len(self.seen) + 1}"
            self.page.files[f"{name}.{EXT[fmt]}"] = raw
            self.seen[key] = (name, size, kind.startswith("image/svg"))
        name, size, drawn = self.seen[key]
        self.flush()
        alt = re.sub(r"[\[\]()\n|]", " ", alt).strip()
        width = ' "240"' if drawn and abs(size[0] - size[1]) < 3 else f' "{size[0]}"' if size[0] < 300 else ""
        self.blocks.append(("image", f"![{alt}](./images/{name}.jpg{width})"))
        return f"./images/{name}.jpg"

    def video(self, node):
        self.remove("视频的备用文字", node)
        srcs = [n.attrs.get("src", "") for n in (node, *node.kids) if n.attrs.get("src")]
        kind, raw = data_url(srcs[0]) if srcs else (None, b"")
        poster = node.attrs.get("poster", "")
        if raw and (kind or "").startswith("video/"):
            n = sum(f.startswith("video-") for f in self.page.files) + 1
            name = f"video-{n}.{'mp4' if kind == 'video/mp4' else 'webm' if 'webm' in kind else 'mov'}"
            self.page.files[name] = raw
            self.note(f"视频 {n}（{len(raw) / 1e6:.1f} MB）不能随草稿一起存。请下载后在公众号后台上传，" + ("替换正文里的视频封面图" if poster else "插到原来的位置"))
        else:
            self.note("有一段视频没有放进来" + (f"：{srcs[0][:80]}" if srcs and kind is None else ""))
        if poster:
            self.picture(poster, node.attrs.get("aria-label") or "视频封面")

    # 遍历
    def walk(self, node, bold=False, italic=False, url="", flexed=False):
        if node.tag == "#text":
            if node.text.strip() or self.runs:
                self.runs.append((re.sub(r"[ \t\r\n\f]+", " ", node.text), bold, italic, url))
            return
        tag = node.tag
        if tag in SILENT:
            return
        if tag == "math" or "katex" in node.attrs.get("class", "") or "MathJax" in node.attrs.get("class", ""):
            raise Stop(f"[转换] 网页里有公式，上传的网页暂不支持公式，位置在“{content(node)[:20]}”")
        look = self.styles.look(node)
        if "hidden" in node.attrs or look.get("display") == "none" or look.get("visibility") == "hidden" or tag == "dialog" and "open" not in node.attrs:
            return self.remove("隐藏的文字", node)
        if tag in CONTROLS:
            return self.remove(CONTROLS[tag], node)
        if tag == "svg" or node.attrs.get("aria-hidden") == "true":
            return self.remove("装饰", node)
        if tag == "video":
            return self.video(node)
        if tag in EMBEDS:
            self.note(f"有嵌入的内容没有放进来（{tag}）" + (f"：{node.attrs['src'][:80]}" if re.match("https?:", node.attrs.get("src", "")) else ""))
            return self.remove("嵌入内容的备用文字", node)
        if tag == "a" and not node.attrs.get("href") and content(node) and not node.attrs.get("name"):
            return self.remove("按钮", node)  # 没有网址的链接，靠脚本起作用
        if tag == "header" and not any(n.tag == "h1" for n in descend(node)) and norm(" ".join(t.text for t in self.visible(node))) in norm(self.page.title):
            return self.remove("与标题重复的页眉", node)
        if tag == "br":
            if self.mode and self.mode[-1][0] in ("item", "cell", "heading"):
                self.runs.append((" ", bold, italic, url))
            else:
                self.flush()
            return
        if tag == "sup" and re.fullmatch(r"\[?\d{1,3}\]?", content(node)):
            self.runs.append((f"^{content(node)}^", False, False, ""))
            return
        if tag == "img":
            return self.picture(node.attrs.get("src", ""), node.attrs.get("alt", ""))
        if tag == "table":
            return self.table(node)

        display = look.get("display", "")
        heading = re.fullmatch(r"h([1-6])", tag)
        inside = bool(self.mode) and self.mode[-1][0] == "heading"
        block = not inside and (tag in BLOCK and not display.startswith("inline") or display in ("block", "flex", "grid", "list-item", "table") or flexed)
        if block:
            self.flush()
        elif inside and display == "block":
            self.runs.append((" ", bold, italic, url))
        depth = len(self.mode)
        if heading or tag == "summary":
            self.mode.append(("heading", []))
        elif tag == "blockquote":
            self.mode.append(("quote", None))
        elif tag == "figcaption":
            self.mode.append(("caption", None))
        elif tag == "li" and block:
            self.mode.append(("item", []))
        bold = bold or tag in ("b", "strong", "dt") or bool(re.search(r"font-weight:\s*(bold|[6-9]00)", node.attrs.get("style", "")))
        italic = italic or tag in ("i", "em", "cite")
        url = self.link(node) if tag == "a" else url
        for k in node.kids:
            self.walk(k, bold, italic, url, "flex" in display or "grid" in display)
        if block:
            self.flush()
        if len(self.mode) > depth:
            kind, got = self.mode.pop()
            text = " ".join(got or [])
            if kind == "heading" and text:
                self.heading(int(heading[1]) if heading else 4, text, node)
            elif kind == "item" and text:
                self.item(node, text)

    def visible(self, node):
        """node 里不属于按钮和装饰的文字。"""
        return [t for t in texts(node) if t.text.strip() and not any(p.tag in CONTROLS or p.tag in SILENT or p.tag == "svg" for p in t.path())]

    def heading(self, level, text, node):
        if level == 1 and self.first_h1:
            self.first_h1 = False
            if norm(text) == norm(self.page.title):
                return self.remove("与标题相同的大标题", node)
        self.blocks.append(("h", "#" * min(max(level, 2), 4) + " " + text))

    def item(self, node, text):
        parent = node.parent
        if parent.tag == "ol":
            n = [k for k in parent.kids if k.tag == "li"].index(node) + int(re.sub(r"\D", "", parent.attrs.get("start", "")) or 1)
            self.blocks.append(("ol", f"{n}. {text}"))
        else:
            self.blocks.append(("ul", f"- {text}"))

    def table(self, node):
        self.flush()
        rows, nested = [], sum(n.tag == "table" for n in descend(node)) > 0
        for tr in (n for n in descend(node) if n.tag == "tr"):
            row = []
            for cell in (k for k in tr.kids if k.tag in ("td", "th")):
                self.mode.append(("cell", []))
                for k in cell.kids:
                    self.walk(k)
                self.flush()
                row.append(" ".join(self.mode.pop()[1]))
                nested = nested or cell.attrs.get("colspan", "1") != "1" or cell.attrs.get("rowspan", "1") != "1"
            if any(row):
                rows.append(row)
        for n in descend(node):
            if n.tag == "caption" and content(n):
                self.blocks.append(("h", f"#### {content(n)}"))
        if not rows:
            return
        if nested or len({len(r) for r in rows}) > 1 or len(rows[0]) < 2 or len(rows) < 2 or any("|" in c for r in rows for c in r):
            if len(rows[0]) > 1:
                self.note("有一个复杂的表格没有保留格子，按行排成了文字")
            self.blocks += [("p", "　".join(c for c in r if c)) for r in rows]
            return
        lines = ["| " + " | ".join(r) + " |" for r in rows]
        self.blocks.append(("table", "\n".join([lines[0], "|" + " --- |" * len(rows[0]), *lines[1:]])))


def descend(node):
    for k in node.kids:
        yield k
        yield from descend(k)


def decode(raw):
    if raw[:3] == b"\xef\xbb\xbf":
        return raw[3:].decode("utf-8", "replace")
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    m = re.search(rb"<meta[^>]+charset=[\"']?\s*([\w-]+)", raw[:4096], re.I)
    for enc in ([m[1].decode()] if m else []) + ["utf-8", "gb18030"]:
        try:
            return raw.decode({"gb2312": "gb18030", "gbk": "gb18030"}.get(enc.lower(), enc))
        except (UnicodeDecodeError, LookupError):
            pass
    raise Stop("[读取网页] 失败：认不出文字编码，请另存为 UTF-8 后再试")


def parse(raw):
    if len(raw) > LIMIT:
        raise Stop(f"[读取网页] 失败：文件超过 {LIMIT // 1_000_000}MB")
    if raw[:4] == b"%PDF" or raw[:2] == b"PK" or b"\0" in raw[:200] and raw[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise Stop("[读取网页] 失败：这不是网页文件，请选 .html 文件")
    text = decode(raw)
    if not re.search(r"<(html|body|p|div|h1|article)\b", text, re.I):
        raise Stop("[读取网页] 失败：这不是网页文件，请选 .html 文件")
    t = Tree()
    t.feed(text)
    t.close()
    return t


def image_role(n):
    """只用明确的元信息，不把周围段落里提到的“封面”误当作图片标签。"""
    label = ' '.join(n.attrs.get(k, '')[:160] for k in ('alt', 'title', 'download', 'class', 'id', 'aria-label', 'data-role'))
    if re.search(r'二维码|海报|头像|图标|水印|qr[-_ ]?code|poster|avatar|logo|icon', label, re.I):
        return 'skip'
    if 'data-cover' in n.attrs or re.search(r'封面|题图|首图|(?:^|[^a-z])cover(?:[^a-z]|$)', label, re.I):
        return 'cover'
    return ''


def select_covers(c, nodes):
    """先看内嵌的封面标记，再看适合 2.35:1 裁剪的横图，最后保留正文原顺序。"""
    candidates = {key: (name, size) for key, (name, size, drawn) in c.seen.items() if not drawn and min(size) >= 300}
    marked, skipped = set(), set()
    extra = 0
    for n in nodes:
        if n.tag == 'meta' and (n.attrs.get('property') or n.attrs.get('name')) in ('og:image', 'twitter:image'):
            role, src = 'cover', n.attrs.get('content', '')
        elif n.tag in ('img', 'a', 'link'):
            role = 'cover' if n.tag == 'link' and n.attrs.get('rel') == 'image_src' else image_role(n)
            src = n.attrs.get('src' if n.tag == 'img' else 'href', '')
        else:
            continue
        if not role or not src.startswith('data:image/'):
            continue
        kind, raw = data_url(src)
        if not raw or kind not in ('image/jpeg', 'image/jpg', 'image/png', 'image/webp'):
            continue
        key = hashlib.sha256(raw).hexdigest()
        if role == 'skip':
            skipped.add(key)
            continue
        marked.add(key)
        if key in candidates or key in c.seen or extra >= 8:
            continue
        try:
            with Image.open(io.BytesIO(raw), formats=list(EXT)) as img:
                w, h = img.size
                if min(w, h) < 300 or w*h > 12_000_000 or getattr(img, 'n_frames', 1) != 1:
                    continue
                img.load()
                ext = EXT[img.format]
        except (ValueError, OSError, Image.DecompressionBombError):
            continue
        extra += 1
        name = f'option-{extra}'
        c.page.files[f'{name}.{ext}'] = raw
        candidates[key] = name, (w, h)

    def rank(key):
        w, h = candidates[key][1]
        wide = w / h >= 1.25
        return (key not in marked, not wide, abs(w / h - 2.35) if wide else 0)

    for key in sorted((k for k in candidates if k not in skipped), key=rank):
        name, (w, h) = candidates[key]
        if key in marked:
            label = '横版封面' if w > h else '方形封面' if w == h else '竖版封面'
        else:
            label = '正文配图 ' + name.split('-')[-1]
        c.page.covers.append(dict(name=name+'.jpg', label=label, width=w, height=h))
    if c.page.covers:
        c.page.cover = './images/' + c.page.covers[0]['name']
    return c.page


def article_region(root, nodes):
    """只在能确定边界时取独立正文。图片、视频等与 article 并排的网页仍按整页处理。"""
    candidates = [n for n in nodes if n.tag == 'article' and root in n.path()]
    if len(candidates) != 1:
        return root
    post = candidates[0]
    if any(n.tag in ('template', 'noscript', 'head') or 'hidden' in n.attrs for n in post.path()):
        raise Stop('[转换] 正文区被隐藏，请核对原网页')
    for n in descend(root):
        if any(a is post or a.tag in SILENT or a.tag in CONTROLS or a.tag in ('aside', 'header', 'footer', 'h1') or 'hidden' in a.attrs for a in n.path()):
            continue
        if n.tag == 'img' and image_role(n) == 'cover':
            continue
        if n.tag in ('video', 'img', 'audio'):
            return root
        # article 也可能只是小卡片。有区外段落时不要把正文误判成工具栏。
        if n.tag == '#text' and n.text.strip() and not any(a.tag == 'a' or 'info' in a.attrs.get('class','').split() for a in n.path()):
            return root
    return post


def outside(c, node, region):
    """记录明确正文区之外的文字，避免把编辑说明等误作文章内容。"""
    path = set(region.path())
    def walk(n):
        if n is region:
            return
        if n not in path:
            c.remove('正文区以外', n)
            return
        for child in n.kids:
            walk(child)
    walk(node)


def styled_body(c, root, nodes):
    """从解析树构造白名单片段；不透传原标签、选择器、事件或脚本。"""
    layout = build.post_layout
    ignored = set()
    inherited = {'font-family', 'font-size', 'font-weight', 'font-style', 'color', 'line-height', 'text-align', 'letter-spacing', 'word-break', 'overflow-wrap'}
    base = {}
    rem = 16.0
    for ancestor in reversed(list(root.path())[1:]):
        rules = c.styles.look(ancestor)
        if rules.get('display') == 'none' or rules.get('visibility') == 'hidden':
            raise Stop('[转换] 正文区被隐藏，请核对原网页')
        if ancestor.tag == 'html' and (m := re.fullmatch(r'(\d+(?:\.\d+)?)(px|%)', rules.get('font-size',''))):
            rem = float(m[1]) * (0.16 if m[2] == '%' else 1)
        base.update((k, v) for k, v in rules.items() if k in inherited)
        if bg := rules.get('background-color') or rules.get('background'):
            base['background-color'] = bg
    if c.styles.partial or any(n.tag == 'link' and n.attrs.get('rel') == 'stylesheet' for n in nodes) or any('@media' in css for css in c.tree.css):
        c.note('仅保留正文可用的静态样式，不加载外部样式表，不套用交互和媒体查询规则。')

    def walk(n):
        if n.tag == '#text':
            return html.escape(n.text, quote=False)
        if n.tag in SILENT or n.tag in ('meta', 'base', 'link'):
            return ''
        css = c.styles.look(n)
        if 'hidden' in n.attrs or css.get('display') == 'none' or css.get('visibility') == 'hidden':
            c.remove('隐藏的文字', n)
            return ''
        if n.tag in CONTROLS or n.attrs.get('aria-hidden') == 'true':
            c.remove(CONTROLS.get(n.tag, '装饰'), n)
            return ''
        if n.tag == 'h1' and c.first_h1:
            c.first_h1 = False
            if norm(content(n)) == norm(c.page.title):
                c.remove('与标题相同的大标题', n)
                return ''
        if n.tag == 'math' or 'katex' in n.attrs.get('class', '') or 'MathJax' in n.attrs.get('class', ''):
            raise Stop('[转换] 上传的网页暂不支持公式，请核对原文')
        if n.tag == 'video':
            c.video(n)
            poster = n.attrs.get('poster', '')
            if not poster:
                return ''
            alt = n.attrs.get('aria-label') or '视频封面'
            return f'<p><img src="{html.escape(poster)}" alt="{html.escape(alt)}" style="max-width:100%;"></p>'
        tag = n.tag
        if n is root:
            tag = 'article'
        elif tag in ('html', 'main', 'header', 'footer', 'aside', 'figure', 'article'):
            tag = 'section'
        else:
            tag = {'figcaption': 'p', 'small': 'span', 'cite': 'em'}.get(tag, tag)
        if tag == 'img' and not layout.DATA_IMAGE.fullmatch(n.attrs.get('src', '')):
            if n.attrs.get('src', '').startswith('data:'):
                raise ValueError('图片需要单独转换')
            c.note('有图片未内嵌，无法随单个文件导入。')
            return ''
        if (tag not in layout.CHILDREN and tag not in ('article', 'img', 'br', 'hr')) or any(k in n.attrs for k in ('colspan', 'rowspan', 'start')):
            raise ValueError(f'暂不支持 <{tag}> 的结构')
        if n is root:
            css = {**base, **css}
        attrs = ''
        if tag == 'img':
            src, alt = n.attrs.get('src', ''), n.attrs.get('alt', '')
            attrs = f' src="{html.escape(src)}" alt="{html.escape(alt)}"'
            css.setdefault('max-width', '100%')
            if re.fullmatch(r'[1-9]\d{0,2}', n.attrs.get('width', '')):
                css.setdefault('width', n.attrs['width'] + 'px')
        elif tag == 'a':
            url = c.link(n)
            if url:
                attrs = f' href="{html.escape(url)}"'
            else:
                tag = 'span'
        if css.get('width', '').endswith('px'):
            css.setdefault('max-width', '100%')
            css.setdefault('box-sizing', 'border-box')
        style = ''
        for k, v in css.items():
            if k in ('background', 'background-color') and 'gradient(' in v:
                ignored.add('渐变背景')
                if color := re.search(r'#[a-fA-F0-9]{3,8}\b', v):
                    v = color[0]
                else:
                    raise ValueError('无法确定渐变背景的底色')
            v = re.sub(r'(?<![\w.])(\d{1,4}(?:\.\d{1,4})?)rem\b', lambda m: f'{rem*float(m[1]):.6g}px', v)
            try:
                style += layout.clean_style(f'{k}:{v}', tag)
            except ValueError:
                ignored.add(k)
        if style:
            attrs += f' style="{html.escape(style)}"'
        if tag == 'img':
            img = f'<img{attrs}>'
            # 直接放在容器里的图片也用独立段落，以便复制正文时仅去掉图片。
            return img if n.parent.tag == 'p' else f'<p style="margin:0;">{img}</p>'
        if tag in VOID:
            return f'<{tag}{attrs}>'
        return f'<{tag}{attrs}>' + ''.join(walk(k) for k in n.kids) + f'</{tag}>'

    def extract(src, alt):
        ref = c.picture(src, alt)
        if not ref:
            raise ValueError('图片无法转换')
        return ref

    fragment = walk(root)
    if ' style="' not in fragment:
        raise ValueError('正文没有可用的内嵌样式')
    body = layout.parse(fragment, extract=extract)
    if ignored:
        c.note('未保留的样式属性：' + '、'.join(sorted(ignored)[:12]))
    c.note('已保留 HTML 正文的安全样式。微信可能调整字体、间距等，请在后台手机预览中复核。')
    return build.STYLED + body


def convert(raw):
    tree = parse(raw)
    c = Converter(tree)
    page, nodes = c.page, list(descend(tree.root))
    meta = {}
    for n in nodes:
        if n.tag == "meta" and n.attrs.get("content"):
            meta.setdefault((n.attrs.get("name") or n.attrs.get("property") or "").lower(), tidy(n.attrs["content"]))
    titles = [content(n) for n in nodes if n.tag == "title" and not any(p.tag == "svg" for p in n.path())] + [meta.get("og:title", "")] + [content(n) for n in nodes if n.tag == "h1"]
    page.title = next((t for t in titles if t), "")
    page.author, page.digest = meta.get("author", ""), meta.get("description") or meta.get("og:description", "")
    canonical = next((n.attrs.get("href", "") for n in nodes if n.tag == "link" and n.attrs.get("rel") == "canonical"), "") or meta.get("og:url", "")
    root = next((n for n in nodes if n.tag == 'body'), tree.root)
    region = article_region(root, nodes)
    if region is not root:
        outside(c, root, region)
        heading = next((content(n) for n in descend(region) if n.tag == 'h1'), '')
        if not heading:
            heading = next((content(n) for n in nodes if n.tag == 'h1' and not any(a.tag in ('aside', 'nav', 'header') for a in n.path())), '')
        page.title = meta.get('og:title') or heading or page.title
        c.note('仅取网页的 article 正文区；标题、署名、导航和侧栏等区外内容不重复放入正文。')
        # 有独立编辑栏时读取其表单值；正文范围和样式识别不依赖它。
        fields = {n.attrs.get('id'):content(n) for n in nodes if 'value' in n.attrs.get('class','').split() and any(a.tag=='aside' for a in n.path())}
        if fields.get('title') == page.title:
            page.author = fields.get('author') or page.author
            page.digest = fields.get('brief') or page.digest
            canonical = fields.get('zh') or canonical
    # 以 --- 结尾的网址会被当成 article.md 元信息的结束行
    page.url = canonical if re.fullmatch(r"https?://[^\s<>\"]+", canonical) and not canonical.endswith("---") else ""
    if region is not root or tree.css or any(n.attrs.get('style') or n.attrs.get('rel') == 'stylesheet' for n in nodes):
        checkpoint = len(page.removed), len(page.notes)
        try:
            page.body = styled_body(c, region, nodes)
        except ValueError as e:
            # 复杂结构仍按原有转换器保留正文、图片及视频，并显式说明回退。
            page.removed, page.notes = page.removed[:checkpoint[0]], page.notes[:checkpoint[1]]
            c = Converter(tree)
            c.page = page
            page.files, page.cover = {}, ''
            c.note(f'原排版无法完整保留（{e}），已改用通用排版，请核对预览。')
        else:
            text = tidy(html.unescape(re.sub('<[^>]*>', '', page.body)))
            if len(norm(text)) < 20:
                raise Stop('[转换] 正文区几乎没有文字，请核对原网页')
            page.title = page.title or '未命名网页'
            page.digest = page.digest or text[:100]
            return select_covers(c, nodes)
    c.walk(region)
    c.flush()
    out, last = [], ""
    for kind, text in c.blocks:
        if kind == last and kind in ("ul", "ol"):
            out[-1] += "\n" + text
        elif kind == last == "quote":
            out[-1] += "\n>\n> " + text
        else:
            out.append(("> " if kind == "quote" else "") + text)
        last = kind
    page.body = "\n\n".join(out)
    if len(norm(re.sub(r"!\[.*?\]\(.*?\)", "", page.body))) < 20:
        raise Stop("[转换] 网页里几乎没有文字。内容可能靠脚本显示，请在浏览器里打开后另存为单个网页文件再上传")
    page.digest = page.digest or next((re.sub(r"\*\*|\[([^\]]*)\]\([^)]*\)", r"\1", t)[:100] for k, t in c.blocks if k == "p" and not t.startswith("*")), "")
    page.title = page.title or "未命名网页"
    return select_covers(c, nodes)


# ---------- 比对：另外读一遍网页里的全部文字，减去 removed，与排版结果逐字对照 ----------

class AllText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip = [], []

    def handle_starttag(self, tag, attrs):
        if tag in SILENT:
            self.skip.append(tag)

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        if self.skip and self.skip[-1] == tag:
            self.skip.pop()

    def handle_data(self, data):
        self.out.append("" if self.skip else data)


def compare(raw, removed, rendered):
    """返回 (字数, 差异说明列表)。忽略空白、全半角和列表符号。"""
    t = AllText()
    t.feed(decode(raw))
    t.close()
    gone = {i for _, _, ns in removed for i in ns}
    a = norm("".join(s for i, s in enumerate(t.out) if i not in gone))
    body = rendered.partition(f'<section style="{build.REFS}">')[0]
    body = re.sub(rf'<sup style="{re.escape(build.SUP)}[^"]*">\[\d+\]</sup>', "", body)
    body = re.sub(rf'(<p style="{re.escape(build.ITEM)}"><span [^>]*>)[^<]*(</span>)', r"\1\2", body)  # 列表符号不是原文
    b = norm(html.unescape(re.sub(r"<[^>]+>", "", body)))
    if a == b:
        return len(a), []
    if max(len(a), len(b)) > DETAIL:
        return len(a), [f"网页与排版的文字不一致，篇幅过长未做明细（网页 {len(a)} 字，排版 {len(b)} 字）"]
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    return len(a), [f"网页[{a[i:j][:80]}]  排版[{b[k:l][:80]}]  位置在“{a[max(0, i - 10):i]}”之后" for op, i, j, k, l in ops if op != "equal"]


# ---------- 命令 ----------

def add(raw, filename, articles=REPO / "articles"):
    short = hashlib.sha256(raw).hexdigest()[:8]
    if old := [p for p in articles.glob("*/*") if p.name.split("-")[0] == short]:
        raise Stop(f"[写入] 这个文件已经上传过，在 {old[0].parent.name}/{old[0].name}")
    try:
        page = convert(raw)
    except RecursionError:
        raise Stop("[转换] 失败：网页的层级太深") from None
    try:
        chars, diffs = compare(raw, page.removed, build.render(page.body))
    except SystemExit as e:
        raise Stop(f"[逐字比对] 失败：转换出的正文无法排版（{e}）") from None
    if diffs:
        raise Stop(f"[逐字比对] 有 {len(diffs)} 处不一致，没有写入文件。常见原因是原文含有 * # | 等排版符号\n" + "\n".join(diffs[:5]))
    one = lambda s: re.sub(r"(?:\s*-{3})+$", "", tidy(s)).strip()
    meta = {"title": one(page.title), "author": one(page.author), "cover": page.cover or "./images/cover.jpg", "source_url": page.url, "digest": one(page.digest) or one(page.title)}
    today = datetime.date.today().isoformat()
    left = {}
    for why, text, _ in page.removed:
        left.setdefault(why, []).append(text if len(text) < 40 else text[:38] + "…")
    notes = [*page.notes, *([f"没有放进正文的文字（共 {len(page.removed)} 处）：" + "；".join(f"{k}“{'”“'.join(v[:8])}”" for k, v in left.items())] if left else [])]
    lines = ["# 导入记录", "", f"- 标题：{meta['title']}", f"- 来源：上传的网页文件 {tidy(filename)[:80]}（{today} 上传）", f"- 作者：{meta['author'] or '待填写'}", "- 授权：待填写",
             "- AI 参与：待确认，发表时按实际情况在后台声明", "- 与原文比对：文字逐字一致，没有放进正文的文字逐条列在 source/removed.json",
             *[f"- 排版取舍：{n}" for n in notes], "- 导入：未导入", "- 发表：未发表", ""]
    root = articles / "upload" / short
    (root / "source").mkdir(parents=True)
    for name, data in {"page.html": raw, "removed.json": json.dumps(page.removed, ensure_ascii=False, indent=1).encode(), **page.files}.items():
        (root / "source" / name).write_bytes(data)
    if page.covers:
        (root / 'covers.json').write_text(json.dumps(page.covers, ensure_ascii=False, indent=2), 'utf-8')
    (root / "article.md").write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items()) + f"---\n\n{page.body}\n", "utf-8")
    (root / "导入记录.md").write_text("\n".join(lines), "utf-8")
    print(f"[逐字比对] 通过：{chars} 字\n[写入] 完成：{root}", *[f"提示：{n}" for n in notes], sep="\n")
    return root


def verify(root, rendered=None, mode=None, theme=None):
    """重新核对一篇已排版的文章，返回 (说明, 错误, 提醒)。

    默认核对 draft.html；给出 rendered、mode 和 theme 时核对还没有保存的预览。
    """
    try:
        rendered, errors = build.for_check(root, rendered, mode, theme)
    except SystemExit as e:
        raise Stop('排版块校验失败，请检查 article.md') from e
    chars, diffs = compare((root / 'source/page.html').read_bytes(), json.loads(removed_path(root).read_text('utf-8')), rendered)
    return f"{chars} 字", diffs + errors, []


def removed_path(root):
    """旧版转为保留样式时另存核对清单，原始上传目录不动。"""
    current = root / 'removed.json'
    return current if current.is_file() else root / 'source/removed.json'


def check(root):
    done, diffs, _ = verify(root)
    if diffs:
        raise Stop(f"[逐字比对] 有 {len(diffs)} 处差异，请逐处确认\n" + "\n".join(diffs))
    print(f"[逐字比对] 通过：{done}")


if __name__ == "__main__":
    try:
        if len(sys.argv) != 3 or sys.argv[1] not in ("add", "check"):
            raise Stop(__doc__)
        path = Path(sys.argv[2])
        add(path.read_bytes(), path.name) if sys.argv[1] == "add" else check(path.resolve())
    except (Stop, OSError) as e:
        print(e, file=sys.stderr)
        sys.exit(1)
