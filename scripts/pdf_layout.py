"""读出 PDF 每一页的文字（带位置、字号、字体、颜色）、色块、小图形、图片和链接。只用标准库，只读。

只实现文章 PDF 用到的那部分格式；遇到加密或读不出文字编码的 PDF 会报错。
"""
import re
import zlib
from dataclasses import dataclass, replace


class PdfError(Exception):
    pass


@dataclass
class Run:
    """同一次绘制的一段文字。y 是基线，向上为正。"""
    x: float
    y: float
    size: float
    text: str
    x1: float
    font: str
    color: tuple
    url: str = ""
    sup: bool = False  # 注释编号：比同行小、位置抬高的数字
    marks: tuple = ()  # 每个字形的 (起点 x, 文字)，用来按链接范围切开

    @property
    def bold(self):
        return bool(re.search(r"bold|black|heavy|semibold", self.font, re.I))


@dataclass
class Shape:
    x0: float
    y0: float
    x1: float
    y1: float
    fill: tuple | None
    curved: bool

    @property
    def w(self):
        return self.x1 - self.x0

    @property
    def h(self):
        return self.y1 - self.y0


@dataclass
class Page:
    width: float
    height: float
    runs: list
    shapes: list
    images: list  # [(Shape, 对象编号)]
    image_data: dict  # 对象编号 -> (属性, 解压或原始内容)


# ---------- 语法 ----------

class Ref(int):
    pass


class Name(str):
    pass


class Op(str):
    pass


TOKEN = re.compile(rb"""\s+|%[^\r\n]*|(?P<ref>\d+\s+\d+\s+R(?![\w]))|(?P<num>[+-]?(?:\d+\.?\d*|\.\d+))|/(?P<name>[^\s()<>\[\]{}/%]*)
|(?P<dict><<)|(?P<enddict>>>)|<(?P<hex>[0-9A-Fa-f\s]*)>|(?P<str>\()|(?P<arr>\[)|(?P<endarr>\])|(?P<op>[^\s()<>\[\]{}/%]+)|(?P<other>.)""", re.X | re.S)
ESC = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}


def read_string(data, i):
    depth, start = 1, i
    while depth:
        if i >= len(data):
            raise PdfError("PDF 里的字符串没有结束")
        c = data[i]
        i += 2 if c == 92 else 1
        depth += (c == 40) - (c == 41)
    raw = data[start : i - 1]

    def un(m):
        if m[1][:1].isdigit():
            return bytes([int(m[1], 8) & 255])
        return b"" if m[1] in (b"\n", b"\r", b"\r\n") else ESC.get(m[1], m[1])

    return re.sub(rb"\\([0-7]{1,3}|\r\n|.)", un, raw, flags=re.S), i


def tokens(data, i=0):
    """逐个给出 (值, 结束位置)；字典和数组已经组装好。"""
    stack = []
    while i < len(data):
        m = TOKEN.match(data, i)
        i = m.end()
        kind = m.lastgroup
        if kind is None:
            continue
        if kind == "dict" or kind == "arr":
            stack.append((kind, []))
            continue
        if kind == "enddict" or kind == "endarr":
            if not stack:
                continue
            what, items = stack.pop()
            value = items if what == "arr" else dict(zip(items[::2], items[1::2]))
        elif kind == "ref":
            value = Ref(m["ref"].split()[0])
        elif kind == "num":
            value = float(m["num"])
        elif kind == "name":
            value = Name(re.sub(rb"#([0-9A-Fa-f]{2})", lambda h: bytes.fromhex(h[1].decode()), m["name"]).decode("latin1"))
        elif kind == "hex":
            h = re.sub(rb"\s", b"", m["hex"])
            value = bytes.fromhex((h + b"0" * (len(h) % 2)).decode())
        elif kind == "str":
            value, i = read_string(data, i)
        else:
            value = Op(m[0].decode("latin1"))
        if stack:
            stack[-1][1].append({"true": True, "false": False, "null": None}.get(value, value) if isinstance(value, Op) else value)
        else:
            yield value, i


class Doc:
    def __init__(self, data):
        if not data.startswith(b"%PDF"):
            raise PdfError("下载到的不是 PDF")
        if b"%%EOF" not in data[-2048:]:
            raise PdfError("PDF 不完整，可能没有下载完")
        self.raw, self.cache = {}, {}
        i = 0
        # 顺着对象往下走，跳过流的内容，避免把二进制数据误认成对象
        while m := re.compile(rb"(\d+)\s+(\d+)\s+obj\b").search(data, i):
            end = data.find(b"endobj", m.end())
            st = re.compile(rb"stream\r?\n").search(data, m.end(), end if end > 0 else len(data))
            if st:
                head = data[m.end() : st.start()]
                n = re.search(rb"/Length\s+(\d+)(?!\s+\d+\s+R)", head)
                stop = st.end() + int(n[1]) if n else -1
                if stop < 0 or not re.match(rb"\s*endstream", data[stop : stop + 20]):
                    stop = data.find(b"endstream", st.end())
                self.raw[int(m[1])] = (head, data[st.end() : stop])
                i = data.find(b"endobj", stop) + 6
            else:
                self.raw[int(m[1])] = (data[m.end() : end], None)
                i = end + 6
            if i < 6:
                break
        for n in list(self.raw):
            head, body = self.raw[n]
            if body is not None and re.search(rb"/Type\s*/ObjStm", head):
                d, raw = self.get(Ref(n)), self.stream(Ref(n))
                first = int(d["First"])
                nums = [int(x) for x in raw[:first].split()][: 2 * int(d["N"])]
                for k in range(0, len(nums), 2):
                    stop = first + nums[k + 3] if k + 3 < len(nums) else len(raw)
                    self.raw.setdefault(nums[k], (raw[first + nums[k + 1] : stop], None))
        if re.search(rb"/Encrypt\s+\d+", data[-4096:]):
            raise PdfError("PDF 加了密，读不出文字")

    def get(self, v):
        while isinstance(v, Ref):
            if v not in self.cache:
                head = self.raw.get(int(v), (b"null", None))[0]
                self.cache[v] = next((t for t, _ in tokens(head)), None)
            v = self.cache[v]
        return None if isinstance(v, Op) else v

    def stream(self, ref):
        d, body = self.get(ref), self.raw[int(ref)][1] or b""
        fs = self.get(d.get("Filter")) or []
        for f in fs if isinstance(fs, list) else [fs]:
            if f != "FlateDecode" or d.get("DecodeParms"):
                raise PdfError(f"PDF 用了不支持的压缩方式 {f}")
            body = zlib.decompressobj().decompress(body)
        return body

    def pages(self):
        root = next((self.get(Ref(n)) for n, (h, _) in self.raw.items() if re.search(rb"/Type\s*/Catalog", h)), None)
        if not root:
            raise PdfError("PDF 里找不到目录")

        def walk(ref, inherited):
            node = self.get(ref)
            if not isinstance(node, dict):
                raise PdfError("PDF 缺页，可能没有下载完")
            merged = {**inherited, **{k: node[k] for k in ("Resources", "MediaBox", "Rotate") if k in node}}
            if "Kids" in node:
                for kid in self.get(node["Kids"]):
                    yield from walk(kid, merged)
            else:
                yield {**node, **merged}

        yield from walk(root["Pages"], {})


# ---------- 字体 ----------

def u16(b):
    return b.decode("utf-16-be", "replace")


def read_cmap(raw):
    out, args = {}, []
    for t, _ in tokens(raw):
        if not isinstance(t, Op):
            args.append(t)
            continue
        if t == "endbfchar":
            for a, b in zip(args[::2], args[1::2]):
                out[int.from_bytes(a, "big")] = u16(b)
        elif t == "endbfrange":
            for a, b, c in zip(args[::3], args[1::3], args[2::3]):
                lo, hi = int.from_bytes(a, "big"), int.from_bytes(b, "big")
                for k in range(hi - lo + 1):
                    if isinstance(c, list):
                        if k < len(c):
                            out[lo + k] = u16(c[k])
                    else:
                        s = u16(c)
                        out[lo + k] = s[:-1] + chr(ord(s[-1]) + k)
        args = []
    return out


class Font:
    def __init__(self, doc, ref):
        d = doc.get(ref)
        self.name = str(d.get("BaseFont", "")).split("+")[-1]
        self.wide = d.get("Subtype") == "Type0"
        self.map = read_cmap(doc.stream(d["ToUnicode"])) if "ToUnicode" in d else {}
        self.widths, self.default = {}, 1000.0
        if self.wide:
            sub = doc.get(doc.get(d["DescendantFonts"])[0])
            self.default = float(sub.get("DW", 1000))
            w, i = [doc.get(x) for x in doc.get(sub.get("W")) or []], 0
            while i + 1 < len(w):
                if isinstance(w[i + 1], list):
                    self.widths.update({int(w[i]) + k: v for k, v in enumerate(w[i + 1])})
                    i += 2
                else:
                    self.widths.update(dict.fromkeys(range(int(w[i]), int(w[i + 1]) + 1), w[i + 2]))
                    i += 3
        else:
            self.default = 550.0
            first = int(d.get("FirstChar", 0))
            self.widths = {first + k: doc.get(v) for k, v in enumerate(doc.get(d.get("Widths")) or [])}

    def decode(self, b):
        """返回每个字形的 (文字, 宽度/1000)。没标明文字、又比一个汉字宽得多的字形是连写的破折号，记作 ⸺。"""
        step = 2 if self.wide else 1
        codes = [int.from_bytes(b[i : i + step], "big") for i in range(0, len(b), step)]
        plain = (lambda c: "\ufffd") if self.wide else (lambda c: bytes([c]).decode("cp1252", "replace"))
        width = lambda c: self.widths.get(c, self.default) / 1000
        return [(self.map.get(c) or ("\u2e3a" if self.wide and width(c) >= 1.5 else plain(c)), width(c)) for c in codes]


# ---------- 页面内容 ----------

def mul(a, b):
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3], a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


def at(m, x, y):
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def color(op, a):
    if op in ("rg", "RG"):
        return tuple(round(x, 2) for x in a[-3:])
    if op in ("g", "G"):
        return (round(a[-1], 2),) * 3
    if op in ("k", "K"):
        return tuple(round((1 - x) * (1 - a[-1]), 2) for x in a[-4:-1])
    nums = [x for x in a if isinstance(x, float)]
    return color("rg", nums) if len(nums) == 3 else color("k", nums) if len(nums) == 4 else color("g", nums) if len(nums) == 1 else (0, 0, 0)


def run_content(doc, data, resources, ctm, page, fonts, depth=0):
    res = doc.get(resources) or {}
    font_refs, xobjects = doc.get(res.get("Font")) or {}, doc.get(res.get("XObject")) or {}
    gs = {"ctm": ctm, "fill": (0, 0, 0), "stroke": (0, 0, 0), "font": None, "size": 0.0, "tc": 0.0, "tw": 0.0, "tl": 0.0, "tz": 1.0, "rise": 0.0}
    saved, args, path, curved = [], [], [], False
    tm = tlm = (1, 0, 0, 1, 0, 0)

    def paint(fill, stroke):
        nonlocal path, curved
        for sub in path:
            pts = [at(gs["ctm"], *p) for p in sub]
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            page.shapes.append(Shape(min(xs), min(ys), max(xs), max(ys), gs["fill"] if fill else None, curved))
        path, curved = [], False

    def show(b):
        nonlocal tm
        if gs["font"] is None:
            raise PdfError("PDF 里有文字没有指定字体")
        glyphs, adv, marks = gs["font"].decode(b), 0.0, []
        for ch, w in glyphs:
            marks.append((adv, ch))
            adv += (w * gs["size"] + gs["tc"] + (gs["tw"] if ch == " " and not gs["font"].wide else 0)) * gs["tz"]
        text = "".join(ch for ch, _ in glyphs)
        full = mul(tm, gs["ctm"])
        x, y = at(full, 0, gs["rise"])
        x1, _ = at(full, adv, gs["rise"])
        size = gs["size"] * (full[2] ** 2 + full[3] ** 2) ** 0.5
        if text:
            page.runs.append(Run(x, y, size, text, x1, gs["font"].name, gs["fill"],
                                 marks=tuple((at(full, a, gs["rise"])[0], ch) for a, ch in marks)))
        tm = mul((1, 0, 0, 1, adv, 0), tm)

    for t, end in tokens(data):
        if not isinstance(t, Op):
            args.append(t)
            continue
        a, args = args, []
        if t == "q":
            saved.append(dict(gs))
        elif t == "Q":
            gs = saved.pop() if saved else gs
        elif t == "cm":
            gs["ctm"] = mul(tuple(a[-6:]), gs["ctm"])
        elif t == "BT":
            tm = tlm = (1, 0, 0, 1, 0, 0)
        elif t == "Tf":
            ref = font_refs.get(a[0])
            if ref is None:
                raise PdfError(f"PDF 里找不到字体 {a[0]}")
            if ref not in fonts:
                fonts[ref] = Font(doc, ref)
            gs["font"], gs["size"] = fonts[ref], a[1]
        elif t in ("Td", "TD"):
            tlm = tm = mul((1, 0, 0, 1, a[0], a[1]), tlm)
            if t == "TD":
                gs["tl"] = -a[1]
        elif t == "Tm":
            tlm = tm = tuple(a[-6:])
        elif t == "T*":
            tlm = tm = mul((1, 0, 0, 1, 0, -gs["tl"]), tlm)
        elif t in ("Tc", "Tw", "TL", "Ts"):
            gs[{"Tc": "tc", "Tw": "tw", "TL": "tl", "Ts": "rise"}[t]] = a[0]
        elif t == "Tz":
            gs["tz"] = a[0] / 100
        elif t == "Tj":
            show(a[0])
        elif t in ("'", '"'):
            tlm = tm = mul((1, 0, 0, 1, 0, -gs["tl"]), tlm)
            show(a[-1])
        elif t == "TJ":
            for x in a[0]:
                if isinstance(x, bytes):
                    show(x)
                else:
                    tm = mul((1, 0, 0, 1, -x / 1000 * gs["size"] * gs["tz"], 0), tm)
        elif t in ("rg", "g", "k", "sc", "scn"):
            gs["fill"] = color(t, a)
        elif t == "re":
            x, y, w, h = a[-4:]
            path.append([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
        elif t == "m":
            path.append([(a[0], a[1])])
        elif t == "l" and path:
            path[-1].append((a[0], a[1]))
        elif t in ("c", "v", "y") and path:
            curved = True
            path[-1] += [(a[i], a[i + 1]) for i in range(0, len(a) - 1, 2)]
        elif t in ("f", "F", "f*", "B", "B*", "b", "b*"):
            paint(True, t[0] in "Bb")
        elif t in ("S", "s"):
            paint(False, True)
        elif t == "n":
            path, curved = [], False
        elif t == "Do":
            ref = xobjects.get(a[0])
            d = doc.get(ref) or {}
            if d.get("Subtype") == "Form" and depth < 8:
                m = mul(tuple(doc.get(d.get("Matrix")) or (1, 0, 0, 1, 0, 0)), gs["ctm"])
                run_content(doc, doc.stream(ref), d.get("Resources", resources), m, page, fonts, depth + 1)
            elif d.get("Subtype") == "Image":
                xs, ys = zip(*(at(gs["ctm"], *p) for p in ((0, 0), (1, 1))))
                page.images.append((Shape(min(xs), min(ys), max(xs), max(ys), None, False), ref))
                info = {k: doc.get(v) for k, v in d.items()}
                flate = info.get("Filter") in ("FlateDecode", ["FlateDecode"]) and not info.get("DecodeParms")
                page.image_data[int(ref)] = (info, doc.stream(ref) if flate else doc.raw[int(ref)][1])
        elif t == "BI":
            raise PdfError("PDF 里有内嵌小图，暂不支持")


def link(run, left, right, url):
    """把落在链接范围内的字切出来，标上网址。"""
    ends = [m[0] for m in run.marks[1:]] + [run.x1]
    out = []
    for (x, ch), end in zip(run.marks, ends):
        u = url if left <= (x + end) / 2 <= right else run.url
        if out and out[-1].url == u:
            out[-1] = replace(out[-1], text=out[-1].text + ch, x1=end, marks=(*out[-1].marks, (x, ch)))
        else:
            out.append(replace(run, x=x, x1=end, text=ch, url=u, marks=((x, ch),)))
    return out


def read(data):
    doc, fonts, out = Doc(data), {}, []
    for p in doc.pages():
        if p.get("Rotate"):
            raise PdfError("PDF 有旋转过的页面，暂不支持")
        x0, y0, x1, y1 = [doc.get(v) for v in doc.get(p["MediaBox"])]
        page = Page(x1 - x0, y1 - y0, [], [], [], {})
        c = p.get("Contents")
        parts = doc.get(c) if isinstance(doc.get(c), list) else [c]
        run_content(doc, b"\n".join(doc.stream(r) for r in parts if r), p.get("Resources"), (1, 0, 0, 1, -x0, -y0), page, fonts)
        for ref in doc.get(p.get("Annots")) or []:
            a = doc.get(ref) or {}
            action = doc.get(a.get("A")) or {}
            uri = action.get("URI")
            if a.get("Subtype") != "Link" or not isinstance(doc.get(uri), bytes):
                continue
            r = [doc.get(v) for v in doc.get(a["Rect"])]
            left, right, low, high = min(r[0], r[2]) - x0, max(r[0], r[2]) - x0, min(r[1], r[3]) - y0, max(r[1], r[3]) - y0
            page.runs = [part for run in page.runs for part in (
                link(run, left, right, doc.get(uri).decode("latin1")) if low - 1 <= run.y + run.size * 0.3 <= high + 1 else [run])]
        out.append(page)
    if not any(p.runs for p in out):
        raise PdfError("PDF 里没有文字，可能是扫描图片")
    return out
