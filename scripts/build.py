"""把 article.md 渲染成公众号可粘贴的行内样式 HTML，并生成预览页。

用法: python3 -I build.py <文章目录>
读取 article.md 和 source/ 里的图片，生成 images/、draft.html 和 preview/。不联网。

图片写成 ./images/<名字>.jpg，由 source/<名字>.webp|png|jpg|jpeg 转换而来。封面用 cover 字段
指定，正文图片写在正文里，两者可以相同也可以不同。
"""
import html
import re
import sys
from pathlib import Path

from PIL import Image

INK, GREEN, RED, TINT = "#20343b", "#00695c", "#a63d22", "#ebf4f2"

ROOT = f"font-size:16px;line-height:1.8;color:{INK};text-align:left;"
P = "margin:0 0 18px"
LEAD = "margin:0 0 28px;text-align:center;font-size:15px;color:#5f7076;"
KEY = f"margin:26px 0;font-size:17px;font-weight:bold;color:{RED};"
H = {
    2: f"margin:48px 0 20px;padding-bottom:8px;border-bottom:2px solid {GREEN};font-size:20px;line-height:1.5;font-weight:bold;color:#14303a;",
    3: f"margin:34px 0 14px;font-size:18px;line-height:1.5;font-weight:bold;color:{GREEN};",
    4: f"margin:20px 0 12px;font-size:16px;font-weight:bold;color:{GREEN};",
}
QUOTE = f"margin:0 0 20px;padding:2px 0 2px 14px;border-left:3px solid {GREEN};color:{GREEN};"
REDBOX = f"margin:0 0 20px;padding:12px 14px;border:1px solid {RED};border-left-width:4px;background:#fdf1ed;color:{RED};"
FORMULA = f"margin:0 0 20px;padding:10px 8px;background:{TINT};text-align:center;font-size:15px;font-weight:bold;color:{GREEN};"
ITEM = "margin:0 0 12px;padding-left:20px;text-indent:-20px;"
LINK = f"color:{GREEN};"
SUP = "font-size:12px;color:#5f7076;"
REFS = "margin:36px 0 0;padding-top:12px;border-top:1px solid #cfe0dc;font-size:13px;line-height:1.7;color:#5f7076;"
REF = "margin:0 0 6px;word-break:break-all;"
MARK = f"font-size:11px;line-height:0;vertical-align:super;color:{GREEN};"  # 正文里的注释编号
NOTES = "margin:36px 0 0;padding-top:14px;border-top:1px solid #cfe0dc;font-size:13px;line-height:1.7;color:#5f7076;"
NOTEHEAD = "margin:0 0 6px;font-weight:bold;"
NOTE = "margin:0 0 8px;overflow-wrap:anywhere;"
NOTEURL = "word-break:break-all;color:#7a878b;"
MATH = "font-family:'Times New Roman',Georgia,serif;white-space:nowrap;"
MATHGAP = "　 "  # 并排公式之间的空隙
VAR = "font-style:italic;"
FRAC = "display:inline-block;vertical-align:middle;margin:0 3px;text-align:center;font-size:15px;line-height:1.35;"
NUM = f"display:block;padding:0 3px;border-bottom:1px solid {INK};"
DEN = "display:block;padding:0 3px;"
SUBSCRIPT = SUPERSCRIPT = "font-size:11px;line-height:1;"
MATHBLOCK = f"margin:0 0 20px;padding:10px 8px;background:{TINT};text-align:center;font-size:17px;line-height:2;"
SYMBOLS = {
    "Delta": "Δ", "Sigma": "Σ", "Omega": "Ω", "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ϵ", "varepsilon": "ε", "theta": "θ",
    "lambda": "λ", "mu": "μ", "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ", "phi": "ϕ", "varphi": "φ", "omega": "ω", "eta": "η", "kappa": "κ",
    "times": "×", "div": "÷", "cdot": "⋅", "pm": "±", "approx": "≈", "neq": "≠", "ne": "≠", "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥",
    "rightarrow": "→", "to": "→", "infty": "∞", "sum": "∑", "%": "%", "$": "$", "&": "&", "#": "#", "{": "{", "}": "}",
}
TABLE = "width:100%;margin:0 0 22px;border-collapse:collapse;font-size:14px;line-height:1.6;"


def math(tex):
    """把一小部分 TeX 排成带样式的文字：分数、上下标、希腊字母和常用符号。不认识的命令报错。"""
    toks = re.findall(r"\\[A-Za-z]+|\\.|[^\s]", tex)
    i = 0

    def bad(what):
        raise SystemExit(f"公式里有不支持的写法 {what}: {tex[:60]}")

    def group():
        nonlocal i
        if i >= len(toks):
            bad("（不完整）")
        if toks[i] == "{":
            i += 1
            out = seq("}")
            i += 1
            return out
        return atom()

    def atom():
        nonlocal i
        t = toks[i]
        i += 1
        if t in (r"\frac", r"\dfrac", r"\tfrac"):
            a, b = group(), group()
            return f'<span style="{FRAC}"><span style="{NUM}">{a}</span><span style="{DEN}">{b}</span></span>'
        if t in ("_", "^"):
            return f'<sub style="{SUBSCRIPT}">{group()}</sub>' if t == "_" else f'<sup style="{SUPERSCRIPT}">{group()}</sup>'
        if t == "{":
            i -= 1
            return group()
        if t in (r"\quad", r"\,", r"\;", r"\ ", r"\!", r"\left", r"\right"):
            return "" if t in (r"\!", r"\left", r"\right") else " "
        if t[0] == "\\":
            s = SYMBOLS.get(t[1:]) or bad(t)
            return html.escape(s) if not s.isalpha() or s.isupper() else f'<span style="{VAR}">{s}</span>'
        if t in "}&~":
            bad(t)
        if t.isascii() and t.isalpha():
            return f'<span style="{VAR}">{t}</span>'
        t = html.escape({"-": "−", "*": "∗"}.get(t, t))
        return f" {t} " if t in ("=", "+", "&lt;", "&gt;") else t

    def seq(end=None):
        out = []
        while i < len(toks) and toks[i] != end:
            out.append(atom())
        if end and i >= len(toks):
            bad("（括号不配对）")
        return "".join(out)

    parts = []
    for part in re.split(r"\\qquad", tex):  # 并排的几个式子各自成块，窄屏时可以换行
        toks, i = re.findall(r"\\[A-Za-z]+|\\.|[^\s]", part), 0
        parts.append(f'<span style="{MATH}">{seq()}</span>')
    return MATHGAP.join(parts)


def inline(text, strong=GREEN):
    formulas = []

    def keep(m):
        formulas.append(math(m[1]))
        return f"\ue000{len(formulas) - 1}\ue001"

    text = html.escape(re.sub(r"\\\((.+?)\\\)", keep, text), quote=False)
    text = re.sub(r"\*\*(.+?)\*\*", rf'<strong style="color:{strong};">\1</strong>', text)
    text = re.sub(r"(?<!\*)\*([^*\s](?:[^*]*[^*\s])?)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(r"\^(\[?\d{1,3}(?:[,，–-]\d{1,3})*\]?)\^", rf'<sup style="{MARK}">\1</sup>', text)
    return re.sub("\ue000(\\d+)\ue001", lambda m: formulas[int(m[1])], text)


def table(rows):
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    cells.pop(1)
    n = len(cells[0])
    if any(len(r) != n for r in cells):
        raise SystemExit(f"表格各行的列数不一样: {rows[0][:40]}")
    if cells[0][0] == "题号":
        widths, center = ["14%", "70%", "16%"], {0, 2}
    elif n == 3:
        widths, center = ["28%", "33%", "39%"], set()
    elif n > 3:
        widths, center = ["auto"] * n, set()
    elif all(len(r[0]) <= 3 for r in cells):  # 第一列只有题号
        widths, center = ["14%", "auto"], {0}
    else:
        first = "50%" if "篇幅" in cells[0][0] else "32%"
        widths, center = [first, "auto"], set()
    out = [f'<table style="{TABLE}"><tbody>']
    for i, row in enumerate(cells):
        bg = GREEN if i == 0 else (TINT if i % 2 else "#fff")
        head = ";color:#fff;font-weight:bold" if i == 0 else ""
        out.append(f'<tr style="background:{bg}{head}">')
        for j, cell in enumerate(row):
            s = "padding:8px;border:1px solid #cfe0dc"
            if i == 0:
                s += f";width:{widths[j]}"
            if j in center:
                s += ";text-align:center"
            if i and j == 0:
                s += ";font-weight:bold"
            out.append(f'<td style="{s}">{inline(cell)}</td>')
        out.append("</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def links(rendered):
    """公众号正文不能放外链：链接文字后加编号，网址列在文末。"""
    urls = []

    def mark(m):
        if m[2] not in urls:
            urls.append(m[2])
        return f'<span style="{LINK}">{m[1]}</span><sup style="{SUP}">[{urls.index(m[2]) + 1}]</sup>'

    rendered = re.sub(r'\[([^\[\]]+)\]\((https?://[^\s()<>"]+)\)', mark, rendered)
    if not urls:
        return rendered
    items = "".join(f'<p style="{REF}">[{i}] {u}</p>' for i, u in enumerate(urls, 1))
    return f'{rendered}\n<section style="{REFS}"><p style="{REF}">文中链接</p>{items}</section>'


def spacing(rendered):
    """编号后面紧跟文字时留一点空：句末约两个半角空格，句中一个。用样式留空，不加字符。"""
    def gap(m):
        before = re.sub(r"<[^>]*>", "", rendered[max(0, m.start() - 300) : m.start()])
        return f'<sup style="{m[1]}margin-right:{8 if re.search(r"[。！？!?…][”’」』）)]*$", before) else 4}px;">'

    follow = r"(?=[^<]*</sup>(?:</?(?:strong|em|span)\b[^>]*>)*[\w(（“‘《「『【])"
    return re.sub(rf'<sup style="({re.escape(SUP)}|{re.escape(MARK)})">{follow}', gap, rendered)


def endnotes(notes):
    """文末的注释。里面的链接直接写出网址，不和“文中链接”混着编号。"""
    if not notes:
        return ""
    items = ""
    for n, t in notes:
        urls = []
        text = re.sub(r'\[([^\[\]]+)\]\((https?://[^\s()<>"]+)\)', lambda m: urls.append(m[2]) or m[1], inline(t))
        items += f'<p style="{NOTE}">{html.escape(n)} {text}' + "".join(f'<span style="{NOTEURL}"> {u}</span>' for u in dict.fromkeys(urls)) + "</p>"
    return f'\n<section style="{NOTES}"><p style="{NOTEHEAD}">注释</p>{items}</section>'


def render(body):
    out, notes = [], []
    for block in re.split(r"\n\s*\n", body.strip()):
        block = block.strip()
        if not block:
            continue
        lines = block.split("\n")
        if m := re.fullmatch(r'!\[(.*?)\]\((\S*?)(?: "(\d+)")?\)', block):
            width = f"width:{m[3]}px;max-width:100%;margin:0 auto" if m[3] else "width:100%"  # 小图和二维码不拉满
            out.append(f'<!--image--><p style="margin:0 0 20px;"><img src="{Path(m[2]).name}" alt="{html.escape(m[1])}" style="display:block;{width};"></p><!--/image-->')
        elif m := re.fullmatch(r"\[\^([^\]]+)\]: (.+)", block):
            notes.append((m[1], m[2]))
        elif m := re.fullmatch(r"(#{2,4}) (.+)", block):
            out.append(f'<p style="{H[len(m[1])]}">{inline(m[2])}</p>')
        elif block.startswith(">"):
            red = block.startswith(">!")  # 原文的红框
            paras = [x for x in (l.lstrip(">! " if red else "> ").strip() for l in lines) if x]
            inner = "".join(
                f'<p style="margin:0{"" if i == len(paras) - 1 else " 0 10px"};">{inline(x, RED if red else GREEN)}</p>' for i, x in enumerate(paras)
            )
            out.append(f'<section style="{REDBOX if red else QUOTE}">{inner}</section>')
        elif block.startswith("|"):
            out.append(table(lines))
        elif re.match(r"(- |\d+\. )", block):
            for l in lines:
                m = re.match(r"(-|\d+\.) (.+)", l)
                mark = "•" if m[1] == "-" else m[1]
                out.append(
                    f'<p style="{ITEM}"><span style="display:inline-block;width:20px;text-indent:0;color:{RED};">{mark}</span>{inline(m[2])}</p>'
                )
        elif m := re.fullmatch(r"\\\[(.+)\\\]", block):
            out.append(f'<p style="{MATHBLOCK}">{math(m[1])}</p>')
        elif m := re.fullmatch(r"`(.+)`", block):
            out.append(f'<p style="{FORMULA}">{inline(m[1])}</p>')
        elif m := re.fullmatch(r"\*\*((?:(?!\*\*).)+)\*\*", block):
            out.append(f'<p style="{KEY}">{inline(m[1])}</p>')
        elif m := re.fullmatch(r"\*([^*]+)\*", block):
            out.append(f'<p style="{LEAD}">{inline(m[1])}</p>')
        else:
            if len(lines) != 1:
                raise SystemExit(f"无法识别的多行段落: {block[:40]}")
            out.append(f'<p style="{P}">{inline(block)}</p>')
    rendered = "\n".join(out)
    if m := re.search(r"!\[.*?\]\(.*?\)", rendered):
        raise SystemExit(f"图片要单独成段: {m[0][:60]}")
    main, sep, refs = spacing(links(rendered)).partition(f'\n<section style="{REFS}">')
    return f'<section style="{ROOT}">' + main + endnotes(notes) + sep + refs + "</section>"


def make_image(root, ref):
    """把 ./images/<名字>.jpg 对应的原图转成 JPG，返回文件名。"""
    m = re.fullmatch(r"\./images/([\w-]+)\.jpg", ref)
    if not m:
        raise SystemExit(f"图片路径须写成 ./images/<名字>.jpg: {ref}")
    found = [p for e in ("webp", "png", "jpg", "jpeg") if (p := root / "source" / f"{m[1]}.{e}").exists()]
    if not found and m[1] == "body":  # 第一篇文章的 body.jpg 来自 card.webp
        found = [p for p in [root / "source/card.webp"] if p.exists()]
    if len(found) != 1:
        raise SystemExit(f"{ref} 在 source/ 里应有一张同名原图，找到 {len(found)} 张")
    img = Image.open(found[0])
    if getattr(img, "n_frames", 1) > 1:
        raise SystemExit(f"不支持动图: {found[0].name}")
    if img.has_transparency_data:  # 透明处垫白，否则会变黑
        img = img.convert("RGBA")
        img = Image.alpha_composite(Image.new("RGBA", img.size, "white"), img)
    name = f"{m[1]}.jpg"
    for side, quality in ((None, 90), (1600, 88), (1200, 80)):  # 微信只收 1MB 以内的图，超过就缩小
        if side:
            img.thumbnail((side, side * 3))
        for p in (root / "images" / name, root / "preview" / name):
            img.convert("RGB").save(p, quality=quality, optimize=True)
        if p.stat().st_size < 1_000_000:
            return name
    raise SystemExit(f"{name} 缩小后仍达到 1MB，微信不收，请先缩小 source/ 里的原图")


def image_rows(cover, rendered):
    """预览页“发布素材”里的图片行，以及复制正文时的提示。"""
    def row(label, note, name):
        return f'<div class="row"><b>{label}</b><span>{html.escape(note)}</span><a class="dl" href="{name}" download="{name}">打开图片</a></div>'

    parts = re.split(r'<!--image-->.*?<img src="([^"]+)".*?<!--/image-->', rendered, flags=re.S)
    names, before, text = parts[1::2], [], ""
    for p in parts[:-1:2]:
        text += re.sub(r"\s", "", html.unescape(re.sub(r"<[^>]+>", "", p)))
        before.append(text[-12:])
    if names == [cover] and not before[0]:
        return row("配图", "封面和文首共用这一张，需手动上传", cover), "带排版复制，不含文首配图"
    rows = [row("封面", "只作封面，不在正文里，需手动上传" if cover not in names else "正文里也用到，需手动上传", cover)]
    for i, (name, tail) in enumerate(zip(names, before), 1):
        rows.append(row(f"配图 {i}", f"粘贴正文后，插到“{tail}”之后" if tail else "粘贴正文后，插到文首", name))
    return "\n".join(rows), "带排版复制，不含配图" if names else "带排版复制"


PAGE = """<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>公众号排版预览</title>
<style>
body{margin:0;background:#eef1f0;font-family:-apple-system,"PingFang SC","Noto Sans CJK SC","Microsoft YaHei",sans-serif;color:#20343b}
.panel,.paper{box-sizing:border-box;max-width:677px;margin:0 auto;background:#fff}
.panel{margin:16px auto;padding:20px;border:1px solid #cfe0dc}
.panel h2{margin:0 0 12px;font-size:17px}
.row{display:flex;gap:12px;align-items:flex-start;padding:10px 0;border-top:1px solid #e3ebe9;font-size:14px;line-height:1.6}
.row b{flex:0 0 64px}.row span{flex:1;overflow-wrap:anywhere}
button,.dl{flex:none;min-height:36px;padding:6px 14px;border:1px solid #00695c;background:#fff;color:#00695c;font:inherit;font-size:14px;cursor:pointer;text-decoration:none;box-sizing:border-box}
button.main{background:#00695c;color:#fff}
button:focus-visible,.dl:focus-visible{outline:3px solid #a63d22;outline-offset:2px}
.paper{padding:24px 16px 48px}
.paper h1{margin:0 0 12px;font-size:22px;line-height:1.4}
.by{margin:0 0 22px;font-size:15px;color:#7a878b}
</style></head><body>
<div class="panel"><h2>发布素材（这一栏不会进入文章）</h2>
<div class="row"><b>标题</b><span id="t">@@TITLE@@</span><button data-c="t">复制</button></div>
<div class="row"><b>作者</b><span id="a">@@AUTHOR@@</span><button data-c="a">复制</button></div>
<div class="row"><b>摘要</b><span id="d">@@DIGEST@@</span><button data-c="d">复制</button></div>
<div class="row"><b>原文链接</b><span id="u">@@URL@@</span><button data-c="u">复制</button></div>
@@IMAGES@@
<div class="row"><b>正文</b><span id="msg" role="status">@@COPYNOTE@@</span><button class="main" id="copy">复制正文</button></div>
</div>
<div class="paper"><h1>@@TITLE@@</h1><p class="by">@@AUTHOR@@</p><div id="body">@@BODY@@</div></div>
<template id="clean">@@CLEAN@@</template>
<script>
function put(h,t){var ok=false;function on(e){e.preventDefault();if(h)e.clipboardData.setData("text/html",h);e.clipboardData.setData("text/plain",t);ok=true}
document.addEventListener("copy",on);try{document.execCommand("copy")}finally{document.removeEventListener("copy",on)}return ok}
document.querySelectorAll("[data-c]").forEach(function(b){b.onclick=function(){b.textContent=put("",document.getElementById(b.dataset.c).textContent)?"已复制":"请手动选中复制"}});
document.getElementById("copy").onclick=function(){var c=document.getElementById("clean");document.getElementById("msg").textContent=put(c.innerHTML,c.content.textContent)?"已复制，到公众号编辑器里粘贴":"浏览器阻止了复制，请手动选中下方正文复制"};
</script></body></html>
"""


def main():
    root = Path(sys.argv[1]).resolve()
    _, front, body = (root / "article.md").read_text("utf-8").split("---\n", 2)
    meta = dict(l.split(": ", 1) for l in front.strip().split("\n"))
    for key, limit in (("title", 32), ("author", 16), ("digest", 120)):
        if len(meta[key]) > limit:
            print(f"提示：{key} 超过 {limit} 字，现在 {len(meta[key])} 字，导入前须改短")
    out = root / "preview"
    out.mkdir(exist_ok=True)
    (root / "images").mkdir(exist_ok=True)
    rendered = render(body)
    cover = make_image(root, meta["cover"])
    for ref in dict.fromkeys(re.findall(r'^!\[.*?\]\((\S*?)(?: "\d+")?\)\s*$', body, re.M)):
        if ref != meta["cover"]:
            make_image(root, ref)
    clean = re.sub(r"<!--image-->.*?<!--/image-->\n?", "", rendered, flags=re.S)
    (out / "wechat.html").write_text(clean, "utf-8")
    # 接口导入用：保留文首图片，src 由 push_draft.py 换成微信图床地址
    (root / "draft.html").write_text(re.sub(r"<!--/?image-->", "", rendered), "utf-8")
    page = PAGE
    for k, v in (("TITLE", meta["title"]), ("AUTHOR", meta["author"]), ("DIGEST", meta["digest"]), ("URL", meta["source_url"])):
        page = page.replace(f"@@{k}@@", html.escape(v))
    images, note = image_rows(cover, rendered)
    page = page.replace("@@IMAGES@@", images).replace("@@COPYNOTE@@", note)
    page = page.replace("@@BODY@@", rendered).replace("@@CLEAN@@", clean)
    (out / "index.html").write_text(page, "utf-8")
    text = html.unescape(re.sub(r"<[^>]+>", "", clean))
    print("标题", len(meta["title"]), "摘要", len(meta["digest"]), "正文字数", len(re.sub(r"\s", "", text)), "HTML 字符", len(clean))


if __name__ == "__main__":
    main()
