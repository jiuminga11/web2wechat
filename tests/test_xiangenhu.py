"""用本机模拟的网站测试 scripts/sources/xiangenhu.py，不联网。

用法: python3 -I test_xiangenhu.py
"""
import contextlib
import importlib.util
import io
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("xiangenhu", REPO / "scripts/sources/xiangenhu.py")
x = importlib.util.module_from_spec(spec)
spec.loader.exec_module(x)

SLUG = "essay-" + "0123abcd" * 3
LINK = f"{x.SITE}/writings/{SLUG}"
buf = io.BytesIO()
Image.new("RGB", (40, 30), "green").save(buf, "WEBP")
site, results = {}, []


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        data = site.get(self.path)
        self.send_response(200 if data else 404)
        self.end_headers()
        self.wfile.write(data if isinstance(data, bytes) else json.dumps(data or {"error": "x"}).encode())


srv = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_port}"


def check(name, ok, detail=""):
    print("通过" if ok else "失败", name, "" if ok else f"\n  {detail}")
    results.append(bool(ok))


def fetch(link=LINK, articles=None, **kw):
    """返回 (文章目录或 None, 输出或错误, articles 目录)。"""
    articles = articles or Path(tempfile.mkdtemp(prefix="hu-fetch-test-", dir="/tmp/opencode"))
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            root = x.fetch(link, articles=articles, site=BASE, **kw)
        return root, out.getvalue(), articles
    except x.Stop as e:
        return None, str(e), articles


def setup(**extra):
    card = f"/api/writings/{SLUG}/assets/card-1.webp"
    first = {"slug": SLUG, "title": "标题", "abstract": "摘要", "author": "Xiangen Hu and his AI Agents", "language": "zh", "format": "html",
             "date": "2025-01-01", "version2Date": "2026-01-01", "illustration": {"url": card}, "html": "<p>第一版</p>", **extra}
    second = {"slug": SLUG, "title": "标题", "edition": 2, "format": "html", "html": "<h2>小标题</h2><p>第二版</p>"}
    site.clear()
    site.update({f"/api/writings/{SLUG}": first, f"/api/writings/{SLUG}?version=2": second, card: buf.getvalue()})


# 选版本和写文件
setup()
root, out, arts = fetch(name="demo")
md = root and (root / "article.md").read_text("utf-8")
check("默认用第 2 版", root and "## 小标题\n\n第二版" in md and f"source_url: {LINK}?version=2" in md, out)
check("保存原件", root and sorted(p.name for p in (root / "source").iterdir()) == ["card.webp", "meta.json", "version-2.json"], out)
check("记录里授权留空", root and "授权：待填写" in (root / "导入记录.md").read_text("utf-8"))
again, out, _ = fetch(articles=arts)
check("换个短名也不重复抓", not again and "已有文件夹" in out, out)
root, out, _ = fetch(version=1)
check("可以指定第 1 版", root and "第一版" in (root / "article.md").read_text("utf-8"), out)
root, out, _ = fetch(LINK + "?version=2")
check("链接里的版本有效", root and "第二版" in (root / "article.md").read_text("utf-8"), out)
for name, change, kw, expect in (
    ("没有的版本", {}, {"version": 3}, "没有第 3 版"),
    ("没见过的格式", {"format": "docx"}, {}, "docx 格式"),
    ("英文文章", {"language": "en"}, {}, "只处理中文"),
    ("没见过的署名", {"author": "Someone"}, {}, "没见过的署名"),
    ("别的网站的链接", {}, {"link": "https://example.com/writings/" + SLUG}, "文章链接"),
):
    setup(**change)
    root, out, arts = fetch(**kw)
    check(f"拒绝{name}", not root and expect in out and not list(arts.iterdir()), out)
setup(version2Date=None)
root, out, _ = fetch()
check("只有一版时用第 1 版", root and "第一版" in (root / "article.md").read_text("utf-8"), out)
site[f"/api/writings/{SLUG}/assets/card-1.webp"] = b"<html>"
root, out, arts = fetch()
check("配图不是图片时停止且不写文件", not root and "不是能识别的图片" in out and not list(arts.iterdir()), out)

# 转换
def katex(tex, mathml, block=False):
    """照网站的样子生成一段公式。"""
    out = (f'<span class="katex"><span class="katex-mathml"><math xmlns="http://www.w3.org/1998/Math/MathML"><semantics>{mathml}<annotation encoding="application/x-tex">{tex}</annotation>'
           '</semantics></math></span><span class="katex-html" aria-hidden="true"><span class="katex-base"><span>不该出现</span></span></span></span>')
    return f'<span class="katex-display">{out}</span>' if block else out


GOOD = {
    "加粗和链接": ('<p>前<strong>粗</strong>中<a href="https://e.com/a_(b)?x=1&amp;y=2">链接</a>后</p>', "前**粗**中[链接](https://e.com/a_%28b%29?x=1&y=2)后"),
    "列表": ("<ul><li>甲</li><li>乙</li></ul><ol><li>丙</li></ol>", "- 甲\n- 乙\n\n1. 丙"),
    "转义字符": ("<p>A &amp; B &lt;c&gt;</p>", "A & B <c>"),
    "整段加粗": ('<p><span style="font-weight:700">全粗</span></p>', "**全粗**"),
    "表格": ("<table><caption>表一</caption><thead><tr><th>甲</th><th>乙</th></tr></thead><tbody><tr><td>1</td><td><strong>2</strong></td></tr></tbody></table>", "#### 表一\n\n| 甲 | 乙 |\n| --- | --- |\n| 1 | **2** |"),
    "斜体": ("<p>见 <em>Nature</em> 论文</p>", "见 *Nature* 论文"),
    "行内公式": (f"<p>温差为 {katex(r'\Delta T', '<mrow><mi mathvariant=\"normal\">Δ</mi><mi>T</mi></mrow>')}，</p>", r"温差为 \(\Delta T\)，"),
    "成行公式": (f"<p>{katex(r'\frac{80}{500}=16\% \qquad k_2', '<mrow><mfrac><mn>80</mn><mn>500</mn></mfrac><mo>=</mo><mn>16</mn><mi>%</mi><mspace/><msub><mi>k</mi><mn>2</mn></msub></mrow>', True)}</p>", r"\[\frac{80}{500}=16\% \qquad k_2\]"),
    "空段落": ('<p><span style="font-weight:400"></span></p><p>字</p>', "字"),
}
for name, (src, want) in GOOD.items():
    got, _ = x.convert(src)
    _, _, diffs = x.compare(src, x.build.render(got))
    check(f"转换{name}", got == want and not diffs, f"{got}\n  {diffs}")
BAD = {
    "图片": '<p>甲<img src="a.png">乙</p>', "列数不齐的表格": "<table><tr><td>1</td><td>2</td></tr><tr><td>1</td></tr></table>", "换行": "<p>甲<br>乙</p>", "又粗又斜": "<p><strong><em>甲</em></strong></p>",
    "脚本": "<script>x</script>", "嵌套列表": "<ul><li>甲<ul><li>乙</li></ul></li></ul>", "未知样式": '<p style="color:red">甲</p>',
    "站内链接": '<p><a href="#h.1">甲</a></p>', "段落外文字": "<p>甲</p>乙", "注释": "<p>甲<!--x--></p>", "没闭合": "<p>甲", "引用": "<blockquote><p>甲</p></blockquote>",
}
for name, src in BAD.items():
    try:
        got = x.convert(src)
    except x.Stop as e:
        got = str(e)
    check(f"不认识的结构报错：{name}", isinstance(got, str) and "位置在" in got, got)

frac = katex(r"\frac{80}{500}", "<mfrac><mn>80</mn><mn>500</mn></mfrac>")
flat = katex(r"80 500", "<mfrac><mn>80</mn><mn>500</mn></mfrac>")
check("比对：能发现分数丢了横线", x.compare(f"<p>{flat}</p>", x.build.render(x.convert(f"<p>{flat}</p>")[0]))[2] and not x.compare(f"<p>{frac}</p>", x.build.render(x.convert(f"<p>{frac}</p>")[0]))[2])
setup(html=f"<p>{katex(r'\\sqrt{2}', '<msqrt><mn>2</mn></msqrt>')}</p>", version2Date=None)
root, out, arts = fetch()
check("不支持的公式会说明", not root and "公式里有不支持的写法" in out and not list(arts.iterdir()), out)

# 比对本身要能发现差异
SRC = '<h2>题</h2><p>甲乙<strong>丙</strong><a href="https://e.com/">丁</a></p><p>戊</p>'
MD = "## 题\n\n甲乙**丙**[丁](https://e.com/)\n\n戊"
check("比对：一致时通过", not x.compare(SRC, x.build.render(MD))[2])
for name, a, b in (("改字", "甲乙", "甲已"), ("丢段落", "\n\n戊", ""), ("丢加粗", "**丙**", "丙"), ("换链接", "e.com/)", "e.org/)"), ("改标题级别", "## 题", "### 题"), ("段落合并", "\n\n戊", "戊")):
    check(f"比对：能发现{name}", x.compare(SRC, x.build.render(MD.replace(a, b)))[2])
for name, src in (("星号", "<p>2**3 与 4**5</p>"), ("井号开头", "<p>## 不是标题</p>"), ("数字列表样的段落", "<p>1. 不是列表</p>"), ("引用符号", "<p>&gt; 不是引用</p>")):
    setup(html=src, version2Date=None)
    root, out, arts = fetch()
    check(f"原文含排版符号时停止：{name}", not root and "逐字比对" in out and not list(arts.iterdir()), out)

print(f"{sum(results)}/{len(results)}")
raise SystemExit(0 if all(results) else 1)
