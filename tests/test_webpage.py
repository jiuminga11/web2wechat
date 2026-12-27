"""测试上传网页文件的解析和比对，不联网。

用法: python3 -I test_webpage.py
"""
import base64
import contextlib
import importlib.util
import io
import sys
import tempfile
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("webpage", REPO / "scripts/sources/webpage.py")
w = sys.modules["webpage"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)
results = []


def check(name, ok, detail=""):
    print("通过" if ok else "失败", name, "" if ok else f"\n  {detail}")
    results.append(bool(ok))


def picture(size=(600, 400), fmt="JPEG", color="teal"):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, fmt)
    return b.getvalue()


def data(raw, kind="image/jpeg"):
    return f"data:{kind};base64,{base64.b64encode(raw).decode()}"


PAD = "<p>这一段只是为了让正文够长，不参与下面的检查，请忽略它。</p>"
TAIL = "\n\n这一段只是为了让正文够长，不参与下面的检查，请忽略它。"


def body(html, css="", title="标题"):
    """返回 (正文, Page 或报错文字)。同时要求逐字比对通过。"""
    raw = f"<!doctype html><html><head><meta charset=utf-8><title>{title}</title><style>{css}</style></head><body>{html}{PAD}</body></html>".encode()
    try:
        p = w.convert(raw)
    except w.Stop as e:
        return "", str(e)
    diffs = w.compare(raw, p.removed, w.build.render(p.body))[1]
    return (p.body.removesuffix(TAIL).strip() if not diffs else f"比对不一致 {diffs}"), p


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><path d="M1,1H5V5H1z"/></svg>'
for name, html, css, want in (
    ("标题和段落", "<h1>大标题</h1><div>散落的文字<p>一段<b>粗</b>字</p></div><h3>小标题</h3>", "", "## 大标题\n\n散落的文字\n\n一段**粗**字\n\n### 小标题"),
    ("与标题相同的大标题只留一个", "<h1>标题</h1><p>正文</p>", "", "正文"),
    ("没写结束标签", "<p>甲<p>乙<ul><li>一<li>二</ul>", "", "甲\n\n乙\n\n- 一\n- 二"),
    ("换行另起一段", "<p>甲<br>乙</p>", "", "甲\n\n乙"),
    ("引用、有序和嵌套列表", "<blockquote><p>甲</p><p>乙</p></blockquote><ol start=3><li>三</li><li>四</li></ol>", "", "> 甲\n>\n> 乙\n\n3. 三\n4. 四"),
    ("表格", "<table><tr><th>甲</th><th>乙</th></tr><tr><td>1</td><td>2</td></tr></table>", "", "| 甲 | 乙 |\n| --- | --- |\n| 1 | 2 |"),
    ("合并格子的表格按行排", "<table><tr><td colspan=2>甲</td></tr><tr><td>1</td><td>2</td></tr></table>", "", "甲\n\n1　2"),
    ("链接", '<p>见<a href="https://e.com/a">网页</a>和<a href="mailto:a@e.com">a@e.com</a></p>', "", "见[网页](https://e.com/a)和a@e.com"),
    ("按样式表分行", "<div class=r><b>甲</b><a href='https://e.com/'>乙</a></div>", ".r b{display:block}", "**甲**\n\n[乙](https://e.com/)"),
    ("按样式表隐藏", "<p class='x y'>看不见</p><div id=m><i>也看不见</i></div><p>看得见</p>", ".x{display:none}div#m > i{visibility:hidden}", "看得见"),
    ("只在小屏隐藏的仍算看得见", "<p class=x>看得见</p>", "@media(max-width:9px){.x{display:none}}", "看得见"),
    ("后面的样式覆盖前面的", "<p class=x>看得见</p>", ".x{display:none}p.x{display:block}", "看得见"),
    ("脚本和样式不算文字", "<script>var a='<p>假的</p>'</script><noscript>假的</noscript><p>真的</p>", "", "真的"),
    ("注释编号", "<p>正文<sup><a href='#n1'>[1]</a></sup>，10<sup>3</sup>米</p>", "", "正文^[1]^，10^3^米"),
    ("转义字符", "<p>A &amp; B &lt;c&gt;&nbsp;D</p>", "", "A & B <c> D"),
):
    got, p = body(html, css)
    check(name, got == want, f"{got!r}\n  {p if isinstance(p, str) else p.removed}")

got, p = body('<button>按我</button><p hidden>藏着</p><a id=s>保存</a><header>标题</header><svg><text>图</text></svg><p>正文</p>')
check("没放进正文的文字逐条列出", got == "正文" and [(a, b) for a, b, _ in p.removed] == [("按钮", "按我"), ("隐藏的文字", "藏着"), ("按钮", "保存"), ("与标题重复的页眉", "标题"), ("装饰", "图")], p.removed)
got, p = body(f'<img src="{data(picture())}" alt="大图"><img src="{data(SVG, "image/svg+xml")}" alt="码"><img src="{data(picture((9, 9)))}"><img src="https://e.com/a.jpg"><p>正文</p>')
check("图片取出来，二维码按小图显示", got == '![大图](./images/img-1.jpg)\n\n![码](./images/img-2.jpg "240")\n\n正文' and set(p.files) == {"img-1.jpg", "img-2.png"} and p.cover == "./images/img-1.jpg", got)
check("没放进来的图片有提醒", any("e.com/a.jpg" in n for n in p.notes) and any("图标" in n for n in p.notes), p.notes)
img = Image.open(io.BytesIO(p.files["img-2.png"]))
check("二维码的方块画对了位置", img.size == (740, 740) and [img.getpixel(xy)[0] for xy in ((73, 73), (74, 74), (369, 369), (370, 370))] == [255, 0, 0, 255])
check("复杂的矢量图不乱画", all(w.draw_svg(SVG.replace(b"M1,1H5V5H1z", d)) is None for d in (b"M1,1C2,2 3,3 4,4z", b"M1,1L5,5L1,5z")) and w.draw_svg(SVG.replace(b"<path", b'<path transform="scale(2)"')) is None)
got, p = body(f'<video src="{data(b"0000ftyp", "video/mp4")}" poster="{data(picture())}">备用</video>')
check("视频单独取出，原位放封面图", got == "![视频封面](./images/img-1.jpg)" and p.files["video-1.mp4"] == b"0000ftyp" and any("视频 1" in n for n in p.notes), (got, p.notes))
for name, html, expect in (("公式", '<span class="katex">x</span>', "公式"), ("靠脚本显示的网页", None, "几乎没有文字")):
    if html is None:
        PAD, keep = "", PAD
        got, p = body("<div id=root></div>")
        PAD = keep
    else:
        got, p = body(html)
    check(f"拒绝{name}", isinstance(p, str) and expect in p, p)

raw = f"<html><head><meta charset=gb2312><title>标题</title><meta name=author content=作者甲><link rel=canonical href=https://e.com/x></head><body><p>中文内容</p>{PAD}</body></html>".encode("gb18030")
p = w.convert(raw)
check("国标编码、作者和原文链接", p.body.startswith("中文内容") and p.author == "作者甲" and p.url == "https://e.com/x", p)
rendered = w.build.render(p.body)
check("比对：能发现丢字", w.compare(raw, p.removed, rendered.replace("内容", "内"))[1] and not w.compare(raw, p.removed, rendered)[1])

arts = Path(tempfile.mkdtemp(prefix="w2w-page-test-", dir="/tmp/opencode"))


def add(raw, name="a.html"):
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return w.add(raw, name, arts), ""
    except w.Stop as e:
        return None, str(e)


root, _ = add(raw, "圣诞 页面.html")
check("保存原文件和导入记录", root and (root / "source/page.html").read_bytes() == raw and "圣诞 页面.html" in (root / "导入记录.md").read_text("utf-8"))
check("同一个文件不重复保存", "已经上传过" in add(raw)[1])
for name, bad in (("PDF", b"%PDF-1.7"), ("压缩包", b"PK\x03\x04"), ("纯文字", "只有文字".encode()), ("含排版符号", f"<p>2**3 和 4**5</p>{PAD}".encode()), ("层级太深", b"<div>" * 5000 + PAD.encode())):
    root, out = add(bad)
    check(f"拒绝{name}", not root and out and len(list(arts.glob("*/*"))) == 1, out)
print(f"{sum(results)}/{len(results)}")
raise SystemExit(0 if all(results) else 1)
