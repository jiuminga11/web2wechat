"""测试网页正文片段的校验和重建。纯文本，不解码图片，不联网。

用法: python3 -IB test_post_layout.py [专用排版稿 page.html]
给出 page.html 时，另外核对这篇的标签、样式、文字和图片位置都没有变。
"""
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from post_layout import clean_style, parse

SRC = "data:image/jpeg;base64,/9j/AAAA"
FIGURE = f'<p data-figure="a" style="margin:0"><img width="100%" style="display:block;width:100%" alt="图 &quot;一&quot; &lt;b&gt;" src="{SRC}"></p>'


def wrap(inner):
    return f'<article id="post" style="color:#222;">{inner}</article>'


def extract(src, alt):
    return "./images/img-1.jpg"


def unmark(s):
    return re.sub(r"<!--/?image-->", "", s)


def rejects(name, fragment, **kw):
    try:
        parse(fragment, **kw)
    except ValueError:
        return
    raise AssertionError(f"应当拒绝: {name}")


def test_normal():
    got = []
    first = parse(
        wrap(
            '\n<section style="border-top: 1px solid #ddcdb9; padding:11px 0 0">\n\n  <p>01</p><h2 style="font-size:22px">标题</h2></section>\n'
            f'{FIGURE}\n<p style="margin:0 0 17px;letter-spacing:.03em">　甲 &amp; 乙 &lt;script&gt; 1 > 0\n\n丙<strong>粗</strong><sup style="line-height:0">[1]</sup></p>\n'
        ),
        extract=lambda src, alt: got.append((src, alt)) or "./images/img-1.jpg",
    )
    assert got == [(SRC, '图 "一" <b>')]
    assert first == (
        '<section style="color:#222;">\n<section style="border-top:1px solid #ddcdb9;padding:11px 0 0;">\n<p>01</p><h2 style="font-size:22px;">标题</h2></section>\n'
        '<p style="margin:0;"><img src="img-1.jpg" alt="图 &quot;一&quot; &lt;b&gt;" style="display:block;width:100%;"></p>\n'
        '<p style="margin:0 0 17px;letter-spacing:.03em;">　甲 &amp; 乙 &lt;script&gt; 1 &gt; 0 丙<strong>粗</strong><sup style="line-height:0;">[1]</sup></p>\n</section>'
    )
    assert not re.search(r"\n\s*\n", first)
    again = parse(first)
    assert '<!--image--><p style="margin:0;"><img src="img-1.jpg"' in again and again.count("<!--") == 2
    assert unmark(again) == first


def test_general():
    inner = (
        '<div style="padding:8px">直接写的\n文字<br>换行 <b>粗<i>斜</i></b><em>e</em><u>u</u><s>s</s><sub>2</sub></div>'
        "<h1>一</h1><h3>三</h3><h6>六</h6><blockquote><p>引用</p></blockquote><hr>"
        "<ul>\n<li>甲<ol><li>乙</li></ol></li>\n</ul>"
        '<table style="border-collapse:collapse"><caption>表</caption><thead><tr><th>a</th></tr></thead>'
        '<tbody><tr><td style="border:1px solid rgba(0, 0, 0, .1)">1</td></tr></tbody><tfoot><tr><td>2</td></tr></tfoot></table>'
        f'<div><img src="{SRC}"></div><div><p><img src="{SRC}" alt="a\n\nb"></p><p>后文</p></div>'
    )
    for root in ("<article>", '<article id="x" style="">'):
        first = parse(f"{root}{inner}</article>", extract=extract)
        assert first.startswith('<section><div style="padding:8px;">直接写的 文字<br>换行 <b>粗<i>斜</i></b>')
        assert '<div><img src="img-1.jpg" alt=""></div><div><p><img src="img-1.jpg" alt="a b"></p><p>后文</p></div>' in first
        assert Events(first).got == Events(f"{root}{inner}</article>".replace(f'"{SRC}">', f'"{SRC}" alt="">').replace("a\n\nb", "a b")).got
        again = parse(first)
        assert again.count("<!--image-->") == 2 and unmark(again) == first and parse(first) == again


def test_style():
    for style, want in (
        ("", ""),
        (" COLOR : #222 ;; margin: 0  auto\n1em ", "color:#222;margin:0 auto 1em;"),
        ("font-size:16px;margin-bottom:1px;margin:0;font-size:21px;margin-bottom:2px", "margin:0;font-size:21px;margin-bottom:2px;"),
        ("font-family:\"PingFang SC\", 微软雅黑, Times New Roman,serif", "font-family:'PingFang SC', 微软雅黑, Times New Roman,serif;"),
        ("text-indent:-20px;border-left-width:4px;border:none", "text-indent:-20px;border-left-width:4px;border:none;"),
        ("text-wrap:pretty;color:#abc;color:red", "text-wrap:pretty;color:red;"),
        ("background-color:rgb(1, 2, 3);line-height:1.75;width:33.3333%", "background-color:rgb(1, 2, 3);line-height:1.75;width:33.3333%;"),
    ):
        assert clean_style(style) == want, style
        assert clean_style(want) == want, style
    for css in (
        "color", "color:", "color:#222 !important", "color:#222}p{", "color:/**/#222", "color:var(--x)", "color:#12",
        "background:url(https://example.com/x.png)", "background:#fff url(x)", "background:u\\72l(x)", "background-image:none", "list-style:url(x)",
        "width:expression(alert(1))", "width:calc(1px)", "behavior:url(x)", "font-family:'x\" onclick=\"y'", "font-family:x\\", "font-family:<b>",
        "position:fixed", "display:none", "display:flex", "opacity:0", "visibility:hidden", "font-size:0", "font-size:1px", "font-size:999px",
        "margin:-9px", "margin:0 0 0 0 0", "height:0", "white-space:pre", "animation:x 1s", "transition:all 1s", "transform:none", "float:left",
        "z-index:1", "overflow:hidden", "filter:none", "content:'x'", "cursor:pointer", "--x:1", "@import:x",
    ):
        try:
            clean_style(css)
        except ValueError:
            rejects(css, wrap(f'<p style="{css.replace(chr(34), "&quot;")}">x</p>'), extract=extract)
        else:
            raise AssertionError(f"应当拒绝: {css}")


def test_rejects():
    for inner in (
        "<script>alert(1)</script>", "<p><script>alert(1)</script></p>", "<style>p{}</style>", "<svg></svg>", "<iframe></iframe>",
        '<p onclick="x()">x</p>', '<p class="x">x</p>', '<p id="x">x</p>', "<p hidden>x</p>",
        "<P>x</P>", "<p style='color:#222'>x</p>", '<p style="color:#222" style="color:#333">x</p>', "<p/>", '<p style="background:&#117;rl(x)">x</p>',
        "<p><!--x-->x</p>", "<p>x<![CDATA[y]]></p>", "<?x?>", "<!doctype html>", "<p>x</ p>", "<p>x</p y>", "<p>1 < 2</p>",
        "<p>x", "<p><strong>x</p></strong>", "x</article><p>y</p>", "<p>\x00</p>", "<p>\x1b</p>", "<p>&#12;</p>",
        "<article>x</article>", "<p><p>x</p></p>", "<p><div>x</div></p>", "<strong><p>x</p></strong>", "<h2><h3>x</h3></h2>", "<br>x</br>",
        "<li>x</li>", "<ul>x</ul>", "<ul><p>x</p></ul>", "<td>x</td>", "<table>x</table>", "<table><td>x</td></table>", "<table><tr>x</tr></table>",
        '<table><tr><td colspan="2">x</td></tr></table>', '<ol start="3"><li>x</li></ol>', '<table border="1"><tr><td>x</td></tr></table>',
    ):
        rejects(inner, wrap(inner), extract=extract)


def test_visible_text():
    def ok(css):
        try:
            return clean_style(css) == css + ";"
        except ValueError:
            return False

    for value in ("#abc", "#aabbcc", "rgb(1, 2, 3)", "red"):
        assert ok(f"color:{value}") and ok(f"background-color:{value}"), value
    for value in ("transparent", "#abc0", "#abcf", "#aabbcc00", "#aabbccff", "rgba(1, 2, 3, 0)", "rgba(1,2,3,.01)", "rgb(1,2,3,0)", "rgba(1,2,3,1)"):
        assert not ok(f"color:{value}"), value
        assert ok(f"background:{value}") and ok(f"background-color:{value}") and ok(f"border:1px solid {value}"), value
    for name, good, bad in (
        ("text-indent", "0 2em 32px 5% -20px -47.5px -48px -.5em -2.5em -3em", "-48.1px -49px -100px -999px -3.1em -4em -30em -1% -100% -3rem -36pt"),
        ("letter-spacing", "0 normal 3px .03em -.5px -1.5px -2px -.05em -0.1em -.1em", "-2.1px -3px -20px -.11em -0.2em -1em -5% -100% -.1rem -1pt"),
    ):
        for value in good.split():
            assert ok(f"{name}:{value}"), (name, value)
        for value in bad.split():
            assert not ok(f"{name}:{value}"), (name, value)

    for value in ("0", "0px", "0%", "0.01", "0.1em", "1px", "10%", "1pt"):
        css = f"line-height:{value}"
        assert ok(css) and clean_style(css, "sup") == clean_style(css, "sub") == css + ";"
        parse(wrap(f'<p>x<sup style="{css}">1</sup></p>'), extract=extract)
        for tag in ("p", "span", "section"):
            rejects(css, wrap(f'<section><{tag} style="{css}">x</{tag}></section>'), extract=extract)
        rejects(css, f'<article style="{css}"><p>x</p></article>', extract=extract)
        rejects(css, f'<section style="{css}"><p>x</p></section>')
    for value in ("normal", "1", "0.9", "1.75", "24px", "150%", "1.5em"):
        assert clean_style(f"line-height:{value}", "p") == f"line-height:{value};"


def test_links():
    first = parse(wrap('<p>见<a style="color:red" href="https://example.com/a?x=1&amp;y=\'2\'#z"><strong>这里</strong></a></p>'), extract=extract)
    assert '<p>见<a href="https://example.com/a?x=1&amp;y=&#x27;2&#x27;#z" style="color:red;"><strong>这里</strong></a></p>' in first
    assert parse(first) == first
    for href in (
        "", "#a", "/a", "//example.com", "javascript:alert(1)", "java&#10;script:alert(1)", "data:text/html,x", "ftp://example.com", "mailto:a@example.com",
        "https:example.com", "https://", "https:///a", " https://example.com", "https://example.com ", "https://example.com/a b", "https://example.com/&#10;x",
        "https://example.com/&quot;x", "https://example.com/&lt;x", "https://example.com/&#8203;x", "https://example.com\\x",
    ):
        rejects(href, wrap(f'<p><a href="{href}">x</a></p>'), extract=extract)
    url = 'href="https://example.com"'
    for inner in ("<a>x</a>", f'<a {url} target="_blank">x</a>', f'<a {url} onclick="x()">x</a>', f"<a {url}><b><a {url}>x</a></b></a>", f'<a {url}><img src="{SRC}" alt=""></a>', f"<span {url}>x</span>"):
        rejects(inner, wrap(f"<p>{inner}</p>"), extract=extract)


def test_images():
    def img(src=SRC, rest=' alt=""'):
        return wrap(f'<p><img src="{src}"{rest}></p>')

    parse(img(), extract=extract)
    for src in (
        "https://example.com/a.jpg", "//example.com/a.jpg", "img-1.jpg", "javascript:alert(1)", "data:text/html;base64,AAAA",
        "data:image/svg+xml;base64,AAAA", "data:image/jpeg;base64,", "data:image/jpeg;base64,AA AA", "",
    ):
        rejects(src, img(src), extract=extract)
    for rest in (' alt="" onerror="x()"', ' alt="" srcset="x"', ' alt="" width="100%"', ' alt="" width="100%" style="max-width:100%"', ' alt="\x00"'):
        rejects(rest, img(rest=rest), extract=extract)
    for ref in ("img-1.jpg", "./images/../a.jpg", "./images/img-1.jpg\n", "./images/img-1.png", './images/img-1.jpg" x="'):
        rejects(ref, img(), extract=lambda src, alt, ref=ref: ref)
    one = f'<img src="{SRC}" alt="">'
    for inner in (f"<p>x{one}</p>", f"<p>{one}{one}</p>", one, f"<p><strong>{one}</strong></p>", f"<div>{one}<p>x</p></div>", f"<div>x{one}</div>"):
        rejects("图片位置", wrap(inner), extract=extract)


def test_root():
    ok = '<section style="color:#222;"><p>x</p></section>'
    assert parse(ok) == ok
    for bad in ("", " ", "x", ok + ok, ok + "x", "x" + ok, wrap("<p>x</p>"), f"<!--image-->{ok}"):
        rejects(bad, bad)
    for bad in (ok, wrap(wrap("")), '<article class="x"><p>x</p></article>', '<article style="position:fixed"><p>x</p></article>'):
        rejects(bad, bad, extract=extract)
    for inner in (
        '<p data-figure="a">x</p>', f'<p><img src="{SRC}" alt=""></p>', '<p><img src="../img-1.jpg" alt=""></p>', '<p><img src="cover-1.jpg" alt=""></p>',
        '<p><img src="img-1.jpg" alt="" style="width:100%" width="100%"></p>', "<!--image--><p>x</p>",
    ):
        rejects(inner, f'<section style="color:#222;">{inner}</section>')


class Events(HTMLParser):
    """用标准解析器另读一遍，不借用被测代码的判断。"""

    def __init__(self, s):
        super().__init__()
        self.got = []
        self.feed(s)
        self.close()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        style = {}
        for d in a.get("style", "").split(";"):
            if d.strip():
                name, value = d.split(":", 1)
                style[name.strip()] = " ".join(value.split())  # 重复声明以最后一个为准
        self.got.append(("section" if tag == "article" else tag, style, a.get("alt")))

    def handle_endtag(self, tag):
        self.got.append("/section" if tag == "article" else "/" + tag)

    def handle_data(self, data):
        self.got.append(re.sub(r"[ \t\r\n]+", " ", data))


def check_page(path):
    page = Path(path).read_text("utf-8")
    start = page.index('<article id="post"')
    fragment = page[start : page.index("</article>", start) + len("</article>")]
    srcs = []

    def numbered(src, alt):
        srcs.append(src)
        return f"./images/img-{len(srcs)}.jpg"

    first = parse(fragment, extract=numbered)
    # 不用 assert 比较，免得失败时把原文打印出来
    if Events(fragment).got != Events(first).got:
        raise SystemExit("实际文章：标签、样式、文字或图片位置有变化")
    again = parse(first)
    if unmark(again) != first or parse(unmark(again)) != again:
        raise SystemExit("实际文章：再次校验的结果不一致")
    if srcs != re.findall(r'src="(data:[^"]+)"', fragment) or again.count("<!--image-->") != len(srcs):
        raise SystemExit("实际文章：图片数量或顺序不一致")
    if re.search(r"\n\s*\n", first) or "data:" in first:
        raise SystemExit("实际文章：结果里有空行或内嵌图片数据")
    print(f"实际文章往返一致：{len(Events(first).got)} 个节点，图片 {len(srcs)} 张，HTML 字符 {len(first)}，{len(first.encode())} 字节")


test_normal()
test_general()
test_style()
test_visible_text()
test_links()
test_rejects()
test_images()
test_root()
if len(sys.argv) > 1:
    check_page(sys.argv[1])
print("全部通过")
