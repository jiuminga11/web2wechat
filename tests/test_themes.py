"""测试六套模板、智能排版和切换后的核对。只用临时目录和本机模拟，不联网。

用法: python3 -IB test_themes.py
"""
import base64
import contextlib
import importlib.util
import io
import json
import re
import sys
import tempfile
import threading
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, REPO / path)
    m = sys.modules[name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


x = load("xiangenhu", "scripts/sources/xiangenhu.py")
w = load("webpage", "scripts/sources/webpage.py")
mk = load("make_pdf", "tests/make_pdf.py")
build, themes = x.build, x.build.themes
KEYS = ["hu", "academic", "minimal", "essay", "tech", "warm"]
results = []


def check(name, ok, detail=""):
    print("通过" if ok else "失败", name, "" if ok else f"\n  {detail}")
    results.append(bool(ok))


def bare(s):
    """去掉样式后的全部内容：文字、标签、图片和链接。"""
    return re.sub(r' style="[^"]*"', "", s)


MD = r"""![图 "一" <b>](./images/card.jpg)

*导语*

## 标题**粗**[链](https://e.com/h)

### 小标题

#### 更小

正文**粗**和*斜*，见[网页](https://e.com/a?x=1&y=2)发现。^1^下一句 \(\frac{80}{500}=k_2\)，<b>不是标签</b>

**整段重点**

> 引用**粗**
>
> 第二段^2^

>! 红框**粗**

- 甲 \(\frac{1}{2}\)
- 乙**粗**

1. 丙

| 甲 | **乙** |
| --- | --- |
| 1 | **2** |
| 3 | [链](https://e.com/b) |

`框`

\[\frac{80}{500}=16\%\]

![码](./images/qr.jpg "240")

[^1]: 注一

[^2]: 注二 [网页](https://e.com/n)"""

check("目录的键和中文名", themes.CATALOG == dict(zip(KEYS, ("胡思有迹", "学术经典", "简约阅读", "人文随笔", "科技前沿", "温暖叙事"))))
base = build.render(MD)
check("original 与原来的渲染逐字节相同", all(build.render_layout(MD, "original", k) == base for k in KEYS) and build.render_article(MD, "original", "hu") == build.unmark(base))
check("没写排版方式的旧文章按 original", build.layout_of({}) == ("original", "hu"))
out = {k: build.render_layout(MD, "template", k) for k in KEYS}
check("套模板只改样式", all(bare(v) == bare(base) for v in out.values()))
check("能换回原排版的样式", all(themes.restore(v, base) == base for v in out.values()))
check("非 HTML 正文 smart 与 template 相同", all(build.render_layout(MD, "smart", k) == out[k] for k in KEYS))
check("分数结构、公式和图片尺寸保留", all(v.count("display:inline-block;vertical-align:middle;") == 3 and v.count("text-indent:0;") >= 6 and 'width:240px' in v and 'style="display:block;width:100%' in v for v in out.values()))
check("发布正文没有图片标记", "<!--" not in build.render_article(MD, "template", "tech") and "<!--image-->" in out["tech"])
for bad in (("smart", "x"), ("x", "hu"), (None, "hu")):
    try:
        build.render_article(MD, *bad)
        check(f"拒绝 {bad}", False)
    except SystemExit:
        check(f"拒绝 {bad}", True)


# ---------- 外观：对比度和差别 ----------

def rgb(c):
    c = {"white": "#fff", "black": "#000"}.get(c, c).lstrip("#")
    return [int(v, 16) / 255 for v in (re.findall("..", c) if len(c) == 6 else [a * 2 for a in c])]


def contrast(a, b):
    def light(c):
        r, g, b = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb(c))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    hi, lo = sorted((light(a), light(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class Ink(HTMLParser):
    """逐段文字取实际的颜色和底色。"""

    def __init__(self, s):
        super().__init__()
        self.stack, self.low = [("", "#20343b", "#ffffff")], []
        self.feed(s)

    def handle_starttag(self, tag, attrs):
        if tag in ("img", "br", "hr"):
            return
        p = themes.props(dict(attrs).get("style") or "")
        _, c, b = self.stack[-1]
        self.stack.append((tag, p.get("color", c), p.get("background", p.get("background-color", b))))

    def handle_endtag(self, tag):
        self.stack.pop()

    def handle_data(self, s):
        _, c, b = self.stack[-1]
        if s.strip() and contrast(c, b) < 4.5:
            self.low.append((s[:10], c, b, round(contrast(c, b), 2)))


for k in KEYS:
    check(f"{themes.CATALOG[k]}：文字和底色对比度不低于 4.5", not Ink(out[k]).low, Ink(out[k]).low)
for role in ("root", "h2", "quote"):
    check(f"六套的 {role} 都不同", len({themes.THEMES[k][1][role] for k in KEYS}) == 6)
shape = lambda s: re.sub(r"#[0-9a-fA-F]{3,6}", "#", s)
check("除了颜色，标题和引用的形状也不同", len({shape(themes.THEMES[k][1]["h2"] + themes.THEMES[k][1]["quote"]) for k in KEYS}) == 6)
unsafe = [(k, r, s) for k in KEYS for r, s in themes.THEMES[k][1].items() if re.search(r'url|expression|position|[<>"\\$]|script', s)]
check("模板样式没有远程资源和脚本", not unsafe, unsafe)


# ---------- 保留下来的 HTML ----------

def picture(color="teal"):
    b = io.BytesIO()
    Image.new("RGB", (600, 400), color).save(b, "JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()


FULL = ('<section style="font-size:16px;line-height:1.8;color:#222;"><p style="margin:0 0 9px;">甲<strong>粗</strong><sup style="font-size:11px;">〔1〕</sup></p>'
        '<h2 style="margin:0;font-size:22px;">题</h2><section style="border-left:3px solid #b45132;background:#fdf6ec;"><p style="margin:0;">引</p></section>'
        '<p style="margin:0;"><img src="img-1.jpg" alt="图" style="width:100%;"></p><p style="margin:0;"><a href="https://e.com/?a=1&amp;b=2" style="color:blue;">链</a></p></section>')
body = build.STYLED + FULL
check("样式完整的 HTML 在 smart 下逐字节不变", all(build.render_layout(body, "smart", k) == build.render(body) for k in KEYS))
check("original 保留原有 HTML", build.render_layout(body, "original", "warm") == build.render(body))
PART = ('<section><p style="color:teal;margin-top:3px;">甲</p><p>乙</p><h2>题</h2><h3 style="font-family:serif;">三</h3><ul><li>项</li></ul>'
        '<table><tr><td style="border-left:1px solid red;">格</td><td>子</td></tr></table></section>')
got = build.render_article(build.STYLED + PART, "smart", "tech")
check("只补缺少的样式，已有的不改", bare(got) == bare(PART) and '<p style="color:teal;margin-top:3px;">' in got and '<p style="margin:0 0 16px;">乙' in got and "font-family:serif;margin:28px 0 12px;font-size:17px;" in got
      and '<td style="border-left:1px solid red;padding:8px;">' in got and "border-collapse:collapse" in got, got)
check("原文配过颜色时不补颜色", "#0b57d0" not in got and "#1b2430" not in got, got)
got = build.render_article(build.STYLED + '<section><p style="font-size:15px;">甲</p><h2>题</h2></section>', "smart", "tech")
check("没配过颜色时标题套模板", "background:#0b57d0" in got and '<p style="font-size:15px;margin:0 0 16px;">' in got, got)

bald = build.STYLED + '<section><p>甲</p><p style="margin:0;"><img src="img-1.jpg" alt="" style="max-width:100%;"></p><h2>题</h2></section>'
check("HTML 完全没有样式时 smart 整篇套模板", build.render_layout(bald, "smart", "warm") == build.render_layout(bald, "template", "warm") != build.render(bald))

RICH = ('<section style="background:#222;color:#eee;"><p style="font-size:20px;font-weight:bold;">01</p><h2 style="color:#fff;">题<a href="https://e.com/h">链</a><strong>粗</strong></h2>'
        '<p>正<span style="color:red;">红</span><span style="font-weight:bold;">粗</span><em>斜</em><sup style="line-height:0;">〔1〕</sup>H<sub>2</sub>O <u>线</u><a href="https://e.com/a">链<b>粗</b></a></p>'
        '<section style="border-left:3px solid #b45132;background:#333;"><p>引一</p><p>引二<strong>粗</strong></p></section>'
        '<p style="text-align:center;font-size:12px;">图注</p><p style="text-align:right;">署名</p><p><img src="img-1.jpg" alt="图" style="width:100%;"></p>'
        '<ol style="list-style:none;"><li>项<ul><li>子项</li></ul></li></ol><blockquote><p>块</p></blockquote><hr>'
        '<table><thead><tr><th>甲<strong>粗</strong></th><th style="width:60%;">乙</th></tr></thead><tbody><tr><td style="text-align:center;">1</td><td>2</td></tr></tbody></table>'
        '<table><tr style="background:#444;"><td>甲</td></tr><tr><td>1</td></tr></table>'
        '<p>分数<span style="display:inline-block;vertical-align:middle;"><span style="display:block;border-bottom:1px solid #eee;">1</span><span style="display:block;">2</span></span></p></section>')
for lead in ("", "![](./images/cover-1.jpg)\n\n"):
    body = lead + build.STYLED + RICH
    plain = build.render(body)
    rich = {k: build.render_layout(body, "template", k) for k in KEYS}
    check("HTML 强制套模板只改样式" + ("（带文首封面）" if lead else ""), all(bare(v) == bare(plain) and themes.restore(v, plain) == plain for v in rich.values()) and len(set(rich.values())) == 6)
    low = {k: Ink(v).low for k, v in rich.items() if Ink(v).low}
    check("套模板后没有看不清的字", not low, low)
t = rich["tech"]
check("原来的底色和配色都换掉", not re.search(r"#222|#eee|#333|#444|color:red|#b45132", re.sub(r"border-bottom:1px solid #eee", "", t)), t)
check("强调、斜体、编号、对齐、列表符号和分数保留", "font-weight:bold;color:#0b57d0;" in t and "<em>斜" in t and "vertical-align:super" in t and "text-align:right" in t and "list-style:none" in t
      and "display:inline-block;vertical-align:middle;" in t and "border-bottom:1px solid" in t and "width:60%" in t, t)
check("引用、表头认得出来", t.count("background:#eef4fe;color:#23406e") == 2 and t.count("background:#0b57d0;color:#fff;font-weight:bold;") >= 2, t)


# ---------- 切换后的核对 ----------

tmp = Path(tempfile.mkdtemp(prefix="w2w-theme-test-", dir="/tmp/opencode"))


def article(root, source, text, **meta):
    (root / "source").mkdir(parents=True)
    for n, data in source.items():
        (root / "source" / n).write_bytes(data)
    front = {"title": "题", "author": "作者", "cover": "./images/card.jpg", "source_url": "", "digest": "摘要", **meta}
    (root / "article.md").write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in front.items()) + f"---\n\n{text}\n", "utf-8")
    return root


def switch(root, mode, theme):
    """像网页那样改元信息，再用真实的 build.main 排版。"""
    p = root / "article.md"
    s = re.sub(r"^(layout_mode|theme): .*\n", "", p.read_text("utf-8"), flags=re.M)
    p.write_text(s.replace("---\n", f"---\nlayout_mode: {mode}\ntheme: {theme}\n", 1), "utf-8")
    make(root)


def make(root):
    old, sys.argv = sys.argv, ["build.py", str(root)]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            build.main()
    finally:
        sys.argv = old


def errors(module, root, **kw):
    try:
        return module.verify(root, **kw)[1:]
    except module.Stop as e:
        return [str(e)], []


jpg = base64.b64decode(picture().split(",")[1])
SRC = '<h2>题</h2><p>甲乙<strong>丙</strong><a href="https://e.com/">丁</a></p><ul><li>项</li></ul><table><tr><th>子</th><th>丑</th></tr><tr><td>1</td><td>2</td></tr></table><p>戊</p>'
page = article(tmp / "xiangenhu/page", {"card.jpg": jpg, "meta.json": json.dumps({"html": SRC}).encode()}, "![图](./images/card.jpg)\n\n" + x.convert(SRC)[0])
data, title, _ = mk.article()
g = x.from_pdf(data, title, None)
pdf = article(tmp / "xiangenhu/pdf", {"card.jpg": jpg, "article.pdf": data, "removed.json": json.dumps(g.removed).encode(), "moved.json": json.dumps(g.moved).encode(),
              "meta.json": json.dumps({"title": title}).encode(), **g.images}, g.body)
raw = (f'<html><head><title>题</title></head><body><article><p style="color:#222;margin:0 0 9px;">这一段正文足够长，可以用来核对切换模板以后的文字。<sup>〔1〕</sup></p><p><img src="{picture()}" alt="图"></p>'
       '<h2>小标题</h2><p>见<a href="https://e.com/a">网页</a>末段</p></article></body></html>').encode()
with contextlib.redirect_stdout(io.StringIO()):
    styled = w.add(raw, "a.html", tmp)
    plain = w.add(re.sub(rb' style="[^"]*"|</?article>', b"", raw), "b.html", tmp)
check("一份带样式，一份不带", build.STYLED in (styled / "article.md").read_text("utf-8") and build.STYLED not in (plain / "article.md").read_text("utf-8"))

for name, module, root, word in (("网页正文", x, page, "甲乙"), ("PDF", x, pdf, "最后一段"), ("带样式的上传", w, styled, "末段"), ("普通上传", w, plain, "末段")):
    make(root)
    text = (root / "article.md").read_text("utf-8").split("---\n", 2)[2]
    legacy = (root / "draft.html").read_text("utf-8")
    check(f"{name}：旧文章的草稿和核对不变", legacy == build.unmark(build.render(text)) and errors(module, root) == ([], []), errors(module, root))
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    bad = [(m, k, e) for m in build.MODES for k in KEYS if (e := errors(module, root, rendered=build.render_article(text, m, k), mode=m, theme=k)) != ([], [])]
    check(f"{name}：18 种预览都能核对", not bad, bad[:2])
    good = build.render_article(text, "template", "tech")
    for what, broken in (("改字", good.replace(word, word[0], 1)), ("丢图", re.sub(r"<img[^>]*>", "", good, count=1)), ("换图", good.replace('src="', 'src="x', 1)), ("换样式", good.replace("#0b57d0", "#0b57d1", 1)),
                         ("用了别的模板", build.render_article(text, "template", "warm")), ("插入脚本", good + "<script>1</script>")):
        if broken == good:
            check(f"{name}：{what}（样本没有这一项）", what in ("丢图", "换图") and "<img" not in good)
            continue
        check(f"{name}：预览能查出{what}", errors(module, root, rendered=broken, mode="template", theme="tech")[0])
    check(f"{name}：核对预览不写文件", before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()})
    switch(root, "template", "essay")
    draft = root / "draft.html"
    saved = draft.read_text("utf-8")
    check(f"{name}：切换后草稿与预览相同，核对通过", saved == build.render_article(text, "template", "essay") and errors(module, root) == ([], []), errors(module, root))
    draft.write_text(saved.replace(word, word[0], 1), "utf-8")
    found = errors(module, root)[0]
    check(f"{name}：核对的是真实草稿，能指出丢字的位置", any(word[1:] in e and "排版[" in e for e in found), found)
    draft.write_text(legacy, "utf-8")
    check(f"{name}：没有重新排版时拦住", errors(module, root)[0])
    switch(root, "original", "essay")
    check(f"{name}：切回原排版与最初相同", draft.read_text("utf-8") == legacy and errors(module, root) == ([], []))

wrong = article(tmp / "xiangenhu/wrong", {"meta.json": json.dumps({"html": SRC}).encode()}, x.convert(SRC)[0].replace("丙", "丁"))
text = x.convert(SRC)[0].replace("丙", "丁")
check("草稿与正文一致但与原文不一致时仍报错", errors(x, wrong, rendered=build.render_article(text, "template", "hu"), mode="template", theme="hu")[0])
hand = article(tmp / "xiangenhu/hand", {"meta.json": b"{}"}, "正文", layout_mode="smart", theme="hu")
(hand / "draft.html").write_text("<p>别的</p>", "utf-8")
check("手工整理的 PDF 也检查草稿是否过期", errors(x, hand)[0])


# ---------- 上传网页的边界 ----------

for i, (url, want) in enumerate((("https://e.com/a---", ""), ("https://e.com/a---b", "https://e.com/a---b"))):
    page = f'<title>题 --- ------</title><link rel="canonical" href="{url}"><p>第 {i} 份网页，正文足够长，用来检查元信息有没有被截断。</p>'.encode()
    with contextlib.redirect_stdout(io.StringIO()):
        root = w.add(page, "c.html", tmp)
    front, text = (root / "article.md").read_text("utf-8").split("---\n", 2)[1:]
    meta = dict(l.split(": ", 1) for l in front.strip().split("\n"))
    check(f"元信息不会被 --- 截断：{url}", meta["source_url"] == want and meta["title"] == "题" and "digest" in meta and text.strip().startswith("第"), front)

matcher = w.difflib.SequenceMatcher
w.difflib.SequenceMatcher = None  # 一旦用到就报错
try:
    long = "甲乙丙" * 10_001
    diffs = w.compare(f"<p>{long}</p>".encode(), [], f"<p>{long}丁</p>")[1]
    check("长文不一致时直接报错，不算明细", len(diffs) == 1 and "不一致，篇幅过长未做明细" in diffs[0], diffs)
    check("长文一致时照常通过", w.compare(f"<p>{long}</p>".encode(), [], f"<p>{long}</p>") == (30_003, []))
    check("只有排版一侧过长也不算明细", "未做明细" in w.compare("<p>甲</p>".encode(), [], f"<p>{long}</p>")[1][0])
finally:
    w.difflib.SequenceMatcher = matcher
check("短文仍逐处列出差异", "网页[乙]" in w.compare("<p>甲乙丙</p>".encode(), [], "<p>甲丙</p>")[1][0])


# ---------- 不跟随跳转 ----------

hits = []


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        hits.append((self.server.server_port, self.path))
        code = int(self.path[1:4])
        self.send_response(code)
        if code != 200:
            self.send_header("Location", f"http://127.0.0.1:{(other if self.path.endswith('x') else site).server_port}/200")
        self.end_headers()
        self.wfile.write(b"ok")


site, other = HTTPServer(("127.0.0.1", 0), Mock), HTTPServer(("127.0.0.1", 0), Mock)
for s in (site, other):
    threading.Thread(target=s.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{site.server_port}"
check("正常读取", x.get("测试", url + "/200") == b"ok")
for path in ("/301x", "/302x", "/303x", "/307x", "/308x", "/302"):
    hits.clear()
    try:
        x.get("测试", url + path)
        got = ""
    except x.Stop as e:
        got = str(e)
    check(f"拒绝跳转 {path}，也不访问目标", "跳转" in got and hits == [(site.server_port, path)], (got, hits))

print(f"{sum(results)}/{len(results)}")
raise SystemExit(0 if all(results) else 1)
