"""生成测试用的小 PDF：文字编码、字号、颜色和图形都可以指定。"""
import zlib

CMAP = b"/CIDInit /ProcSet findresource begin begincmap 1 begincodespacerange <0000> <FFFF> endcodespacerange 1 beginbfrange <0000> <FFFF> <0000> endbfrange endcmap"
INK, GREEN, RED = "0.1 0.2 0.2", "0 0.4 0.4", "0.6 0.2 0.1"


def text(x, y, size, s, bold=False, color=INK):
    return f"q {color} rg BT /{'B' if bold else 'R'} {size} Tf 1 0 0 1 {x} {y} Tm <{s.encode('utf-16-be').hex()}> Tj ET Q"


def rect(x, y, w, h, color):
    return f"q {color} rg {x} {y} {w} {h} re f Q"


def dot(x, y, r=2):
    return f"q {RED} rg {x + r} {y} m {x + r} {y + r} {x} {y + r} {x - r} {y} c {x - r} {y - r} {x + r} {y - r} {x + r} {y} c f Q"


def make(pages, links=(), image=None):
    """pages 是每页的绘图指令列表；links 是 [(页码, 左, 下, 右, 上, 网址)]；image 是 (页码, JPG 内容)。"""
    objs = {1: b"<</Type/Catalog/Pages 2 0 R>>", 3: b"<</R 4 0 R/B 5 0 R>>", 8: (b"", CMAP)}
    for n, name, sub in ((4, b"NotoSans-Regular", 6), (5, b"NotoSans-Bold", 7)):
        objs[n] = b"<</Type/Font/Subtype/Type0/BaseFont/%s/Encoding/Identity-H/DescendantFonts[%d 0 R]/ToUnicode 8 0 R>>" % (name, sub)
        objs[sub] = b"<</Type/Font/Subtype/CIDFontType2/BaseFont/%s/DW 1000/W[32 126 500]>>" % name
    if image:
        objs[9] = (b"/Type/XObject/Subtype/Image/Width 40/Height 30/ColorSpace/DeviceRGB/BitsPerComponent 8/Filter/DCTDecode", image[1])
    kids, n = [], 10
    for i, ops in enumerate(pages, 1):
        pic = image and image[0] == i
        ops = [*ops, *(["q 200 0 0 150 45 300 cm /I Do Q"] if pic else [])]
        annots = b"".join(b"<</Type/Annot/Subtype/Link/Rect[%g %g %g %g]/A<</S/URI/URI(%s)>>>>" % (*l[1:5], l[5].encode()) for l in links if l[0] == i)
        objs[n] = b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 500 700]/Contents %d 0 R/Resources<</Font 3 0 R%s>>/Annots[%s]>>" % (n + 1, b"/XObject<</I 9 0 R>>" if pic else b"", annots)
        objs[n + 1] = (b"/Filter/FlateDecode", zlib.compress("\n".join(ops).encode()))
        kids.append(b"%d 0 R" % n)
        n += 2
    objs[2] = b"<</Type/Pages/Count %d/Kids[%s]>>" % (len(kids), b" ".join(kids))
    out = b"%PDF-1.7\n"
    for k, v in sorted(objs.items()):
        body = v if isinstance(v, bytes) else b"<<%s/Length %d>>\nstream\n%s\nendstream" % (v[0], len(v[1]), v[1])
        out += b"%d 0 obj\n%s\nendobj\n" % (k, body)
    return out + b"trailer<</Root 1 0 R>>\n%%EOF\n"


def article():
    """一篇两页的文章，包含各种结构。返回 (PDF, 标题, 应得的正文)。"""
    def frame(n):
        return [text(45, 670, 8, "胡思有迹"), text(400, 670, 8, f"第{n}节"), text(45, 20, 8, f"{n} / 3")]

    notes = lambda n, s: [text(45, 53, 5, str(n)), text(48, 50, 9, s)]  # 三页的脚注都在同一高度
    one = [*frame(1), *notes(1, " 第一条注释。"), text(45, 620, 26, "测试文章，", True), text(45, 585, 26, "分两行的标题", True), text(45, 550, 15, "这里是副标题"), text(45, 520, 10, "胡祥恩和他的 AI 智能体"),
           text(45, 480, 12, "第一段的第一行，写得比较长，一直排到"), text(45, 461, 12, "第二行才结束。"), text(45, 435, 12, "第二段有 AI 和"), text(45, 416, 12, "DOI 链接。"), text(105, 421, 7, "1"),
           rect(45, 380, 3, 20, GREEN), text(60, 386, 12, "引用一句话。", color=GREEN), rect(45, 350, 400, 22, "0.9 1 0.95"), text(206, 356, 12, "甲 = 乙 ÷ 丙", True, GREEN),
           rect(45, 290, 400, 40, "1 0.9 0.9"), text(57, 314, 10, "红框标签", True, RED), text(57, 297, 12, "红框内容。", True, RED),
           text(45, 75, 12, "这一段写到页末还没有")]
    two = [*frame(2), *notes(3, " 见"), text(63, 50, 9, "第三条", color="0 0 0.9"), text(90, 50, 9, "。"), text(45, 640, 18, "一、大标题", True), text(45, 622, 8, "小标签", True, RED), text(45, 600, 12, "正文。"), text(81, 605, 7, "3"),
           dot(48, 574), text(60, 570, 12, "先想。", True, GREEN), text(96, 570, 12, "再问，"), text(60, 551, 12, "接着写。"), dot(48, 529), text(60, 525, 12, "第二条"),
           text(60, 500, 12, "1.　编号一"), text(60, 475, 12, "2.　编号二"),
           rect(45, 440, 400, 20, GREEN), rect(45, 420, 400, 20, "0.9 1 0.95"), rect(45, 400, 400, 20, "1 1 1"),
           text(52, 446, 10, "甲列", True, "1 1 1"), text(200, 446, 10, "乙列", True, "1 1 1"), text(52, 426, 10, "a"), text(200, 426, 10, "b 和 c"), text(52, 406, 10, "d"), text(200, 406, 10, "e"),
           text(45, 370, 14, "红色重点句。", True, RED), text(45, 340, 10, "见 "), text(65, 340, 10, "网页", color="0 0 0.9")]
    three = [*frame(3), text(45, 64, 5, "2"), text(48, 61, 9, " 第二条注释很长，"), text(45, 48, 9, "换行才写完。"), text(45, 640, 12, "说完，在这一页接着说完。"), text(45, 622, 8, "小标签", True, RED), text(45, 600, 12, "最后一段。"), text(105, 605, 7, "2", True), text(112, 600, 12, "后面还有字。")]
    body = """*这里是副标题*

第一段的第一行，写得比较长，一直排到第二行才结束。

第二段有 AI 和 DOI 链接。^1^

> 引用一句话。

`甲 = 乙 ÷ 丙`

>! **红框标签**
>!
>! **红框内容。**

这一段写到页末还没有说完，在这一页接着说完。

#### 小标签

最后一段。^2^后面还有字。

## 一、大标题

#### 小标签

正文。^3^

- **先想。**再问，接着写。
- 第二条

1. 编号一
2. 编号二

| 甲列 | 乙列 |
| --- | --- |
| a | b 和 c |
| d | e |

**红色重点句。**

见 [网页](https://e.com/x)

[^1]: 第一条注释。

[^2]: 第二条注释很长，换行才写完。

[^3]: 见[第三条](https://e.com/note)。"""
    return make([one, three, two], [(3, 60, 335, 90, 352, "https://e.com/x"), (1, 45, 410, 90, 430, "https://e.com/hidden"), (3, 62, 46, 91, 60, "https://e.com/note")]), "测试文章，分两行的标题", body
