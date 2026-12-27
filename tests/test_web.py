"""测试导入网页 web/server.py：文章网站和微信接口都用本机模拟，不联网、不用真实密钥。

用法: python3 -I test_web.py [<playwright-core 路径> <chrome 路径> <截图目录>]
给出后三项时，再用浏览器走一遍完整流程（须经 heavy-run 运行）。
"""
import base64
import contextlib
import http.client
import importlib.util
import io
import json
import os
import re
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="w2w-web-test-", dir="/tmp/opencode"))
SECRET, TOKEN, PASSWORD = "a1" * 16, "MOCK-TOKEN-VALUE", "test-password-1"
results, calls, drafts, fault, site = [], [], {}, {}, {}
hold = threading.Event()  # 放开前，模拟网站一直不给 PDF
hold.set()


def picture(color, fmt="WEBP", size=(900, 600)):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, fmt)
    return b.getvalue()


class Mock(BaseHTTPRequestHandler):
    """同时扮演文章网站和微信接口。"""

    def log_message(self, *a):
        pass

    def do_GET(self):
        path, _, _ = self.path.partition("?")
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not path.startswith("/cgi-bin/"):
            out = site.get(self.path)
            if self.path.endswith("/pdf") and out:
                hold.wait(10)
            self.send_response(200 if out else 404)
            self.end_headers()
            return self.wfile.write(out if isinstance(out, bytes) else json.dumps(out or {}).encode())
        name = path.removeprefix("/cgi-bin/")
        calls.append(name)
        if fault.get(name) == "drop":
            return self.connection.close()
        if name in fault:
            out = fault[name]
        elif name == "stable_token":
            out = {"access_token": TOKEN}
        elif name == "draft/count":
            out = {"total_count": len(drafts)}
        elif name == "media/uploadimg":
            out = {"url": "http://mmbiz.qpic.cn/x"}
        elif name == "material/add_material":
            out = {"media_id": "COVER"}
        elif name == "draft/add":
            drafts[f"D{len(drafts) + 1}"] = json.loads(body)["articles"][0]
            out = {"media_id": f"D{len(drafts)}"}
        else:
            out = {"news_item": [drafts[json.loads(body)["media_id"]]]}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(out, ensure_ascii=False).encode())

    do_POST = do_GET


mock = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
threading.Thread(target=mock.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{mock.server_port}"
os.environ.update(HOME=str(TMP), WECHAT_API_BASE_FOR_TEST=BASE, NO_PROXY="127.0.0.1")
cred = TMP / ".config/hu-wechat-mp/credentials.json"
cred.parent.mkdir(parents=True)
cred.write_text(json.dumps({"appid": "wx" + "0" * 16, "secret": SECRET}))
cred.chmod(0o600)

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("make_pdf", REPO / "tests/make_pdf.py")
make_pdf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(make_pdf)
spec = importlib.util.spec_from_file_location("server", REPO / "web/server.py")
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)
w.ARTICLES, w.SITE, w.HEAVY = TMP / "articles", BASE, []
w.ARTICLES.mkdir()
w.save_login("tester", PASSWORD)
log = open(TMP / "server.log", "w", encoding="utf-8")
w.print = lambda *a, **k: print(*a, file=log, flush=True)
web = w.serve(0)
threading.Thread(target=web.serve_forever, daemon=True).start()
PORT = web.server_port


def essay(n, title="标题", **extra):
    slug = f"essay-{n:08x}" + "ab" * 8
    card = f"/api/writings/{slug}/assets/card-1.webp"
    first = {"slug": slug, "title": title, "abstract": "摘要", "author": "Xiangen Hu and his AI Agents", "language": "zh", "format": "html",
             "version2Date": "2026-01-01", "illustration": {"url": card}, "html": "<p>第一版</p>", **extra}
    second = {"slug": slug, "title": title, "edition": 2, "format": "html", "html": '<h2>小标题</h2><p>第二版 &lt;b&gt; <a href="https://e.com/">链接</a></p>' + "<p>一段比较长的文字，用来看排版。</p>" * 12}
    site.update({f"/api/writings/{slug}": first, f"/api/writings/{slug}?version=2": second, card: picture("teal")})
    return f"{w.source.SITE}/writings/{slug}"


def pdf_essay(n):
    data, title, body = make_pdf.article()
    link = essay(n, title, format="pdf", version2Date=None, html=None, pdfUrl=f"/api/writings/essay-{n:08x}{'ab' * 8}/pdf")
    site[f"/api/writings/essay-{n:08x}{'ab' * 8}/pdf"] = data
    return link, body


def ask(method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    c.request(method, path, body, headers or {})
    r = c.getresponse()
    text = r.read().decode("utf-8", "replace")
    assert SECRET not in text and TOKEN not in text and "wx000" not in text and "Traceback" not in text, text
    return r, text


def login(pw=PASSWORD, user='tester'):
    r, _ = ask("POST", "/login", urllib.parse.urlencode({"user": user, "password": pw}))
    return r.status, (r.getheader("Set-Cookie") or "").split(";")[0]


def api(path, data, **headers):
    r, text = ask("POST", path, json.dumps(data), {"Cookie": COOKIE, "X-Requested-With": "web2wechat", **headers})
    out = json.loads(text)
    return finish(out["job"]) if "job" in out else (r.status, out)


def job():
    return json.loads(ask("GET", "/api/job", headers={"Cookie": COOKIE})[1])


def finish(number):
    """等后台抓取结束，折算成一次请求的结果。"""
    while (j := job())["state"] == "run" or w.BUSY.locked():
        assert j["id"] == number
        time.sleep(0.02)
    return (200, {"folder": j["folder"]}) if j["state"] == "done" else (400, {"error": j["error"]})


def check(name, ok, detail=""):
    print("通过" if ok else "失败", name, "" if ok else f"\n  {detail}")
    results.append(bool(ok))


# 登录
ids = re.findall(r'\bid="([^"]+)"', w.PAGE)
check("页面里的编号不重复", len(ids) == len(set(ids)), [i for i in ids if ids.count(i) > 1])
link = essay(1)
COOKIE = ""
check("没登录看不到文章", "已抓取" not in ask("GET", "/")[1] and ask("GET", "/view/00000001/")[0].status == 401)
check("没登录不能操作", api("/api/fetch", {"link": link})[0] == 403 and not list(w.ARTICLES.iterdir()))
check("密码不对进不去", login("wrong")[0] == 401)
code, COOKIE = login()
admin = web.accounts.resolve(COOKIE.partition('=')[2])
check("登录", code == 303 and "已抓取" in ask("GET", "/", headers={"Cookie": COOKIE})[1])
check("别的网站发来的请求被拒", api("/api/fetch", {"link": link}, **{"Sec-Fetch-Site": "cross-site"})[0] == 403 and api("/api/fetch", {"link": link}, **{"X-Requested-With": "x"})[0] == 403)
check("密码文件只有本人可读", all(p.stat().st_mode & 0o077 == 0 for p in w.CONF.iterdir()))

# 抓取和预览
code, r = api("/api/fetch", {"link": f"  {link} "})
F = r.get("folder")
root = w.ARTICLES / "xiangenhu" / str(F)
check("贴链接后抓取并排版", code == 200 and (root / "draft.html").is_file(), r)
r, view = ask("GET", f"/view/{F}/", headers={"Cookie": COOKIE})
check("预览是第 2 版且不能运行脚本", "第二版 &lt;b&gt;" in view and "script-src" not in r.getheader("Content-Security-Policy") and "default-src 'none'" in r.getheader("Content-Security-Policy"), view[:500])
check("封面图能打开", ask("GET", f"/view/{F}/card.jpg", headers={"Cookie": COOKIE})[0].getheader("Content-Type") == "image/jpeg")
site_calls = dict(site)
site.clear()
check("同一链接再贴一次直接打开", api("/api/fetch", {"link": link}) == (200, {"folder": F}))
site.update(site_calls)
code, r = api("/api/fetch", {"link": link, "version": 1})
F1 = r.get("folder")
check("可以改看第 1 版，两版分开存", code == 200 and F1 == f"{F}-v1" and "第一版" in (w.ARTICLES / "xiangenhu" / F1 / "article.md").read_text("utf-8"), r)
for name, bad in (("别的网站", "https://example.com/writings/essay-1"), ("本机地址", BASE + "/x"), ("空链接", "")):
    check(f"拒绝{name}", api("/api/fetch", {"link": bad})[0] == 400)
code, r = api("/api/fetch", {"link": essay(2, html="<p>甲<br>乙</p>", version2Date=None)})
check("不认识的结构会说明原因", code == 400 and "不认识的结构" in r["error"] and not list(w.ARTICLES.glob("*/00000002*")), r)
for bad in ("../../etc", "..", "x/y", "", None):
    check(f"文件夹名不对时拒绝：{bad}", api("/api/save", {"folder": bad, "title": "a", "author": "b", "digest": "c"})[0] == 400)


def info(folder):
    text = ask("GET", f"/a/{folder}", headers={"Cookie": COOKIE})[1]
    return json.loads(re.search(r'id="data">(.*?)</script>', text, re.S)[1])["article"]


# PDF 文章在后台抓取
link5, body5 = pdf_essay(5)
hold.clear()
r, text = ask("POST", "/api/fetch", json.dumps({"link": link5}), {"Cookie": COOKIE, "X-Requested-With": "web2wechat"})
number = json.loads(text)["job"]
check("PDF 抓取时马上返回，可以查进度", job()["state"] == "run" and job()["text"])
check("抓取没结束时不接别的操作", api("/api/check", {})[0] == 409)
check("重新打开首页能接上进度", f'"job": {number}' in ask("GET", "/", headers={"Cookie": COOKIE})[1])
check("没登录看不到进度", "state" not in ask("GET", "/api/job")[1])
hold.set()
code, r = finish(number)
root5 = w.ARTICLES / "xiangenhu" / r["folder"]
check("PDF 文章抓取并排版", code == 200 and w.read_meta(root5)[1].strip() == body5 and (root5 / "draft.html").is_file(), r)
page5 = info(root5.name)
check("文章页显示核对结果和没放进正文的文字", "字" in page5["check"]["done"] and not page5["check"]["errors"] and any("胡思有迹" in t for t in page5["left"]), page5)
kept5 = (root5 / "draft.html").read_text("utf-8")
(root5 / "draft.html").write_text(kept5.replace("最后一段", "最后段"), "utf-8")
broken = info(root5.name)
calls.clear()
code, r = api("/api/send", {"folder": root5.name, "print": broken["print"], "confirm": True})
check("和原文对不上时不能存草稿", broken["check"]["errors"] and code == 400 and "对不上" in r["error"] and not calls, (broken["check"], r))
(root5 / "draft.html").write_text(kept5, "utf-8")
check("改回来后恢复正常", not info(root5.name)["check"]["errors"])
chk = subprocess.run([sys.executable, "-I", str(REPO / "scripts/sources/xiangenhu.py"), "check", str(root5)], capture_output=True, text=True)
check("排版后可以再比对一次", chk.returncode == 0 and "通过" in chk.stdout, chk.stdout + chk.stderr)
site[f"/api/writings/essay-00000006{'ab' * 8}/pdf"] = None
code, r = api("/api/fetch", {"link": essay(6, format="pdf", version2Date=None, pdfUrl=f"/api/writings/essay-00000006{'ab' * 8}/pdf")})
check("PDF 下载失败会说明，之后还能继续用", code == 400 and "取 PDF" in r["error"] and api("/api/check", {})[1]["ok"], r)


# 修改
fields = {"folder": F, "title": "新标题 </script>", "author": "胡祥恩", "digest": "新摘要"}
code, r = api("/api/save", {**fields, "cover": base64.b64encode(picture("red", "JPEG")).decode()})
check("改标题摘要、换封面", code == 200 and r["article"]["title"] == "新标题 </script>" and r["article"]["cover"] == "cover-1.jpg" and not r["article"]["problem"], r)
check("网站原图保留", (root / "source/card.webp").is_file())
check("正文没有变", w.read_meta(root)[1].count("第二版") == 1 and info(F)["title"] == "新标题 </script>")
def body_of(folder):
    return w.read_meta(w.article(admin, folder))[1]


text_before = body_of(F)
code, r = api("/api/save", {**fields, "top": True})
check("封面图可以放到正文开头", code == 200 and r["article"]["top"] and body_of(F).startswith("\n![](./images/cover-1.jpg)\n\n") and not r["article"]["check"]["errors"], body_of(F)[:200])
check("预览开头就是这张图", re.search(r'<main id="copy-body">\s*<section[^>]*><p[^>]*><img src="cover-1.jpg"', ask("GET", f"/view/{F}/", headers={"Cookie": COOKIE})[1]))
check("再保存一次不会放两张", api("/api/save", {**fields, "top": True})[0] == 200 and body_of(F).count("![") == 1)
code, r = api("/api/save", {**fields, "cover": base64.b64encode(picture("blue", "JPEG")).decode(), "top": True})
check("换封面时开头这张跟着换", body_of(F).startswith("\n![](./images/cover-2.jpg)\n\n") and body_of(F).count("![") == 1, body_of(F)[:200])
code, r = api("/api/save", {**fields, "top": False})
check("取消后恢复原样", not r["article"]["top"] and body_of(F) == text_before, body_of(F)[:200])
api("/api/save", {**fields, "top": True})
check("超长摘要不保存", api("/api/save", {**fields, "digest": "长" * 121})[0] == 400 and info(F)["digest"] == "新摘要")
code, r = api("/api/save", {**fields, "author": "胡祥恩与他的 AI 智能体"})
check("混排署名折合 11 字，拒绝保存且不截断", code == 400 and "作者有 11 字，最多 8 字" in r["error"] and info(F)["author"] == fields["author"])
code, r = api("/api/save", {**fields, "author": "胡祥恩与AI智能体"})
check("混排署名恰好 8 字可以保存", code == 200 and r["article"]["author"] == "胡祥恩与AI智能体" and not r["article"]["problem"])
check("换行不会混进字段", api("/api/save", {**fields, "title": "甲\ncover: ./x"})[1]["article"]["title"] == "甲 cover: ./x" and info(F)["cover"] == "cover-2.jpg")
check("不是图片的封面被拒", api("/api/save", {**fields, "cover": base64.b64encode(b"<svg>").decode()})[0] == 400)
code, r = api("/api/fetch", {"link": essay(3, "很长的标题" * 7, version2Date=None)})
long = info(r["folder"])
check("标题过长时提示修改", "最多 32 字" in long["problem"], long)
check("标题过长也能先看预览", "第一版" in ask("GET", f"/view/{long['folder']}/", headers={"Cookie": COOKIE})[1])
check("识别时的提醒显示在文章页", any("隐" in n or "看不出来" in n for n in info(root5.name)["notes"]), info(root5.name)["notes"])
code, r = api("/api/save", {**fields, "folder": long["folder"]})
check("改短后恢复正常", code == 200 and not r["article"]["problem"], r)
code, r = api("/api/fetch", {"link": essay(4, illustration=None, version2Date=None)})
bare = info(r["folder"])
code, no_preview = api('/api/verify-theme', {'folder':bare['folder'], 'mode':'template', 'theme':'hu'})
check('还没生成预览时选模板会说明原因', code==400 and '封面' in no_preview['error'])
code, r = api("/api/save", {**fields, "folder": bare["folder"], "cover": base64.b64encode(picture("red", "JPEG")).decode()})
check("没有配图时提示选封面，选后正常", "选一张封面" in bare["problem"] and code == 200 and not r["article"]["problem"], (bare, r))

# 上传单独的网页文件
def upload(raw, name="页面.html", **headers):
    r, text = ask("POST", "/api/upload", raw, {"Cookie": COOKIE, "X-Requested-With": "web2wechat", "X-File-Name": urllib.parse.quote(name), **headers})
    return r.status, json.loads(text)


def webpage(author="", text="第一段文字"):
    uri = lambda raw, kind: f"data:{kind};base64,{base64.b64encode(raw).decode()}"
    return (f'<html><head><meta charset="utf-8"><title>上传的网页</title><meta name="author" content="{author}"></head><body><button>按我</button><p>{text}，后面再写长一点，凑够字数。</p>'
            f'<video src="{uri(b"0000ftypisom", "video/mp4")}" poster="{uri(picture("navy", "JPEG"), "image/jpeg")}"></video><p>结尾<script>alert(1)</script></p></body></html>').encode()


def with_cover(text):
    jpeg = base64.b64encode(picture('purple', 'JPEG', (940, 400))).decode()
    asset = f'<aside hidden><a download="横版封面.jpg" href="data:image/jpeg;base64,{jpeg}">封面</a></aside>'
    return webpage(text=text).replace(b'</body>', asset.encode()+b'</body>')


check("没登录不能上传", upload(webpage(), Cookie="")[0] == 403)
check("别的网站不能代为上传", upload(webpage(), **{"Sec-Fetch-Site": "cross-site"})[0] == 403)
styled = ('<html><head><style>.lead{font-size:21px;color:#173f3b}</style></head><body><h1>标题</h1>'
          '<article><p class="lead">这里是正文里的长句子，用来核对保存后的实际样式。<sup>〔1〕</sup></p></article>'
          '<aside>这不是正文</aside></body></html>').encode()
code, r = upload(styled)
fmt = r['folder']
view = lambda: ask('GET', f'/view/{fmt}/', headers={'Cookie': COOKIE})[1]
check('没有封面仍然预览原排版，暂时不能存草稿', code == 200 and '封面' in info(fmt)['problem'] and 'font-size:21px;color:#173f3b' in view() and '这不是正文' not in view())
code, r = api('/api/save', {'folder':fmt, 'title':'新标题', 'author':'作者', 'digest':'摘要', 'cover':base64.b64encode(picture('navy', 'JPEG')).decode(), 'top':True})
check('换封面再排版，保留原样式、上标和独立正文', code == 200 and not r['article']['problem'] and not r['article']['check']['errors'] and 'font-size:21px;color:#173f3b' in view() and '<sup>〔1〕</sup>' in view() and view().count('<img ') == 1)
check('同个文件重复上传仍打开已编辑版本', upload(styled)[1] == {'folder':fmt} and info(fmt)['title'] == '新标题')
special = ('<article style="color:#222"><p>正文里的模板标记应当保留为普通文字，不能再次替换。@@BODY@@</p>'
           f'<p><img src="data:image/jpeg;base64,{base64.b64encode(picture("navy", "JPEG")).decode()}" alt="@@CLEAN@@"></p></article>').encode()
code, r = upload(special)
sample_root = w.article(admin, r['folder'])
preview = (sample_root/'preview/index.html').read_text('utf-8')
check('图片说明和文章里的预览模板标记不会重复展开', 'alt="@@CLEAN@@"' in preview and preview.count('@@BODY@@</p>') == 2 and preview.count('<img ') == 1)
sample_draft = sample_root/'draft.html'
sample_draft.write_text(sample_draft.read_text('utf-8').replace('color:#222;', 'color:#123;'), 'utf-8')
check('文字相同但排版变了也会拦住', any('排版不一致' in e for e in info(sample_root.name)['check']['errors']))
code, r = upload(with_cover('选图测试'))
pick = r['folder']
meta = info(pick)
check('自动采用明确横版封面，正文图可切换', meta['cover'] == 'option-1.jpg' and [c['name'] for c in meta['covers']] == ['option-1.jpg','img-1.jpg'], meta['covers'])
form = dict(folder=pick, title='选图', author='测试', digest='摘要', top=False)
original = body_of(pick)
for wrong in ('../cover.jpg', 'option-99.jpg', 'cover-1.jpg', ['img-1.jpg']):
    check('只能选本篇已有候选', api('/api/save', {**form, 'cover_choice':wrong})[0] == 400 and info(pick)['cover'] == 'option-1.jpg')
code, r = api('/api/save', {**form, 'cover_choice':'img-1.jpg'})
check('切换封面不改正文，重新打开仍保留', code == 200 and info(pick)['cover']=='img-1.jpg' and body_of(pick)==original and not r['article']['problem'])
code, r = api('/api/save', {**form, 'cover_choice':'option-1.jpg', 'cover':base64.b64encode(picture('green','JPEG')).decode()})
check('手动上传优先且可重新选回', code==200 and r['article']['cover']=='cover-1.jpg' and r['article']['covers'][-1]['name']=='cover-1.jpg')
check('重新上传相同文件不会覆盖手动封面', upload(with_cover('选图测试'))[1]['folder']==pick and info(pick)['cover']=='cover-1.jpg')
code, r = api('/api/save', {**form, 'cover_choice':'option-1.jpg', 'top':True})
check('明确勾选文首图时才放入正文', code==200 and body_of(pick).startswith('\n![](./images/option-1.jpg)\n\n') and not r['article']['check']['errors'])
code, r = api('/api/save', {**form, 'cover_choice':'cover-1.jpg'})
check('取消文首图并选回手动封面', code==200 and body_of(pick)==original and info(pick)['cover']=='cover-1.jpg')
check('链接文章不能跨来源选图', api('/api/save', {**fields, 'cover_choice':'img-1.jpg'})[0]==400)
code, r = upload(webpage())
U = r.get("folder")
page = info(U)
check("上传网页并排版", code == 200 and page["upload"] and "作者还没有填" in page["problem"] and page["cover"] == "img-1.jpg", (r, page))
check("预览里没有脚本和按钮", (v := ask("GET", f"/view/{U}/", headers={"Cookie": COOKIE})[1]) and "第一段文字" in v and "alert" not in v and "按我" not in v, v)
check("上传的网页也显示核对结果", "字" in page["check"]["done"] and any("按我" in t for t in page["left"]), page)
check("按钮和视频在提醒里", any("按我" in n for n in page["notes"]) and any("视频 1" in n for n in page["notes"]), page["notes"])
r, _ = ask("GET", f"/file/{U}/{page['videos'][0]}", headers={"Cookie": COOKIE})
check("视频可以下载，只当附件", r.status == 200 and "attachment" in r.getheader("Content-Disposition"))
check("没登录不能下载视频", "attachment" not in (ask("GET", f"/file/{U}/video-1.mp4")[0].getheader("Content-Disposition") or ""))
check("原网页不能直接打开", ask("GET", f"/file/{U}/page.html", headers={"Cookie": COOKIE})[0].status == 404)
check("同一个文件再传一次直接打开", upload(webpage())[1] == {"folder": U})
check("不是网页时说明原因", upload(b"%PDF-1.7")[0] == 400)
check("没填作者不能存", api("/api/send", {"folder": U, "print": "", "confirm": True})[0] == 400)
mine = {"folder": U, "title": "上传的网页", "author": "作者甲", "digest": "摘要"}
check("原文链接写错不保存", api("/api/save", {**mine, "source_url": "javascript:alert(1)"})[0] == 400)
code, r = api("/api/save", {**mine, "source_url": ""})
check("填好作者后可以导入，原文链接可以不填", code == 200 and not r["article"]["problem"] and r["article"]["source_url"] == "", r)
check("抓取的文章不能改原文链接", api("/api/save", {**fields, "source_url": "https://e.com/"})[1]["article"]["source_url"].startswith(w.source.SITE))
before = len(drafts)
code, r = api("/api/send", {"folder": U, "print": info(U)["print"], "confirm": True})
check("上传的网页存进草稿箱", r.get("ok") and len(drafts) == before + 1 and drafts[f"D{before + 1}"]["content_source_url"] == "" and "授权：待填写" not in (w.ARTICLES / "upload" / U / "导入记录.md").read_text("utf-8"), r)
drafts.clear()

# 上传中途断开：说清楚断在哪里，不留程序报错
crashes = []
web.handle_error = lambda *a: crashes.append(sys.exc_info()[0].__name__)


def raw_post(path, body, claim, how, **headers):
    """只发 body 而声称有 claim 字节。how：close 关闭，reset 重置，half 发完等回应，stall 停住不发。"""
    s = socket.create_connection(("127.0.0.1", PORT), timeout=10)
    head = {"Host": "x", "Cookie": COOKIE, "X-Requested-With": "web2wechat", "Content-Length": claim, **headers}
    s.sendall((f"POST {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in head.items()) + "\r\n").encode() + body)
    out = b""
    if how == "half":
        s.shutdown(socket.SHUT_WR)
    if how == "reset":
        time.sleep(0.1)  # 让服务先读到前面的部分
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    if how in ("half", "stall"):
        while piece := s.recv(65536):
            out += piece
    s.close()
    head, _, text = out.partition(b"\r\n\r\n")
    return (int(head.split()[1]), json.loads(text)) if out else (0, {})


def until(ok):
    end = time.time() + 10
    while not (found := ok()) and time.time() < end:
        time.sleep(0.02)
    return found


def logged(since=0):
    log.flush()
    return (TMP / "server.log").read_text("utf-8")[since:]


def interrupted(path, how, word, **headers):
    """断一次，返回回应；日志里要有对应的原因和字节数，且没有程序报错。"""
    since, w.Handler.timeout = len(logged()), 0.5 if how == "stall" else 20
    out = raw_post(path, b"x" * 1000, 5000, how, **headers)
    found = until(lambda: crashes or (word in logged(since) and "1000/5000" in logged(since)))
    time.sleep(0.05)
    w.Handler.timeout = 20
    return out, bool(found) and not crashes


for how, word in (("close", "对方提前结束"), ("half", "对方提前结束"), ("reset", "连接被重置"), ("stall", "等待超时")):
    crashes.clear()
    out, clean = interrupted("/api/upload", how, word)
    check(f"整份上传中断（{how}）时日志说明原因，没有程序报错", clean and out[0] == (400 if how in ("half", "stall") else 0), (out, crashes, logged()[-300:]))
crashes.clear()

# 分段上传
SEG = 512 * 1024
adds, real_add, gate = [], w.webpage.add, threading.Event()
gate.set()


def slow_add(*a):
    adds.append(1)
    gate.wait(20)
    return real_add(*a)


w.webpage.add = slow_add


def part(key, data, offset, size, name="秘密文件名.html", **headers):
    r, text = ask("POST", "/api/upload-part", data, {"Cookie": COOKIE, "X-Requested-With": "web2wechat", "X-Upload-Id": key, "X-Upload-Size": str(size), "X-Upload-Offset": str(offset), "X-File-Name": urllib.parse.quote(name), **headers})
    return r.status, json.loads(text)


def big(text, size=1_300_000):
    """超过两段的网页，后面用注释凑长度，各处内容不同。"""
    raw = webpage(text=text)
    fill = "".join(f"{i:07d} " for i in range((size - len(raw)) // 8)).encode()
    return raw.replace(b"</body>", b"<!--" + fill + b"--></body>")


def fresh():
    keys.append(secrets.token_hex(16))
    return keys[-1]


keys, busy, restart = [], lambda r: r[0] == 409 and r[1].get("busy") is True and r[1]["error"], lambda r: r[0] == 409 and r[1].get("restart") is True and r[1]["error"]
refused = lambda r, code: r[0] == code and r[1].get("error") and "folder" not in r[1] and "next" not in r[1]

A, k = big("分段上传的第一篇"), fresh()
n = len(A)
check("没登录不能分段上传", refused(part(k, A[:SEG], 0, n, Cookie=""), 403) and not w.UPLOAD)
check("别的网站不能代为分段上传", refused(part(k, A[:SEG], 0, n, **{"Sec-Fetch-Site": "cross-site"}), 403) and refused(part(k, A[:SEG], 0, n, **{"X-Requested-With": "x"}), 403) and not w.UPLOAD)
check("整个文件超限被拒", refused(part(k, b"x", 0, w.webpage.LIMIT + 1), 413) and not w.UPLOAD)
head = {"X-Upload-Id": k, "X-Upload-Size": n, "X-Upload-Offset": 0}
check("一段超过 512 KiB 被拒", refused(raw_post("/api/upload-part", b"", SEG + 1, "half", **head), 413) and not w.UPLOAD)
bad = [part("A" * 32, b"x", 0, 9), part(k[:-1], b"x", 0, 9), part(k, b"", 0, 9), part(k, b"x", 0, 0), part(k, b"xx", 8, 9), part(k, b"x", -1, 9), part(k, b"x", 0, "²"), part(k, b"x", "", 9)]
check("编号、大小、起点不对都被拒", all(refused(r, 400) for r in bad) and not w.UPLOAD, bad)

check("一段没传完时标明可以重试", raw_post("/api/upload-part", b"x", 9, "half", **head)[1].get("retry") is True and "retry" not in bad[0][1] and not w.UPLOAD)
check("第一段", part(k, A[:SEG], 0, n) == (200, {"next": SEG}))
check("同一段重发不会重复", part(k, A[:SEG], 0, n) == (200, {"next": SEG}) and part(k, A[:1000], 0, n) == (200, {"next": SEG}))
out, clean = interrupted("/api/upload-part", "half", "对方提前结束", **{**head, "X-Upload-Offset": SEG})
check("一段没传完时不算数", refused(out, 408) and clean and len(w.UPLOAD["data"]) == SEG, out)
for how, word in (("close", "对方提前结束"), ("reset", "连接被重置"), ("stall", "等待超时")):
    out, clean = interrupted("/api/upload-part", how, word, **{**head, "X-Upload-Offset": SEG})
    check(f"分段中断（{how}）时不算数，日志说明原因", clean and len(w.UPLOAD["data"]) == SEG and (how != "stall" or refused(out, 408)), (out, crashes))
other = fresh()
check("一篇没传完时，另一篇要等", busy(part(other, A[:SEG], 0, n)))
_, COOKIE2 = (time.sleep(1.1), login()[1])
check("另一次登录接不上这份上传", COOKIE2 != COOKIE and restart(part(k, A[SEG:2 * SEG], SEG, n, Cookie=COOKIE2)) and busy(part(k, A[:SEG], 0, n, Cookie=COOKIE2)) and len(w.UPLOAD["data"]) == SEG)
check("重发时可以改段长，重叠部分核对后接上", part(k, A[SEG - 5000:SEG + 70000], SEG - 5000, n) == (200, {"next": SEG + 70000}))
at = SEG + 70000
check("中间段", part(k, A[at:at + SEG], at, n) == (200, {"next": at + SEG}))
at += SEG

w.BUSY.acquire()
check("别的操作没结束时，最后一段先等着", busy(part(k, A[at:], at, n)) and not adds)
w.BUSY.release()
gate.clear()
raw_post("/api/upload-part", A[at:], n - at, "close", **{**head, "X-Upload-Offset": at})  # 不等回应就断开
check("最后一段到齐就开始处理", until(lambda: adds))
check("还在处理时重发会说正在处理", busy(part(k, A[at:], at, n)) and busy(part(other, A[:SEG], 0, n)))
gate.set()
until(lambda: not w.UPLOAD)
code, r = part(k, A[at:], at, n)
P = r.get("folder")
check("最后一段的回应丢了，重发能拿到结果", code == 200 and list(r) == ["folder"] and P and len(adds) == 1 and not crashes, (code, r, adds, crashes))
check("拼好的文件和原文件一字不差", (w.ARTICLES / "upload" / str(P) / "source/page.html").read_bytes() == A)
check("完成后用别的长度重发也一样", part(k, A[-10:], n - 10, n) == (200, {"folder": P}) and len(adds) == 1)
check("完成后换了内容不会报成功", restart(part(k, b"y" * 10, n - 10, n)) and restart(part(k, A[:SEG], 0, n)) and restart(part(k, A[-10:], n - 10, n, Cookie=COOKIE2)))
check("旧接口传同一个文件打开同一篇", upload(A) == (200, {"folder": P}) and len(adds) == 1)

B, k = big("分段上传的第二篇"), fresh()
check("没有开头不能从中间接", restart(part(k, B[SEG:2 * SEG], SEG, n)) and not w.UPLOAD)
part(k, B[:SEG], 0, len(B))
check("跳过一段要从头来，已收的丢掉", restart(part(k, B[2 * SEG:], 2 * SEG, len(B))) and not w.UPLOAD)
part(k, B[:SEG], 0, len(B))
check("重发的内容不一样要从头来", restart(part(k, b"z" + B[1:SEG], 0, len(B))) and not w.UPLOAD)
part(k, B[:SEG], 0, len(B))
check("中途改了总大小要从头来", restart(part(k, B[SEG:2 * SEG], SEG, len(B) + 1)) and not w.UPLOAD)
part(k, B[:SEG], 0, len(B))
w.UPLOAD["seen"] -= w.TAKEOVER + 1
check("上一篇停住后，新的一篇可以开始，旧的不会混进来", part(fresh(), A[:SEG], 0, n) == (200, {"next": SEG}) and restart(part(k, B[SEG:2 * SEG], SEG, len(B))) and bytes(w.UPLOAD["data"]) == A[:SEG])
w.UPLOAD["seen"] -= w.KEEP + 1
for v in w.ENDED.values():
    v["seen"] -= w.KEEP + 1
w.expire()
check("过期后释放内存", not w.UPLOAD and not w.ENDED)

k, junk = fresh(), b"%PDF-1.7 junk"
first = part(k, junk, 0, len(junk))
count = len(adds)
check("不是网页时说明原因，重发也不会变成功", refused(first, 400) and part(k, junk, 0, len(junk)) == first and len(adds) == count and not w.UPLOAD, first)
w.webpage.add = lambda *a: 1 / 0
k = fresh()
first = part(k, B[:1000], 0, 1000)
check("程序出错时不报成功，也不会重做", refused(first, 500) and part(k, B[:1000], 0, 1000) == first and not w.BUSY.locked(), first)
w.webpage.add = real_add
k, at = fresh(), 0
while at < len(B):
    code, r = part(k, B[at:at + SEG], at, len(B))
    at = r.get("next", len(B))
check("出错之后还能正常上传", code == 200 and r.get("folder") not in (None, P), r)
C, D = webpage(text="一段就能传完的小网页"), webpage(text="旧接口上传的小网页")
with contextlib.redirect_stdout(io.StringIO()) as spoken:
    code, r = part(fresh(), C, 0, len(C))
    old = upload(D)
check("小文件一段传完", code == 200 and r.get("folder") and old[0] == 200, (r, old))
check("转换时的提示、正文和路径不写进服务输出", not spoken.getvalue(), spoken.getvalue())
for _ in range(6):
    part(fresh(), junk, 0, len(junk))
check("记住的结果有上限", len(w.ENDED) <= 4)
text = logged()
check("日志没有上传编号、文件名、登录信息和正文", not any(x in text for x in (*keys, "秘密文件名", urllib.parse.quote("秘密文件名"), COOKIE.partition("=")[2], "分段上传的", str(TMP))) and "Traceback" not in text)
check("上传测试全程没有程序报错", not crashes, crashes)

# 移出列表
def shown():
    data = json.loads(re.search(r'id="data">(.*?)</script>', ask("GET", "/", headers={"Cookie": COOKIE})[1], re.S)[1])["list"]
    return {x["folder"]: x["hidden"] for x in data}


files = lambda: {str(p): p.read_bytes() for p in (w.ARTICLES / "upload" / U).rglob("*") if p.is_file()}
kept = files()
code, r = api("/api/hide", {"folder": U, "hidden": True})
check("移出列表后不再显示，别的不受影响", code == 200 and shown()[U] is True and shown()[F] is False)
check("移出时文件一个不少，仍算已导入", files() == kept and info(U)["status"] == "done")
check("没登录不能移出", api("/api/hide", {"folder": F, "hidden": True}, Cookie="")[0] == 403 and shown()[F] is False)
check("移出不存在的文章会报错", api("/api/hide", {"folder": "../x", "hidden": True})[0] == 400)
check("可以放回", api("/api/hide", {"folder": U, "hidden": False})[0] == 200 and shown()[U] is False)
api("/api/hide", {"folder": U, "hidden": True})
api("/api/hide", {"folder": F, "hidden": True})
check("重新上传或贴链接会自动放回", upload(webpage())[1] == {"folder": U} and api("/api/fetch", {"link": link})[1] == {"folder": F} and not any(shown().values()), shown())

# 存草稿
good = lambda f=F, **k: {"folder": f, "print": info(f)["print"], "confirm": True, **k}
calls.clear()
check("没勾选确认不能存", api("/api/send", good(confirm=False))[0] == 400)
check("预览过期不能存", api("/api/send", good(print="0" * 64))[0] == 400)
check("以上都没有碰微信接口", not calls, calls)
fault["stable_token"] = {"errcode": 40164, "errmsg": "invalid ip 1.2.3.4"}
code, r = api("/api/send", good())
check("微信报错时显示原因，仍是未导入", not r["ok"] and "白名单" in r["message"] and r["article"]["status"] == "new", r)
fault.clear()
code, r = api("/api/send", good())
check("存进草稿箱", r["ok"] and r["article"]["status"] == "done" and len(drafts) == 1 and drafts["D1"]["title"] == info(F)["title"] and drafts["D1"]["content"].count("<img") == 1, r)
rec = (root / "导入记录.md").read_text("utf-8")
check("导入记录已更新", "从网页新建草稿" in rec and "授权：待填写" not in rec, rec)
check("不会重复存", api("/api/send", good())[0] == 400 and len(drafts) == 1)
check("换一版也提醒已存过", api("/api/send", good(F1))[0] == 400 and len(drafts) == 1)
check("另行确认后可再建一篇", api("/api/send", good(again=True))[1]["ok"] and len(drafts) == 2)
fault["draft/add"] = "drop"
code, r = api("/api/send", good(long["folder"]))
check("提交时断网记为结果不明", not r["ok"] and r["article"]["status"] == "unknown", r)
fault.clear()
check("结果不明时不能直接重试", api("/api/send", good(long["folder"]))[0] == 400 and len(drafts) == 2)
fault["draft/get"] = {"errcode": 45009, "errmsg": "x"}
code, r = api("/api/send", good(bare["folder"]))
check("建好但回读失败时说清楚", not r["ok"] and "草稿已建好" in r["message"] and r["article"]["status"] == "done", r)
fault.clear()
w.BUSY.acquire()
check("一次只处理一篇", api("/api/check", {})[0] == 409)
w.BUSY.release()
check("检查公众号连接", api("/api/check", {})[1]["ok"])

# 受邀用户：仅对本机的模拟站点和隔离目录操作，不输出任何账号凭据。
def page_data(cookie, path='/'):
    r, text = ask('GET', path, headers={'Cookie':cookie})
    return json.loads(re.search(r'id="data">(.*?)</script>', text, re.S)[1])


def manage(action, **kwargs):
    return api('/api/users', {'action':action, **kwargs})


def multiuser():
    pw1, pw2, fresh_pw = (secrets.token_urlsafe(24) for _ in range(3))
    admin_file = w.CONF / 'auth.json'
    owner_record = admin_file.read_bytes()
    check('原账号仍为唯一管理员', page_data(COOKIE)['me']['admin'] and manage('list') == (200, {'users':[]}))
    routes = set(w.API) | {'/api/upload','/api/upload-part','/api/users','/api/password'}
    check('接口都有明确的授权范围', routes == w.COMMON | w.ADMIN_ONLY | w.MEMBER_ONLY and not w.COMMON & (w.ADMIN_ONLY | w.MEMBER_ONLY))
    check('未登录和跨站不能操作用户', api('/api/users', {'action':'list'}, Cookie='')[0]==403 and api('/api/users', {'action':'list'}, **{'Sec-Fetch-Site':'cross-site'})[0]==403)
    check('保留管理员用户名，忽略大小写', manage('create', name='TESTER', password=pw1)[0]==400)
    check('不接受路径名或短密码', manage('create',name='../abc',password=pw1)[0]==400 and manage('create',name='editor',password='')[0]==400)
    code, a = manage('create',name='成员甲', password=pw1, admin=True, role='admin')
    uid = a['users'][0]['id']
    check('新建成员不返回密码和验证信息', code==200 and set(a['users'][0])=={'id','name','enabled'} and len(uid)==32)
    check('不允许成员重名', manage('create', name='成员甲',password=pw2)[0]==400)
    check('第二位成员可独立创建', manage('create',name='成员乙',password=pw2)[0]==200)
    store = w.CONF/'users.json'
    check('只保存成员密码哈希且本人可读', store.stat().st_mode & 0o777 == 0o600 and all(password not in store.read_text() for password in (pw1,pw2)))
    reloaded = w.Accounts(w.CONF, w.ARTICLES, web.accounts.admin)
    check('重载后成员身份不变、旧会话失效', reloaded.resolve(reloaded.login('成员甲', pw1, 10)).uid==uid and not reloaded.resolve(COOKIE.partition('=')[2]))
    broken = TMP/'bad-settings'
    broken.mkdir(mode=0o700)
    badfile = broken/'users.json'
    badfile.write_text('invalid')
    badfile.chmod(0o600)
    invalid = w.Accounts(broken,w.ARTICLES,web.accounts.admin)
    try:
        invalid.manage(admin, {'action':'create', 'name':'新成员', 'password':pw1})
        check('配置损坏时拒绝写入',False)
    except w.Invalid:
        check('配置损坏时不覆盖，原管理员仍可登录', badfile.read_text()=='invalid' and not invalid.login('成员甲',pw1,10) and invalid.login('tester',PASSWORD,10))
    check('成员接口不能停用或重置管理员', manage('disable',id='admin')[0]==400 and manage('reset',id='admin',password=pw1)[0]==400 and owner_record==admin_file.read_bytes())
    code, one = login(pw1, '成员甲')
    code2, two = login(pw2, '成员乙')
    check('两位成员可登录且没有管理员权限', code==code2==303 and not page_data(one)['me']['admin'] and not page_data(two)['me']['admin'])
    check('新用户看不到旧文章和后台进度', page_data(one)['list']==page_data(two)['list']==[] and 'folder' not in ask('GET','/api/job',headers={'Cookie':one})[1])
    check('拒绝篡改或旧格式的会话', api('/api/save',{}, Cookie=one+'x')[0]==403 and api('/api/save',{}, Cookie='w2w=invalid')[0]==403)
    check('切换账号后旧网页不能写入', api('/api/save', fields, Cookie=COOKIE, **{'X-Workspace':uid})[0]==403)
    check('成员无权调用公众号或用户管理', all(api(p,{'action':'create','folder':F,'confirm':True,'role':'admin'},Cookie=one)[0]==403 for p in ('/api/users','/api/send','/api/check','/api/other')))
    check('成员大文件不能绕过分段入口', raw_post('/api/upload', b'', SEG+1, 'half',Cookie=one)[0]==413)
    check('跨站修改密码被拦截',api('/api/password',{'old':pw1,'password':fresh_pw}, Cookie=one, **{'Sec-Fetch-Site':'cross-site'})[0]==403)
    check('禁用公开注册', ask('POST','/register',b'')[0].status != 200)
    for path in (f'/a/{U}', f'/view/{U}/', f'/view/{U}/img-1.jpg', f'/file/{U}/video-1.mp4'):
        check('成员不可读取管理员的文章、图片或视频', ask('GET', path,headers={'Cookie':one})[0].status==404)
    check('成员无法保存、预览或隐藏他人的文章', all(api(path,fields,Cookie=one)[0]==400 for path in ('/api/save','/api/verify-theme','/api/hide')))
    original = info(U)
    for member in (one,two):
        check('同一文件分别上传到自己的工作区', upload(webpage(),Cookie=member)==(200,{'folder':U}))
        data = page_data(member, '/a/'+U)['article']
        check('同名文章不暴露管理员导入状态', 'status' not in data and 'status' not in page_data(member)['list'][0] and data['mode']=='smart' and data['theme']=='hu')
    changed = {**mine, 'title':'只有甲能看到', 'mode':'template','theme':'tech','make_default':True}
    check('模板参数严格校验', api('/api/save',{**changed,'theme':'../../x'},Cookie=one)[0]==400 and api('/api/verify-theme',{**changed,'mode':'bad'},Cookie=one)[0]==400)
    for theme in ('hu','academic','minimal','essay','tech','warm'):
        code, result = api('/api/verify-theme',{**changed,'theme':theme},Cookie=one)
        check('换模板即时核对，不修改已保存正文：'+theme,code==200 and not result['check']['errors'] and page_data(one,'/a/'+U)['article']['theme']=='hu')
    code, result = api('/api/save',changed,Cookie=one)
    check('指定模板保存生效且可设为个人默认',code==200 and result['default_theme']=='tech' and result['article']['theme']=='tech' and not result['article']['check']['errors'])
    check('甲改标题和偏好不影响乙或管理员',page_data(two,'/a/'+U)['article']['title']!='只有甲能看到' and page_data(two)['default_theme']=='hu' and info(U)==original)
    check('成员的链接不允许破坏元数据分隔符',api('/api/save',{**changed,'source_url':'https://example.com/a---'},Cookie=one)[0]==400)
    check('成员不能用有效指纹调用微信', api('/api/send',{'folder':U,'print':result['article']['print'],'confirm':True,'again':True},Cookie=one)[0]==403)
    check('仅更改模板的临时预览不能改已保存结果', 'background:#fffaf3' in ask('GET',f'/view/{U}/?mode=template&theme=warm', headers={'Cookie':one})[1] and 'background:#fffaf3' not in ask('GET',f'/view/{U}/', headers={'Cookie':one})[1])
    check('移出互不影响',api('/api/hide',{'folder':U,'hidden':True},Cookie=one)[0]==200 and page_data(one)['list'][0]['hidden'] and not page_data(two)['list'][0]['hidden'] and not shown()[U])
    _, new = upload(webpage(text='甲的另一篇文章'),Cookie=one)
    check('新稿采用自己的默认模板，管理员不能读取',page_data(one,'/a/'+new['folder'])['article']['theme']=='tech' and ask('GET','/a/'+new['folder'],headers={'Cookie':COOKIE})[0].status==404)
    check('乙不可读取甲的文章',ask('GET','/a/'+new['folder'],headers={'Cookie':two})[0].status==404)
    hold.clear()
    resp, job_text = ask('POST','/api/fetch',json.dumps({'link':link5}),{'Cookie':one,'X-Requested-With':'web2wechat'})
    try:
        check('自己的任务有进度，他人看不到',resp.status==200 and page_data(one)['job']==json.loads(job_text)['job'] and not page_data(two)['job'] and 'folder' not in ask('GET','/api/job',headers={'Cookie':two})[1])
    finally:
        hold.set()
    check('后台抓取仍写入发起人的目录',until(lambda:not w.BUSY.locked()) and page_data(one,'/a/'+root5.name)['article']['theme']=='tech' and ask('GET','/a/'+root5.name,headers={'Cookie':two})[0].status==404)
    test_id = fresh()
    raw = webpage(text='成员上传断点')
    check('不同账号不能接续同一分段编号',part(test_id, raw[:32],0,len(raw),Cookie=one)[0]==200 and restart(part(test_id,raw[32:],32,len(raw),Cookie=two)))
    check('原账号仍能续传',part(test_id,raw[32:],32,len(raw),Cookie=one)[0]==200)
    check('退出使旧登录立即失效',ask('GET','/logout',headers={'Cookie':two})[0].status==303 and api('/api/save',mine,Cookie=two)[0]==403)
    check('停用后旧会话和新登录都被拒',manage('disable',id=uid)[0]==200 and api('/api/save',changed,Cookie=one)[0]==403 and login(pw1,'成员甲')[0]==401)
    check('重新启用不会复活旧会话',manage('enable',id=uid)[0]==200 and api('/api/save',changed,Cookie=one)[0]==403)
    _, renewed = login(pw1,'成员甲')
    check('启用后原工作区保留',page_data(renewed)['default_theme']=='tech')
    check('非本人不能凭用户名修改密码',api('/api/password',{'old':pw2,'password':fresh_pw,'id':uid},Cookie=COOKIE)[0]==403)
    check('重置密码后旧会话和旧密码都无效',manage('reset',id=uid,password=fresh_pw)[0]==200 and api('/api/save',changed,Cookie=renewed)[0]==403 and login(pw1,'成员甲')[0]==401)
    _, updated = login(fresh_pw,'成员甲')
    check('修改密码需要原密码',api('/api/password',{'old':pw1,'password':pw2},Cookie=updated)[0]==400)
    check('成员自己改密码后需要重新登录',api('/api/password',{'old':fresh_pw,'password':pw2},Cookie=updated)==(200,{'ok':True}) and api('/api/save',changed,Cookie=updated)[0]==403 and login(pw2,'成员甲')[0]==303)
    check('普通账号管理不触及真实账号或微信接口',not calls and admin_file.read_bytes()==owner_record)
    check('不记录用户、密码和登录态',all(x not in logged() for x in (pw1,pw2,fresh_pw,one,two,'成员甲','成员乙')))
    w.FAILS.clear()
    for _ in range(9):
        login(pw1)
    check('同一来源下成员登录成功不清零其他失败次数', login(pw2, '成员甲')[0]==303 and login(pw1)[0]==401 and login()[0]==429)
    w.FAILS.clear()


calls.clear()
multiuser()
for _ in range(10):
    login("wrong")
check("多次输错后暂停登录", login()[0] == 429)
w.FAILS.clear()
log.flush()
text = (TMP / "server.log").read_text("utf-8")
check("日志没有密钥和密码", not any(x in text for x in (SECRET, TOKEN, PASSWORD, "wx000")))

if len(sys.argv) == 4:
    link = essay(9, "浏览器里走一遍的文章", version2Date=None, html="<p>开头一段。</p>" + "<p>一段比较长的文字，用来看排版。</p>" * 12)
    hold.set()
    pic = TMP / "new.png"
    pic.write_bytes(picture("orange", "PNG", (3000, 2000)))
    before = len(drafts)
    html_file = TMP / "上传.html"
    html_file.write_bytes(with_cover("浏览器里上传的网页"))
    r = subprocess.run(["node", str(REPO / "tests/check_web.cjs"), *sys.argv[1:3], f"http://127.0.0.1:{PORT}", link, str(pic), sys.argv[3], str(html_file)], input=PASSWORD, text=True, capture_output=True)
    print(r.stdout + r.stderr)
    check("浏览器完整流程", r.returncode == 0 and len(drafts) == before + 1 and list(drafts.values())[-1]["digest"] == "在网页里改过的摘要")

print(f"{sum(results)}/{len(results)}")
raise SystemExit(0 if all(results) else 1)
