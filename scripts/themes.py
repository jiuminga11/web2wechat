"""六套排版模板。只替换标签上的行内样式，不增删文字、标签、图片和链接。

  template(排版结果, 模板, 样式常量)   整篇套用模板
  supplement(HTML 正文, 模板)          只给没有样式的部分补样式，样式完整时逐字节不变
  restore(排版结果, 原排版)            把样式换回原排版，供核对程序使用
"""
import re
from string import Template

SONG = "font-family:'Songti SC','STSong','Noto Serif CJK SC',SimSun,serif;"

# 各模板共有的写法，$ 开头的是配色。模板里写了同名的一项就整项替换
COMMON = {
    "root": "font-size:16px;line-height:1.8;color:$ink;text-align:left;",
    "p": "margin:0 0 18px;",
    "lead": "margin:0 0 28px;text-align:center;font-size:15px;color:$muted;",
    "key": "margin:26px 0;font-size:17px;font-weight:bold;color:$warn;",
    "title": "margin:0 0 10px;font-size:20px;line-height:1.5;font-weight:bold;color:$accent;",
    "small": "margin:0 0 12px;font-size:13px;line-height:1.7;color:$muted;",
    "h2": "margin:44px 0 20px;font-size:20px;line-height:1.5;font-weight:bold;color:$accent;",
    "h3": "margin:32px 0 14px;font-size:18px;line-height:1.5;font-weight:bold;color:$accent;",
    "h4": "margin:22px 0 12px;font-size:16px;line-height:1.6;font-weight:bold;color:$ink;",
    "quote": "margin:0 0 20px;padding:2px 0 2px 14px;border-left:3px solid $accent;color:$accent;",
    "redbox": "margin:0 0 20px;padding:12px 14px;border:1px solid $warn;background:#fff;color:$warn;",
    "formula": "margin:0 0 20px;padding:10px 8px;background:$tint;text-align:center;font-size:15px;font-weight:bold;color:$accent;",
    "math": "margin:0 0 20px;padding:10px 8px;background:$tint;text-align:center;font-size:17px;line-height:2;",
    "list": "margin:0 0 18px;padding:0 0 0 24px;",
    "li": "margin:0 0 10px;",
    "item": "margin:0 0 12px;padding-left:20px;text-indent:-20px;",
    "strong": "color:$accent;",
    "link": "color:$accent;",
    "sup": "font-size:12px;color:$muted;",
    "mark": "font-size:11px;line-height:0;vertical-align:super;color:$accent;",
    "sub": "font-size:11px;line-height:1;",
    "refs": "margin:36px 0 0;padding-top:12px;border-top:1px solid $line;font-size:13px;line-height:1.7;color:$muted;",
    "notehead": "margin:0 0 6px;font-weight:bold;",
    "noteurl": "word-break:break-all;color:$muted;",
    "table": "width:100%;margin:0 0 22px;border-collapse:collapse;font-size:14px;line-height:1.6;",
    "caption": "padding:0 0 8px;font-size:14px;font-weight:bold;color:$accent;",
    "th": "padding:8px;border:1px solid $accent;background:$accent;color:#fff;font-weight:bold;",
    "td": "padding:8px;border:1px solid $line;",
    "alt": "background:$tint;",
    "image": "margin:0 0 20px;",
    "img": "",
    "hr": "margin:28px 0;border:none;border-top:1px solid $line;",
}


def make(name, palette, **styles):
    return name, {k: Template(v).substitute(palette) for k, v in {**COMMON, **palette, **styles}.items()}


THEMES = {
    "hu": make(
        "胡思有迹", dict(ink="#2c2b28", accent="#173f3b", warn="#a13c26", tint="#fdf6ec", line="#ddcdb9", muted="#75675c"),
        root="font-size:17px;line-height:1.9;letter-spacing:.03em;color:$ink;text-align:left;",
        h2=SONG + "margin:40px 0 20px;padding-top:14px;border-top:1px solid $line;font-size:22px;line-height:1.56;font-weight:bold;color:$accent;",
        h3=SONG + "margin:32px 0 14px;font-size:19px;line-height:1.6;font-weight:bold;color:$warn;",
        key=SONG + "margin:26px 0;font-size:18px;line-height:1.8;font-weight:bold;color:$warn;",
        title=SONG + "margin:0 0 10px;font-size:20px;line-height:1.6;font-weight:bold;color:$warn;",
        quote=SONG + "margin:24px 0;padding:13px 15px;border-left:3px solid #b45132;background:$tint;font-size:18px;line-height:1.8;color:$warn;",
        redbox="margin:24px 0;padding:13px 15px;border:1px solid $warn;background:#fff;color:$warn;",
        mark="font-size:11px;line-height:0;vertical-align:super;color:$warn;",
    ),
    "academic": make(
        "学术经典", dict(ink="#1f1f1f", accent="#1f3a5f", warn="#8b1a1a", tint="#f3f5f8", line="#b8c0cc", muted="#5c6470"),
        root=SONG + "font-size:16px;line-height:1.85;color:$ink;text-align:justify;",
        p="margin:0 0 14px;text-indent:2em;",
        lead="margin:0 0 28px;padding:12px 16px;border-top:1px solid $line;border-bottom:1px solid $line;font-size:14px;color:$muted;",
        h2="margin:40px 0 18px;padding-bottom:8px;border-bottom:3px double $accent;text-align:center;font-size:20px;line-height:1.5;font-weight:bold;color:$accent;",
        h3="margin:28px 0 12px;font-size:17px;line-height:1.5;font-weight:bold;color:$accent;",
        quote="margin:0 0 20px;padding:0 1.5em;font-size:15px;color:#3d4654;",
        table="width:100%;margin:0 0 22px;border-collapse:collapse;border-top:2px solid $ink;border-bottom:2px solid $ink;font-size:14px;line-height:1.6;",
        th="padding:8px;border:none;border-bottom:1px solid $ink;color:$ink;font-weight:bold;",
        td="padding:8px;border:none;",
        alt="",
        strong="color:$ink;",
    ),
    "minimal": make(
        "简约阅读", dict(ink="#333333", accent="#111111", warn="#111111", tint="#f7f7f7", line="#e2e2e2", muted="#707070"),
        root="font-size:16px;line-height:2;color:$ink;text-align:left;",
        p="margin:0 0 24px;",
        lead="margin:0 0 36px;font-size:15px;color:$muted;",
        h2="margin:60px 0 24px;font-size:22px;line-height:1.4;font-weight:bold;color:$accent;",
        h3="margin:40px 0 16px;font-size:17px;line-height:1.5;font-weight:bold;color:$accent;",
        key="margin:36px 0;font-size:18px;line-height:1.8;font-weight:bold;color:$accent;",
        quote="margin:0 0 24px;padding:0 0 0 18px;border-left:1px solid #999;color:#666;",
        redbox="margin:0 0 24px;padding:16px 18px;border:1px solid $accent;color:$accent;",
        th="padding:10px 6px;border:none;border-bottom:1px solid $accent;color:$accent;font-weight:bold;",
        td="padding:10px 6px;border:none;border-bottom:1px solid $line;",
        alt="",
        link="color:$accent;text-decoration:underline;",
    ),
    "essay": make(
        "人文随笔", dict(ink="#3a3336", accent="#6b3a5b", warn="#8c2f45", tint="#f8f3f6", line="#d9c8d2", muted="#776871"),
        root=SONG + "font-size:17px;line-height:2;letter-spacing:.05em;color:$ink;text-align:justify;",
        p="margin:0 0 16px;text-indent:2em;",
        h2="margin:52px 0 28px;text-align:center;font-size:21px;line-height:1.6;letter-spacing:.15em;font-weight:normal;color:$accent;",
        h3="margin:36px 0 18px;text-align:center;font-size:18px;line-height:1.6;font-weight:bold;color:$accent;",
        key="margin:32px 0;text-align:center;font-size:18px;font-weight:bold;color:$warn;",
        quote="margin:28px 0;padding:18px 12px;border-top:1px solid $line;border-bottom:1px solid $line;text-align:center;color:$accent;",
    ),
    "tech": make(
        "科技前沿", dict(ink="#1b2430", accent="#0b57d0", warn="#b3261e", tint="#eef4fe", line="#c5d6f2", muted="#5a6678"),
        root="font-size:15px;line-height:1.75;color:$ink;text-align:left;",
        p="margin:0 0 16px;",
        h2="margin:40px 0 18px;padding:9px 14px;border-radius:4px;background:$accent;font-size:18px;line-height:1.5;font-weight:bold;color:#fff;",
        h3="margin:28px 0 12px;padding-left:10px;border-left:4px solid $accent;font-size:17px;line-height:1.4;font-weight:bold;color:$ink;",
        key="margin:24px 0;padding:12px 14px;border-radius:6px;background:$tint;font-size:16px;font-weight:bold;color:$accent;",
        quote="margin:0 0 20px;padding:14px 16px;border:1px solid $line;border-radius:6px;background:$tint;color:#23406e;",
        redbox="margin:0 0 20px;padding:14px 16px;border:1px solid $warn;border-radius:6px;background:#fdf0ef;color:$warn;",
        img="border-radius:6px;",
    ),
    "warm": make(
        "温暖叙事", dict(ink="#4a3728", accent="#a04318", warn="#a8323a", tint="#fbe9d9", line="#ecd2ba", muted="#7d6350"),
        root="box-sizing:border-box;padding:22px 16px;background:#fffaf3;font-size:16px;line-height:1.95;color:$ink;text-align:left;",
        p="margin:0 0 20px;",
        h2="margin:44px 0 22px;padding:10px 16px;border-radius:22px;background:$tint;text-align:center;font-size:19px;line-height:1.5;font-weight:bold;color:$accent;",
        h3="margin:32px 0 14px;padding-bottom:6px;border-bottom:2px dotted $accent;font-size:17px;line-height:1.5;font-weight:bold;color:$accent;",
        quote="margin:0 0 22px;padding:16px 18px;border-radius:14px;background:$tint;color:#6e3d1f;",
        redbox="margin:0 0 22px;padding:16px 18px;border:1px dashed $warn;border-radius:14px;background:#fff;color:$warn;",
        img="border-radius:12px;",
    ),
}
CATALOG = {key: name for key, (name, _) in THEMES.items()}


# ---------- 标签树：只读标签和样式，文字原样留在原处 ----------

TAG = re.compile(r'<(/?)([a-z][a-z0-9]*)((?: [a-z-]+="[^"]*")*)>')
STYLE = re.compile(r' style="([^"]*)"')
VOID = {"br", "hr", "img"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


class Node:
    def __init__(self, m, parent):
        self.m, self.name, self.parent, self.kids = m, m[2], parent, []
        self.style = (STYLE.search(m[3]) or ["", ""])[1]
        self.css = props(self.style)
        self.end, self.text, self.after = m.end(), "", ""  # text 是直接写在里面的文字，after 是结束标签后面的内容
        self.role = self.color = ""

    def up(self):
        n = self.parent
        while n:
            yield n
            n = n.parent

    def inside(self, *names):
        return any(n.name in names or n.role in names for n in self.up())

    def descend(self):
        for k in self.kids:
            yield k
            yield from k.descend()


def props(style):
    return dict(d.split(":", 1) for d in style.split(";") if ":" in d)


def css(p):
    return "".join(f"{k}:{v};" for k, v in p.items())


def tree(s):
    """按出现顺序返回全部标签。"""
    nodes, now, pos = [], None, 0
    for m in TAG.finditer(s):
        if now:
            now.text += re.sub(r"<!--.*?-->|\s", "", s[pos : m.start()])
        pos = m.end()
        if m[1]:
            if not now or now.name != m[2]:
                raise ValueError(f"标签没有配对: </{m[2]}>")
            now.end, now.after, now = m.start(), s[m.end() : m.end() + 200], now.parent
            continue
        n = Node(m, now)
        nodes.append(n)
        if now:
            now.kids.append(n)
        if m[2] not in VOID:
            now = n
    if now:
        raise ValueError(f"标签没有闭合: <{now.name}>")
    return nodes


def rewrite(s, nodes, choose):
    out, pos = "", 0
    for n in nodes:
        style = choose(n)
        if style != n.style:
            attrs = STYLE.sub("", n.m[3]) + (f' style="{style}"' if style else "")
            out += s[pos : n.m.start()] + f"<{n.name}{attrs}>"
            pos = n.m.end()
    return out + s[pos:]


def restore(rendered, base):
    """样式以外完全相同时，返回换回原排版样式的 HTML，文字仍取自 rendered；标签、图片或链接不同就返回 None。"""
    bare = lambda m: STYLE.sub("", m[0])
    a, b = list(TAG.finditer(rendered)), list(TAG.finditer(base))
    if list(map(bare, a)) != list(map(bare, b)):
        return None
    tags = iter(b)
    return TAG.sub(lambda _: next(tags)[0], rendered)


# ---------- 整篇套用模板 ----------

CONTEXT = {"h2", "h3", "h4", "key", "title", "quote", "redbox", "formula", "th"}  # 里面的粗体和链接跟随整块的颜色，免得和底色混在一起
PLAIN = {"#fff", "#ffffff", "white", "transparent", "none"}


def painted(p):
    return any(p.get(k, "none").lower() not in PLAIN for k in ("background", "background-color"))


def size(p):
    m = re.fullmatch(r"([\d.]+)(px|pt|r?em)", p.get("font-size", ""))
    return float(m[1]) * {"px": 1, "pt": 4 / 3}.get(m[2], 16) if m else 0


def bold(p):
    return p.get("font-weight", "") in ("bold", "bolder", "600", "700", "800", "900")


def template(rendered, theme, build, html):
    """html 表示正文是保留下来的网页排版，要按标签和原样式判断各部分的作用；否则按 build 的样式常量判断。"""
    T = THEMES[theme][1]
    nodes = tree(rendered)

    def as_(n, role, *keep, **extra):
        """套上 role 的样式，另外保留原来的 keep 几项。"""
        n.role = role
        p = {**props(T.get(role, "")), **{k: n.css[k] for k in keep if k in n.css}, **extra}
        if role in CONTEXT:
            n.color = p.get("color") or T["ink"]
        return css(p)

    def inline(n, role, **extra):
        around = next((u.color for u in n.up() if u.color), "")
        return as_(n, role, **({"color": around} if around else {}), **extra)

    def shared(n):
        """两种正文里都由 build 生成的部分。"""
        s = n.style
        if s == build.REFS:
            return as_(n, "refs")
        if s == build.REF:
            return s
        if n.name == "sup" and s.startswith(build.SUP):
            return inline(n, "sup") + s[len(build.SUP) :]
        if n.name == "span" and n.after.startswith(f'<sup style="{build.SUP}'):
            return inline(n, "link")
        if n.name == "p" and [k.name for k in n.kids] == ["img"] and not n.text:
            return as_(n, "image", "text-align")
        if n.name == "img":
            return css({**n.css, **(props(T["img"]) if n.css.get("width") == "100%" else {})})

    blocks = {build.ROOT: "root", build.P: "p", build.LEAD: "lead", build.KEY: "key", **{v: f"h{k}" for k, v in build.H.items()}, build.QUOTE: "quote",
              build.REDBOX: "redbox", build.FORMULA: "formula", build.MATHBLOCK: "math", build.ITEM: "item", build.NOTES: "refs", build.NOTEHEAD: "notehead",
              build.NOTEURL: "noteurl", build.TABLE: "table"}

    def canonical(n):
        s = n.style
        if s in blocks:
            return as_(n, blocks[s])
        if n.name == "strong":
            return inline(n, "strong")
        if n.name == "sup" and s.startswith(build.MARK):
            return inline(n, "mark") + s[len(build.MARK) :]
        if n.name == "tr":
            back = n.css["background"]
            return head_row(n) if back == build.GREEN else as_(n, "alt" if back == build.TINT else "row")
        if n.name == "td":
            return as_(n, "th" if n.parent.role == "th" else "td", "width", "text-align", "font-weight")
        if s == build.FRAC:
            return s + "text-indent:0;"  # 首行缩进会传进分数里
        if s == build.NUM:
            return s.replace(build.INK, next((u.color for u in n.up() if u.color), T["ink"]))
        if n.name == "span" and n.parent.role == "item" and s.endswith(f"color:{build.RED};"):
            return s.replace(build.RED, T["accent"])
        return s

    def head_row(n):
        n.role, n.color = "th", props(T["th"])["color"]
        return css({k: v for k, v in props(T["th"]).items() if k in ("background", "color", "font-weight")})

    def is_head(row):
        cells = row.kids
        table = next(u for u in row.up() if u.name == "table")
        first = next(k for k in table.descend() if k.name == "tr") is row
        marked = lambda c: c.name == "th" or painted(c.css) or bold(c.css) or not c.text and [k.name for k in c.kids] in (["strong"], ["b"])
        return row.parent.name == "thead" or bool(cells) and (all(c.name == "th" for c in cells) or first and (painted(row.css) or all(map(marked, cells))))

    def is_box(n):
        """带底色或边框的一小块文字。包着标题、图片或大段正文的容器不算。"""
        edge = any(re.match(r"(?!0)[\d.]+\w* (?!none)", n.css.get(k, "")) for k in ("border", "border-left"))
        if not (edge or painted(n.css)) or n.css.get("display", "block") != "block" or n.inside("quote"):
            return False
        text = re.sub(r"<[^>]*>|\s", "", rendered[n.m.end() : n.end])
        return 0 < len(text) <= 600 and not any(k.name in HEADINGS | {"img", "table"} for k in n.descend())

    def tagged(n):
        tag, p = n.name, n.css
        if not n.parent:
            return as_(n, "root")
        if tag in HEADINGS:
            return as_(n, f"h{min(max(int(tag[1]), 2), 4)}")
        if tag == "blockquote":
            return as_(n, "div" if n.inside("quote") else "quote")
        if tag in ("section", "div"):
            if is_box(n):
                return as_(n, "quote")
            return as_(n, "div", "display", "width", "max-width", "box-sizing", "vertical-align", "text-align", **({"margin": "0 0 18px"} if tag == "div" and n.text else {}))
        if tag == "p":
            flow = {k: p[k] for k in ("text-align", "font-weight", "font-style", "display") if k in p}
            if n.inside("quote", "li", "td", "th"):
                last = n.parent.kids[-1] is n
                return as_(n, "inner", margin="0" if last else "0 0 10px", **flow)
            if bold(p) and size(p) >= 19:
                return as_(n, "title", "text-align", "font-style", "display")
            if 0 < size(p) <= 14:
                return as_(n, "small", **flow)
            if p.get("text-align") in ("center", "right", "end") and "text-indent" in T["p"]:
                flow["text-indent"] = "0"
            return as_(n, "p", **flow)
        if tag in ("ul", "ol"):
            return as_(n, "list", "list-style", "list-style-type", **({"margin": "0"} if n.inside("li") else {}))
        if tag == "tr":
            if is_head(n):
                return head_row(n)
            rows = [k for k in next(u for u in n.up() if u.name == "table").descend() if k.name == "tr"]
            return as_(n, "alt" if rows.index(n) % 2 else "row")
        if tag in ("td", "th"):
            if n.parent.role == "th":
                return as_(n, "th", "width", "text-align", "vertical-align")
            return as_(n, "td", "width", "text-align", "vertical-align", "font-weight", **({"font-weight": "bold"} if tag == "th" else {}))
        if tag in ("table", "caption", "li", "hr"):
            return as_(n, tag)
        if tag in ("strong", "b"):
            return inline(n, "strong", **{k: p[k] for k in ("display", "white-space", "text-decoration", "font-style") if k in p})
        if tag == "sup":
            return inline(n, "mark")
        if tag == "sub":
            return as_(n, "sub")
        if tag in ("span", "em", "i", "u", "s", "a"):
            if p.get("display") == "inline-block":  # 可能是分数等靠样式成形的内容，只换颜色和字体
                return css({**{k: v for k, v in p.items() if k not in ("color", "background", "background-color", "font-family")}, "text-indent": "0"})
            keep = {k: p[k] for k in ("display", "font-weight", "font-style", "text-decoration", "white-space", "vertical-align", "border-bottom") if k in p}
            if n.inside(*CONTEXT):
                return css(keep)
            if 0 < size(p) <= 14 and "display" not in p and "vertical-align" not in p:
                return css({**keep, "font-size": "13px", "color": T["muted"]})
            return css({**keep, **({"color": T["accent"]} if bold(p) or painted(p) or "color" in p else {})})
        return ""  # br、thead、tbody 和 tfoot

    def choose(n):
        style = shared(n)
        return style if style is not None else tagged(n) if html else canonical(n)

    return rewrite(rendered, nodes, choose)


# ---------- 只补缺少的样式 ----------

SEPARATE = {"border-collapse", "border-spacing", "border-radius"}  # 名字以 border 开头，但不是边框
TRIVIAL = {"box-sizing", "text-wrap", "word-break", "overflow-wrap", "word-wrap", "max-width"}  # 只有这些不算排过版
FILL = {  # 标签 -> (模板里的哪一项, 原来已有样式时仍可补的几项)
    "p": ("p", ("margin",)), **{h: (f"h{min(max(int(h[1]), 2), 4)}", ("margin", "font-size")) for h in HEADINGS},
    "ul": ("list", ("margin", "padding")), "ol": ("list", ("margin", "padding")), "li": ("li", ("margin",)),
    "blockquote": ("quote", ("margin", "padding")), "table": ("table", ("width", "margin", "border-collapse")),
    "td": ("td", ("padding", "border")), "th": ("td", ("padding", "border")), "hr": ("hr", ()),
}
PALETTE = ("color", "background", "border", "border-left", "border-top", "border-bottom", "border-radius")


def designed(fragment):
    """原文自己排过版没有。图片的尺寸，以及转换时给图片段落加的 margin:0 不算。"""
    return any(set(n.css) - TRIVIAL and not (n.style == "margin:0;" and [k.name for k in n.kids] == ["img"]) for n in tree(fragment) if n.name != "img")


def supplement(fragment, theme):
    """原有的样式一项不改。原文自己配过颜色时不再补颜色，免得和原来的底色冲突。"""
    T = THEMES[theme][1]
    nodes = tree(fragment)
    colored = any("color" in n.css or painted(n.css) for n in nodes)

    def has(p, k):
        """k 或同一组里的样式是否已经写过，例如写了 margin-top 就不再补 margin。"""
        group = k.split("-")[0] if k.startswith("border") and k not in SEPARATE else k
        return any(x == group or x.startswith(group + "-") and x not in SEPARATE for x in p)

    lacks = lambda k: any(n.text and not any(has(x.css, k) for x in (n, *n.up())) for n in nodes)

    def choose(n):
        if not n.parent:
            want = {k: v for k, v in props(T["root"]).items() if k in ("font-size", "line-height", "color")}
            return n.style + css({k: v for k, v in want.items() if not has(n.css, k) and not (k == "color" and colored) and lacks(k)})
        if n.name not in FILL or n.name == "p" and n.inside("li", "td", "th", "blockquote"):
            return n.style
        role, basic = FILL[n.name]
        want = props(T[role])
        if set(n.css) - TRIVIAL or any(k.name == "img" for k in n.kids):
            want = {k: v for k, v in want.items() if k.split("-")[0] in basic or k in basic}
        elif colored and role != "td":
            want = {k: v for k, v in want.items() if k not in PALETTE and not k.startswith("padding") or role in ("list", "hr")}
        return n.style + css({k: v for k, v in want.items() if not has(n.css, k)})

    return rewrite(fragment, nodes, choose)
