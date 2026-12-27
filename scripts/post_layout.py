"""校验网页正文片段，按白名单重建 HTML，保留行内样式。

标签、属性和 CSS 都只认下面列出的，其余一律报 ValueError，不跳过任何内容。
"""
import html
import re

# 每种标签里可以直接放什么。root 是最外层的 article 或 section
INLINE = {"strong", "b", "em", "i", "u", "s", "sub", "sup", "span", "a", "br"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
FLOW = INLINE | HEADINGS | {"section", "div", "p", "blockquote", "ul", "ol", "table", "hr"}
VOID = {"br", "hr", "img"}
CHILDREN = {
    **dict.fromkeys(INLINE | HEADINGS | {"caption"}, INLINE),
    **dict.fromkeys(("root", "section", "blockquote", "li", "td", "th"), FLOW),
    "p": INLINE | {"img"},
    "div": FLOW | {"img"},
    "ul": {"li"},
    "ol": {"li"},
    "table": {"caption", "thead", "tbody", "tfoot", "tr"},
    **dict.fromkeys(("thead", "tbody", "tfoot"), {"tr"}),
    "tr": {"td", "th"},
}
NO_TEXT = {"ul", "ol", "table", "thead", "tbody", "tfoot", "tr"}

NUM = r"(?:\d{1,3}(?:\.\d{1,4})?|\.\d{1,4})"
LEN = rf"(?:0|{NUM}(?:px|em|rem|pt|%))"
# 文字只能用不透明的颜色，免得看不见；背景和边框可以透明
TEXT_COLOR = (
    r"(?:#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})|rgb\(\d{1,3}, ?\d{1,3}, ?\d{1,3}\)"
    r"|black|white|gray|grey|silver|red|maroon|orange|yellow|green|teal|blue|navy|purple|pink|brown)"
)
COLOR = rf"(?:{TEXT_COLOR}|transparent|#[0-9a-fA-F]{{4}}|#[0-9a-fA-F]{{8}}|rgba?\(\d{{1,3}}, ?\d{{1,3}}, ?\d{{1,3}}, ?(?:0|1|0?\.\d{{1,4}})\))"
LINE = r"(?:none|solid|dashed|dotted|double)"
FONT = r"(?:'[\w .-]+'|[\w-]+(?: [\w-]+)*)"
CSS = {
    "font-family": rf"{FONT}(?: ?, ?{FONT})*",
    "font-size": r"(?:[89]|[1-9]\d)(?:\.\d+)?px|(?:[6-9]|[1-7]\d)(?:\.\d+)?pt|(?:0?\.[5-9]\d*|[1-5](?:\.\d+)?)r?em|(?:[5-9]\d|[1-4]\d\d)%",
    "font-style": r"normal|italic",
    "font-weight": r"normal|bold|bolder|[1-9]00",
    "line-height": rf"normal|\d(?:\.\d{{1,4}})?|{LEN}",
    "letter-spacing": rf"normal|{LEN}|-(?:[01]?\.\d{{1,4}}|[0-2])px|-0?\.(?:0\d{{0,3}}|10{{0,3}})em",
    "text-indent": rf"{LEN}|-(?:(?:[1-3]?\d|4[0-7])(?:\.\d{{1,4}})?|48)px|-(?:[0-2]?\.\d{{1,4}}|[0-3])em",
    "color": TEXT_COLOR,
    "background": rf"none|{COLOR}",
    "background-color": COLOR,
    "border-radius": rf"{LEN}(?: {LEN}){{0,3}}",
    "border-collapse": r"collapse|separate",
    "border-spacing": rf"{LEN}(?: {LEN})?",
    "text-align": r"left|center|right|justify|start|end",
    "text-decoration": r"none|underline|line-through",
    "text-wrap": r"wrap|balance|pretty",
    "white-space": r"normal|nowrap",
    "overflow-wrap": r"normal|break-word|anywhere",
    "word-wrap": r"normal|break-word",
    "word-break": r"normal|break-all|break-word|keep-all",
    "vertical-align": r"baseline|top|middle|bottom|super|sub|text-top|text-bottom",
    "list-style": r"none|disc|circle|square|decimal",
    "list-style-type": r"none|disc|circle|square|decimal",
    "display": r"block|inline|inline-block",
    "box-sizing": r"border-box|content-box",
    "table-layout": r"auto|fixed",
    "width": rf"auto|{LEN}",
    "max-width": rf"none|{LEN}",
    "height": r"auto",
    "margin": rf"(?:auto|{LEN})(?: (?:auto|{LEN})){{0,3}}",
    "padding": rf"{LEN}(?: {LEN}){{0,3}}",
}
for side in ("-top", "-right", "-bottom", "-left"):
    CSS["margin" + side] = rf"auto|{LEN}"
    CSS["padding" + side] = LEN
for side in ("", "-top", "-right", "-bottom", "-left"):
    CSS["border" + side] = rf"none|0|{LEN} {LINE}(?: {COLOR})?"
    CSS[f"border{side}-width"] = LEN
    CSS[f"border{side}-style"] = LINE
    CSS[f"border{side}-color"] = COLOR

ATTR = r'[ \t\n]+([a-z][a-z-]*)="([^"]*)"'
TOKEN = re.compile(rf'<([a-z][a-z0-9]*)((?:{ATTR})*)[ \t\n]*>|</([a-z][a-z0-9]*)>|([^<]+)')
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
DATA_IMAGE = re.compile(r"data:image/(?:jpe?g|png|webp);base64,[A-Za-z0-9+/]+={0,2}")
HREF = re.compile(r"https?://[^\s/?#<>\"\\`][^\s<>\"\\`]*")


MIN_LINE = {"": 0.5, "em": 0.5, "rem": 0.5, "%": 50, "px": 8, "pt": 6}  # 行高再小，各行文字会叠在一起


def clean_style(style: str, tag: str | None = None) -> str:
    """校验一条或多条 CSS 声明，返回可直接放进 style="" 的写法；有一条不支持就报 ValueError。

    给出 tag 时还检查行高：只有 sup 和 sub 可以接近 0。
    """
    seen = {}
    for item in style.split(";"):
        if not item.strip():
            continue
        name, _, value = item.partition(":")
        name = name.strip().lower()
        value = re.sub(r"[ \t\r\n]+", " ", value).strip().replace('"', "'")
        if name not in CSS or not re.fullmatch(CSS[name], value):
            raise ValueError(f"不支持的样式: {item.strip()[:60]!r}")
        if name == "line-height" and value != "normal" and tag not in (None, "sup", "sub"):
            number, unit = re.fullmatch(r"([\d.]+)(.*)", value).groups()
            if float(number) < MIN_LINE[unit]:
                raise ValueError(f"<{tag}> 的行高过小: {value}")
        seen.pop(name, None)  # 重复声明以最后一个为准，位置也跟着它
        seen[name] = value
    return "".join(f"{k}:{v};" for k, v in seen.items())


def read_attrs(tag, raw):
    attrs = {}
    for name, value in re.findall(ATTR, raw):
        if name in attrs:
            raise ValueError(f"<{tag}> 有重复的属性 {name[:30]}")
        attrs[name] = html.unescape(value)
    return attrs


def link(attrs):
    href = attrs.get("href", "")
    if not HREF.fullmatch(href) or not href.isprintable():
        raise ValueError("链接必须是完整的 http 或 https 网址，不能有空白")
    return f' href="{html.escape(href)}"'


def image(attrs, extract):
    src, alt = attrs.get("src", ""), re.sub(r"[ \t\r\n]+", " ", attrs.get("alt", ""))
    if CONTROL.search(alt):
        raise ValueError("图片的 alt 含有控制字符")
    if extract:
        if not DATA_IMAGE.fullmatch(src):
            raise ValueError("图片必须是内嵌的 base64 JPG、PNG 或 WebP")
        m = re.fullmatch(r"\./images/(img-[0-9]+\.jpg)", extract(src, alt))
    else:
        m = re.fullmatch(r"(img-[0-9]+\.jpg)", src)
    if not m:
        raise ValueError("图片文件名必须是 img-数字.jpg")
    return f' src="{m[1]}" alt="{html.escape(alt)}"'  # push_draft.py 要求 src 排第一


def parse(fragment: str, *, extract=None) -> str:
    """有 extract 时读原始 <article>，否则重新校验上次输出的 <section>。

    extract(src, alt) 保存图片并返回 ./images/img-数字.jpg。重新校验时，图片段落两侧会加
    <!--image--> 和 <!--/image-->，去掉它们就和输入相同。
    """
    source = fragment.replace("\r\n", "\n").strip(" \t\n")
    out, stack, figures, pos = [], [], set(), 0  # stack 每项是（源标签，类别，在 out 里的起点）
    while pos < len(source):
        m = TOKEN.match(source, pos)
        if not m or (pos and not stack):
            raise ValueError("无法识别的 HTML 结构，或正文外还有内容")
        pos = m.end()
        tag, raw, end, text = m[1], m[2], m[5], m[6]
        parent, kind, _ = stack[-1] if stack else (None, None, None)

        if text is not None:
            text = html.unescape(text)
            blank = not text.strip(" \t\n")
            if kind is None or CONTROL.search(text) or (kind in NO_TEXT and not blank):
                raise ValueError("文字的位置不对，或含有控制字符")
            # 换行显示出来就是空格。收成一个，避免空行把 Markdown 里的 HTML 块切开
            text = re.sub(r"[ \t]*\n[ \t\n]*", "\n" if blank and kind not in INLINE else " ", text)
            out.append(html.escape(text, quote=False))
        elif end:
            if parent != end:
                raise ValueError(f"标签没有配对: </{end[:30]}>")
            start = stack.pop()[2]
            out.append("</section>" if kind == "root" else f"</{end}>")
            if start in figures:
                if len([x for x in out[start:] if x.strip()]) != 3:
                    raise ValueError("图片必须单独成段，暂不支持图文混排")
                if not extract:
                    out[start] = "<!--image-->" + out[start]
                    out.append("<!--/image-->")
        else:
            attrs = read_attrs(tag, raw)
            if not stack:
                if tag != ("article" if extract else "section"):
                    raise ValueError("正文必须是单个 article（首次）或 section（再次校验）")
                if extract:
                    attrs.pop("id", None)
                name, new = "section", "root"
            elif tag in CHILDREN[kind] and not (tag == "a" and any(x[0] == "a" for x in stack)):
                name = new = tag
            else:
                raise ValueError(f"<{parent}> 里不能直接放 <{tag[:30]}>")
            style = clean_style(attrs.pop("style", ""), tag)
            style = f' style="{style}"' if style else ""
            if extract and tag == "p":
                attrs.pop("data-figure", None)
            if extract and tag == "img" and re.search(r"[\";]width:100%;", style) and attrs.get("width") == "100%":
                del attrs["width"]  # 样式里已有同样的宽度
            extra = attrs.keys() - {"img": {"src", "alt"}, "a": {"href"}}.get(tag, set())
            if extra:
                raise ValueError(f"<{tag}> 不支持属性 {min(extra)[:30]}")
            if tag == "img":
                figures.add(stack[-1][2])
                out.append(f"<img{image(attrs, extract)}{style}>")
                continue
            if tag not in VOID:
                stack.append((tag, new, len(out)))
            out.append(f"<{name}{link(attrs) if tag == 'a' else ''}{style}>")
    if stack or not out:
        raise ValueError("正文为空或标签没有闭合")
    return "".join(out)
