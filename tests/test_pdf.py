"""测试 PDF 文章的转换和比对，不联网。

用法: python3 -I test_pdf.py
最后一项用本机的第一篇文章与人工定稿比较，没有这篇文章时跳过。
"""
import importlib.util
import io
import re
import sys
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, REPO / path)
    m = sys.modules[name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


x, mk = load("xiangenhu", "scripts/sources/xiangenhu.py"), load("make_pdf", "tests/make_pdf.py")
results = []


def check(name, ok, detail=""):
    print("通过" if ok else "失败", name, "" if ok else f"\n  {detail}")
    results.append(bool(ok))


def convert(data, title="标题"):
    try:
        return x.from_pdf(data, title, None), ""
    except x.Stop as e:
        return None, str(e)


data, title, want = mk.article()
got, out = convert(data, title)
check("各种结构都转对，跨页的段落接上", got and got.body == want, got.body if got else out)
gone = {t for _, t, _ in got.removed} if got else set()
check("只去掉页眉页脚、标题和署名", gone == {"胡思有迹第1节", "胡思有迹第2节", "胡思有迹第3节", "1 / 3", "2 / 3", "3 / 3", "测试文章，", "分两行的标题", "胡祥恩和他的 AI 智能体"}, gone)
check("每页重复的小标签没有当成页眉", got and got.body.count("小标签") == 2)
check("看不出来的链接写进说明", got and any("e.com/hidden" in n for n in got.notes), got and got.notes)

html = x.build.render(got.body)
check("红框排成红色", html.count(x.build.REDBOX) == 1 and html.count(x.build.QUOTE) == 1)
check("注释编号是上标，注释在文末，网址写在后面", html.count(f'<sup style="{x.build.MARK}">') == 3 and html.index("第一条注释") > html.index("网页</span>") and "https://e.com/note" in html and html.count(">[1]</sup>") == 1, html[-900:])
same = lambda r=got.removed, h=html, d=data: x.compare_pdf(d, r, h, got_moved)[1]
got_moved = got.moved
check("比对：一致时通过", not same())
for name, a, b in (("少一个字", "最后一段", "最后段"), ("改一个字", "编号一", "编号二"), ("丢一段", "引用一句话。", ""), ("丢一条注释", "第二条注释很长，换行才写完。", ""), ("注释编号错", ">2</sup>", ">3</sup>"), ("丢表格里的字", "b 和 c", "b 和")):
    check(f"比对：能发现{name}", same(h=html.replace(a, b)))
fake = next((p, r.text, [n]) for p, pg in enumerate(x.pdf.pdf_layout.read(data), 1) for n, r in enumerate(pg.runs) if p == 3 and r.text == "小标签")
check("比对：正文被当成页眉时能发现", same(r=[*got.removed, fake], h=html.replace("小标签", "", 2).replace("小标签", "")))

got, _ = convert(data, "网站上的另一个标题")
check("首页标题对不上时保留并提醒", got and "测试文章" in got.body and any("标题" in n for n in got.notes))
b = io.BytesIO()
Image.new("RGB", (40, 30), "red").save(b, "JPEG")
page = [mk.text(45, 600, 12, "图前的一段。"), mk.text(45, 200, 12, "图后的一段。")]
got, out = convert(mk.make([[mk.text(45, 600, 12, "首页")], page], image=(2, b.getvalue())))
check("正文里的图片取出来放回原位", got and re.search(r"图前的一段。\n\n!\[\]\(\./images/fig-1\.jpg\)\n\n图后", got.body) and got.images["fig-1.jpg"] == b.getvalue(), got.body if got else out)
for name, bad, expect in (
    ("没下载完的 PDF", data[: len(data) // 2], "不完整"),
    ("不是 PDF", b"<html>", "不是 PDF"),
    ("没有文字的 PDF", mk.make([[mk.rect(0, 0, 10, 10, "1 0 0")]]), "扫描图片"),
    ("加密的 PDF", data.replace(b"trailer<<", b"trailer<</Encrypt 99 0 R"), "加了密"),
    ("读不出的字", mk.make([[mk.text(45, 600, 12, "甲乙")]]).replace(b"<0000> <FFFF> <0000>", b"<0000> <0001> <0000>"), "读不出来的字"),
    ("含排版符号的原文", mk.make([[mk.text(45, 600, 12, "## 不是标题"), mk.text(45, 560, 12, "一个**星号")]]), "不一致"),
):
    got, out = convert(bad)
    check(f"拒绝{name}", not got and expect in out, got.body if got else out)

first = REPO / "articles/xiangenhu/28d95a24-ai-friend"
if (first / "source/article.pdf").is_file():
    _, front, gold = (first / "article.md").read_text("utf-8").split("---\n", 2)
    got, out = convert((first / "source/article.pdf").read_bytes(), re.search(r"^title: (.+)$", front, re.M)[1])
    check("第一篇自动转换与人工定稿一致", got and got.body == gold.strip().split("\n\n", 1)[1], out)
else:
    print("跳过 第一篇自动转换与人工定稿一致：本机没有这篇文章")
print(f"{sum(results)}/{len(results)}")
raise SystemExit(0 if all(results) else 1)
