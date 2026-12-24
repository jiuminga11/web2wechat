"""从 PDF 抽取文字层，与渲染后的正文逐字比对。

用法: python3 -I check_pdf.py <文章目录>
忽略空白、页眉页脚、列表符号；两侧都做 NFKC 归一化。只读。
"""
import difflib
import html
import re
import sys
import unicodedata
import zlib
from pathlib import Path


def load(data):
    objs = {}
    for m in re.finditer(rb"(\d+) 0 obj\b(.*?)\bendobj", data, re.S):
        objs[int(m[1])] = m[2]
    for body in list(objs.values()):
        if b"/ObjStm" in body[:400]:
            raw = stream(body)
            n, first = (int(re.search(k + rb"\s+(\d+)", body)[1]) for k in (rb"/N", rb"/First"))
            nums = list(map(int, raw[:first].split()))
            for i in range(n):
                end = nums[2 * i + 3] if i + 1 < n else len(raw) - first
                objs[nums[2 * i]] = raw[first + nums[2 * i + 1] : first + end]
    return objs


def stream(body):
    m = re.search(rb"stream\r?\n(.*)endstream", body, re.S)
    raw = m[1]
    return zlib.decompressobj().decompress(raw) if b"FlateDecode" in body[: m.start()] else raw


def u16(h):
    return bytes.fromhex(h.decode()).decode("utf-16-be")


def cmap(raw):
    out = {}
    for sec in re.findall(rb"beginbfchar(.*?)endbfchar", raw, re.S):
        for a, b in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", sec):
            out[int(a, 16)] = u16(b)
    for sec in re.findall(rb"beginbfrange(.*?)endbfrange", raw, re.S):
        for a, b, arr, c in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:\[(.*?)\]|<([0-9A-Fa-f]+)>)", sec, re.S):
            lo, hi = int(a, 16), int(b, 16)
            if arr:
                for i, h in enumerate(re.findall(rb"<([0-9A-Fa-f]+)>", arr)):
                    out[lo + i] = u16(h)
            else:
                s = u16(c)
                for i in range(hi - lo + 1):
                    out[lo + i] = s[:-1] + chr(ord(s[-1]) + i)
    return out


def unescape(b):
    esc = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}
    return re.sub(rb"\\([0-7]{1,3}|.)", lambda m: bytes([int(m[1], 8)]) if m[1].isdigit() else esc.get(m[1], m[1]), b, flags=re.S)


def ref(body, key):
    m = re.search(key + rb"\s+(\d+) 0 R", body)
    return int(m[1]) if m else None


def pages(objs):
    def walk(n):
        b = objs[n]
        if b"/Kids" in b:
            for k in re.findall(rb"(\d+) 0 R", re.search(rb"/Kids\s*\[(.*?)\]", b, re.S)[1]):
                yield from walk(int(k))
        else:
            yield b

    root = next(b for b in objs.values() if re.search(rb"/Type\s*/Catalog", b))
    yield from walk(ref(root, rb"/Pages"))


def page_text(objs, page):
    res = objs[ref(page, rb"/Resources")] if ref(page, rb"/Resources") else page
    fr = ref(res, rb"/Font")
    fonts = objs[fr] if fr else re.search(rb"/Font\s*<<(.*?)>>", res, re.S)[1]
    maps = {}
    for name, n in re.findall(rb"/([\w.+-]+)\s+(\d+) 0 R", fonts):
        tu = ref(objs[int(n)], rb"/ToUnicode")
        maps[name] = (cmap(stream(objs[tu])) if tu else {}, b"/Type0" in objs[int(n)])
    c = re.search(rb"/Contents\s*(?:\[(.*?)\]|(\d+) 0 R)", page, re.S)
    ids = re.findall(rb"(\d+) 0 R", c[1]) if c[1] else [c[2]]
    raw = b"\n".join(stream(objs[int(i)]) for i in ids)
    cur, out = ({}, True), []
    tok = rb"/([\w.+-]+)\s+[\d.]+\s+Tf|<([0-9A-Fa-f\s]+)>|\(((?:\\.|[^\\()])*)\)"
    for m in re.finditer(tok, raw, re.S):
        if m[1]:
            cur = maps.get(m[1], ({}, True))
            continue
        code = bytes.fromhex(re.sub(rb"\s", b"", m[2]).decode()) if m[2] else unescape(m[3])
        step = 2 if cur[1] else 1
        for i in range(0, len(code), step):
            g = int.from_bytes(code[i : i + step], "big")
            out.append(cur[0].get(g, "\ufffd"))
    return "".join(out)


def norm(s):
    s = unicodedata.normalize("NFKC", s)
    return re.sub(r"[\s\u200b\u00ad•]", "", s)


def main():
    root = Path(sys.argv[1]).resolve()
    objs = load((root / "source/article.pdf").read_bytes())
    texts = [norm(page_text(objs, p)) for p in pages(objs)]
    total = len(texts)
    pdf = "".join(texts)
    rendered = (root / "preview/wechat.html").read_text("utf-8")
    ours = norm(html.unescape(re.sub(r"<[^>]+>", "", rendered)))
    print("页数", total, "PDF 字符", len(pdf), "正文字符", len(ours), "无法映射", pdf.count("\ufffd"))
    sm = difflib.SequenceMatcher(None, pdf, ours, autojunk=False)
    for op, a, b, c, d in sm.get_opcodes():
        if op != "equal":
            print(f"{op}\tPDF[{pdf[a:b]}]\t正文[{ours[c:d]}]\t…{pdf[max(0, a - 8):a]}")


main()
