"""把一个单独的网页文件（.html）转成文章。不联网，也不运行网页里的脚本。

  python3 -I webpage.py add <网页文件>       生成 articles/upload/<编号>/
  python3 -I webpage.py check <文章目录>     运行 build.py 之后，把 draft.html 与原网页逐字比对

网页写法各不相同，所以规则是：看得见的文字都放进正文；按钮、隐藏文字、与标题重复的页眉和菜单不放，
但逐条写进导入记录。文字对不上就停止，不写文件。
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


# ---------- 样式表：只看 display 和 visibility，用来判断隐藏和分行 ----------

class Styles:
    PART = re.compile(r"(\*|[a-zA-Z][\w-]*)|\.([\w-]+)|#([\w-]+)|\[([\w-]+)(?:=[\"']?([^\"'\]]*)[\"']?)?\]")

    def __init__(self, css):
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        self.rules = []
        for sel, body in self.top_level(css):
            found = dict(re.findall(r"(?:^|;)\s*(display|visibility)\s*:\s*([\w-]+)", body))
            if not found:
                continue
            for s in sel.split(","):
                chain = self.selector(s.strip())
                if chain:
                    self.rules.append((self.weight(chain), len(self.rules), chain, found))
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
        if len(chain) == 1:
            return True
        n = node.parent
        while n:
            if self.match(n, chain[:-1]):
                return True
            if chain[-1][0] == ">":
                return False
            n = n.parent
        return False

    def look(self, node):
        out = {}
        for _, _, chain, found in self.rules:
            if self.match(node, chain):
                out.update(found)
        out.update(re.findall(r"(?:^|;)\s*(display|visibility)\s*:\s*([\w-]+)", node.attrs.get("style", "")))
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
        if not self.page.cover and min(size) >= 300 and not drawn:
            self.page.cover = f"./images/{name}.jpg"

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
    page.url = canonical if re.fullmatch(r"https?://\S+", canonical) else ""
    c.walk(next((n for n in nodes if n.tag == "body"), tree.root))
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
    return page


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
    one = lambda s: re.sub(r"-{3}$", "", tidy(s)).strip()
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
    (root / "article.md").write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items()) + f"---\n\n{page.body}\n", "utf-8")
    (root / "导入记录.md").write_text("\n".join(lines), "utf-8")
    print(f"[逐字比对] 通过：{chars} 字\n[写入] 完成：{root}", *[f"提示：{n}" for n in notes], sep="\n")
    return root


def verify(root):
    """重新核对一篇已排版的文章，返回 (说明, 错误, 提醒)。"""
    chars, diffs = compare((root / "source/page.html").read_bytes(), json.loads((root / "source/removed.json").read_text("utf-8")), (root / "draft.html").read_text("utf-8"))
    return f"{chars} 字", diffs, []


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
