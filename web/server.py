#!/usr/bin/env python3
"""公众号导入网页：贴链接或上传网页文件 → 抓取排版 → 看预览 → 本人确认后存进草稿箱。

只监听本机，由 Cloudflare 隧道对外，登录后才能用。
  server.py          启动
  server.py init     首次生成登录账号，不在屏幕显示密码
  server.py passwd   修改用户名和密码

本程序不读公众号密钥，存草稿一律调用 scripts/push_draft.py。没有定时或自动导入。
"""
import base64
import contextlib
import datetime
import getpass
import hashlib
import hmac
import html
import http.server
import importlib.util
import io
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[1]
ARTICLES = REPO / "articles"
CONF = Path.home() / ".config/web2wechat"
STATE = Path.home() / ".config/hu-wechat-mp/state"  # push_draft.py 的导入记录
INFO = CONF / "登录信息.txt"  # 明文只在这里，供本人查看；服务只读 auth.json 里的哈希
PORT, DAYS = 4197, 7
SCRYPT = dict(n=2**14, r=8, p=1)
LIMITS = {"title": ("标题", 32), "author": ("作者", 16), "digest": ("摘要", 120)}
HEAVY = ["heavy-run", "--mem", "512M", "--disk", "256M", "--wait", "45", "--"]

_spec = importlib.util.spec_from_file_location("xiangenhu", REPO / "scripts/sources/xiangenhu.py")
source = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(source)
SITE = source.SITE
_spec = importlib.util.spec_from_file_location("webpage", REPO / "scripts/sources/webpage.py")
webpage = sys.modules["webpage"] = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(webpage)
webpage.print = lambda *a, **k: None  # 它会打印正文片段和路径，不写进服务日志

PAGE = (Path(__file__).with_name("page.html")).read_text("utf-8")
SCRIPT = "'sha256-%s'" % base64.b64encode(hashlib.sha256(PAGE.split("<script>")[1].split("</script>")[0].encode()).digest()).decode()
VIEW = """<!doctype html><html lang="zh-Hans"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>预览</title>
<style>body{margin:0 auto;max-width:677px;padding:24px 16px 48px;box-sizing:border-box;background:#fff;color:#20343b;font-family:-apple-system,"PingFang SC","Noto Sans CJK SC","Microsoft YaHei",sans-serif}
h1{margin:0 0 12px;font-size:22px;line-height:1.4}.by{margin:0 0 22px;font-size:15px;color:#7a878b}</style>
<h1>@@TITLE@@</h1><p class="by">@@AUTHOR@@</p>@@BODY@@</html>"""

BUSY = threading.Lock()  # 一次只处理一篇
JOB = {"id": 0, "state": "idle"}  # 正在进行或刚结束的抓取：大的 PDF 要下载几分钟，放在后台做


class Bad(Exception):
    """给使用者看的错误。"""


# ---------- 文章 ----------

def article(folder):
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", str(folder)):
        raise Bad("没有这篇文章")
    found = [p for p in ARTICLES.glob(f"*/{folder}") if (p / "article.md").is_file()]
    if len(found) != 1:
        raise Bad("没有这篇文章")
    return found[0]


def read_meta(root):
    _, front, body = (root / "article.md").read_text("utf-8").split("---\n", 2)
    return dict(l.split(": ", 1) for l in front.strip().split("\n")), body


def write_text(path, text):
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(text, "utf-8")
    os.replace(tmp, path)


def cover_on_top(meta, body):
    """正文开头是不是封面那张图。"""
    m = re.match(r"\s*!\[[^\]\n]*\]\((\S+?)(?: \"\d+\")?\)[ \t]*(?:\n|$)", body)
    return m if m and m[1] == meta["cover"] else None


def put_cover(root, meta, body, cover, on):
    """按 on 放上或去掉正文开头的封面图；换了封面时，开头这张也跟着换。"""
    if now := cover_on_top(meta, body):
        if on and cover == meta["cover"]:
            return body
        body = body[now.end():]
    if not on:
        return "\n" + body.lstrip("\n")
    alt = ""
    if cover == "./images/card.jpg" and (root / "source/meta.json").is_file():  # 网站配图带有说明
        alt = (json.loads((root / "source/meta.json").read_text("utf-8")).get("illustration") or {}).get("alt") or ""
    alt = re.sub(r"[\[\]()\n]", " ", alt).strip()
    return f"\n![{alt}]({cover})\n\n" + body.lstrip("\n")


def write_meta(root, top=None, **changes):
    meta, body = read_meta(root)
    on = bool(cover_on_top(meta, body)) if top is None else top
    body = put_cover(root, meta, body, changes.get("cover", meta["cover"]), on)
    front = "".join(f"{k}: {v}\n" for k, v in {**meta, **changes}.items())
    write_text(root / "article.md", f"---\n{front}---\n{body}")


def status(folder):
    """new 未导入，done 已导入，unknown 上次提交结果不明。文件名含 AppID，不外传。"""
    for p in STATE.glob("*.json"):
        if p.stem.partition("-")[2] == folder:
            draft = json.loads(p.read_text("utf-8")).get("draft")
            return "new" if not draft else "unknown" if draft == "unknown" else "done"
    return "new"


def siblings_of(short):
    return source.saved_versions(ARTICLES, short)


def siblings(root):
    return siblings_of(root.name.split("-")[0])


def fingerprint(root):
    """预览所见内容的指纹：存草稿时核对，避免存进去的不是看过的那一份。"""
    h = hashlib.sha256()
    for p in (root / "article.md", root / "draft.html", *sorted((root / "images").glob("*.jpg"))):
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


CHECKED = {}  # 指纹 -> 核对结果，内容没变就不重复算


def verify(root):
    """与 source/ 里的原文重新核对一遍。"""
    key = root.name, fingerprint(root)
    if key not in CHECKED:
        try:
            done, errors, warnings = (webpage if root.parent.name == "upload" else source).verify(root)
        except Exception as e:
            print("核对出错", type(e).__name__, flush=True)
            done, errors, warnings = "", ["核对程序出错，没有核对成功，请告诉维护人员"], []
        CHECKED.clear()
        CHECKED[key] = {"done": done, "errors": errors[:20], "warnings": warnings}
    return CHECKED[key]


def left_out(root):
    """抓取时没有放进正文的文字，相同的只列一次。"""
    p = root / "source/removed.json"
    seen = {}
    for item in json.loads(p.read_text("utf-8")) if p.is_file() else []:
        text = re.sub(r"\s+", " ", str(item[1]))
        seen.setdefault(re.sub(r"\d+", "#", text), []).append(text)
    return [v[0] + (f"（类似的共 {len(v)} 处）" if len(v) > 1 else "") for v in seen.values()]


def problem(root):
    if issue := unready(root):
        return issue
    meta, _ = read_meta(root)
    if empty := [label for k, (label, _) in LIMITS.items() if not meta[k].strip()]:
        return f"{'、'.join(empty)}还没有填，请填好后保存"
    return "；".join(f"{label}有 {len(meta[k])} 字，最多 {limit} 字，请改短后保存" for k, (label, limit) in LIMITS.items() if len(meta[k]) > limit)


def unready(root):
    """还不能预览的原因。"""
    meta, _ = read_meta(root)
    if not list((root / "source").glob(Path(meta["cover"]).stem + ".*")) and not (root / meta["cover"]).is_file():
        return "这篇没有配图，请先选一张封面"
    draft = root / "draft.html"
    if not (root / meta["cover"]).is_file() or not draft.is_file() or draft.stat().st_mtime < (root / "article.md").stat().st_mtime:
        return "还没有排好版，请点“保存并重新排版”"
    return ""


def describe(root):
    meta, body = read_meta(root)
    issue = problem(root)
    saved = siblings(root)
    entry = json.loads((root / "source/meta.json").read_text("utf-8")) if (root / "source/meta.json").is_file() else {}
    latest = max([1] + [int(m[1]) for k, v in entry.items() if v and (m := re.fullmatch(r"version(\d+)Date", k))])
    rec = (root / "导入记录.md").read_text("utf-8") if (root / "导入记录.md").is_file() else ""
    return {
        "check": None if unready(root) else verify(root), "left": left_out(root),
        "notes": re.findall(r"^- 排版取舍：(.+)$", rec, re.M),
        "upload": root.parent.name == "upload", "videos": sorted(p.name for p in (root / "source").glob("video-*")),
        "folder": root.name, **{k: meta[k] for k in (*LIMITS, "source_url")}, "problem": issue,
        "print": "" if issue else fingerprint(root), "cover": Path(meta["cover"]).name if (root / meta["cover"]).is_file() else "",
        "status": status(root.name), "version": next((v for p, v in saved if p == root), 1), "latest": latest,
        "others": [{"folder": p.name, "version": v, "status": status(p.name)} for p, v in saved if p != root],
        "top": bool(cover_on_top(meta, body)), "links": body.partition("\n[^")[0].count("](http"), "ai": "Agent" in entry.get("author", ""),
    }


def hidden():
    """移出列表的文章。只是不显示，文件和导入记录都保留。"""
    p = ARTICLES / "hidden.json"
    return json.loads(p.read_text("utf-8")) if p.is_file() else []


def set_hidden(folder, on):
    now = hidden()
    if (folder in now) != on:
        write_text(ARTICLES / "hidden.json", json.dumps([f for f in now if f != folder] + [folder] * on, ensure_ascii=False))


def listing():
    away = hidden()
    roots = sorted((p.parent for p in ARTICLES.glob("*/*/article.md")), key=lambda r: (r / "article.md").stat().st_mtime, reverse=True)
    many = [r.name.split("-")[0] for r in roots]
    out = []
    for r in roots:
        version = next((v for p, v in siblings(r) if p == r), 1)
        out.append({"folder": r.name, "title": read_meta(r)[0]["title"], "status": status(r.name), "version": version if many.count(r.name.split("-")[0]) > 1 else 0, "hidden": r.name in away})
    return out


def run(args):
    r = subprocess.run(args, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout, r.stderr.strip()


def layout(root):
    rc, _, err = run([*HEAVY, sys.executable, "-I", str(REPO / "scripts/build.py"), str(root)])
    if rc == 75:
        raise Bad("服务器正忙，排版没有完成，请过几分钟点“保存并重新排版”")
    if rc:
        last = err.splitlines()[-1] if err else ""
        print("排版失败", rc, flush=True)
        raise Bad("排版没有完成：" + (last if last and "Error" not in last else "程序出错，请告诉维护人员"))


def note(root, **lines):
    """更新导入记录里的对应行。"""
    p = root / "导入记录.md"
    if not p.is_file():
        return
    text = p.read_text("utf-8")
    for k, v in lines.items():
        text = re.sub(rf"^- {k}：.*$", lambda _: f"- {k}：{v}", text, count=1, flags=re.M)
    write_text(p, text)


# ---------- 页面上的操作 ----------

def do_fetch(q):
    link, version = str(q.get("link", "")).strip(), q.get("version")
    if version is not None and (type(version) is not int or not 1 <= version <= 9):
        raise Bad("版本号不对")
    try:
        _, short, in_link = source.parse_link(link)
        version = version or in_link
        saved = source.saved_versions(ARTICLES, short)
        if hit := [(v, p.name) for p, v in saved if version in (None, v)]:
            folder = max(hit)[1]  # 没指定版本时打开最新一版
            set_hidden(folder, False)
            return {"folder": folder}
    except source.Stop as e:
        raise Bad(str(e)) from None
    JOB.update(id=JOB["id"] + 1, state="run", text="正在读取文章信息…", folder="", error="")
    threading.Thread(target=fetch_job, args=(link, version, f"v{version}" if saved else None), daemon=True).start()
    return {"job": JOB["id"]}


def do_upload(raw, name):
    """上传单独的网页文件。只解析，不运行里面的脚本。"""
    short = hashlib.sha256(raw).hexdigest()[:8]
    if saved := siblings_of(short):
        set_hidden(saved[0][0].name, False)
        return {"folder": saved[0][0].name}
    try:
        root = webpage.add(raw, name, ARTICLES)
    except webpage.Stop as e:
        raise Bad(str(e)) from None
    try:
        layout(root)
    except Bad:  # 没有封面等，到文章页里处理
        print("上传后排版没有完成", flush=True)
    return {"folder": root.name}


# ---------- 分段上传 ----------
# 整份上传在不稳的网络上容易断，断了要全部重来，所以网页改为一段一段传。分段只放在内存里，同时只收一篇。

SEGMENT = 512 * 1024
TAKEOVER = 20  # 秒。一篇停了这么久，就可以让位给新的一篇
KEEP = 300  # 秒。没有动静就释放
UPLOAD = {}  # 正在收的一篇
ENDED = {}  # (登录, 编号) -> 处理结果和文件末尾一段：最后的回应丢了，重发时照样回答，不重做
PARTS = threading.Lock()  # 保护上面两项


def expire():
    now = time.monotonic()
    with PARTS:
        if UPLOAD and not UPLOAD["work"] and now - UPLOAD["seen"] > KEEP:
            print("分段上传过期，已释放", f"{len(UPLOAD['data'])}/{UPLOAD['size']}", flush=True)
            UPLOAD.clear()
        for k in [k for k, v in ENDED.items() if now - v["seen"] > KEEP]:
            del ENDED[k]


def expire_forever():
    while True:
        time.sleep(30)
        expire()


def touch(who):
    """这一段正在传，不算停住。"""
    with PARTS:
        if UPLOAD.get("who") == who:
            UPLOAD["seen"] = time.monotonic()


def add_part(who, size, offset, data, name):
    """收下一段，返回要回答的内容；全部收齐、该处理了就返回 None。重叠的部分必须和已收的一样。"""
    def restart(why):
        print("分段上传要从头来", why, flush=True)
        return 409, {"error": "上传接不上了，请从头再传一次", "restart": True}

    expire()
    now, end = time.monotonic(), offset + len(data)
    with PARTS:
        if old := ENDED.get(who):
            if (size, end) != (old["size"], size) or not old["tail"].endswith(data):
                return restart("和已完成的不一样")
            old["seen"] = now
            return old["answer"]
        mine = UPLOAD.get("who") == who
        if not mine and offset:
            return restart("没有前面的部分")
        if UPLOAD and (UPLOAD["work"] or not mine and now - UPLOAD["seen"] < TAKEOVER):
            return 409, {"error": "正在排版，请稍等" if mine else "上一个文件还没有传完，请稍等再试", "busy": True}
        if not mine:
            UPLOAD.clear()
            UPLOAD.update(who=who, size=size, name=name, data=bytearray(), work=False)
        got = len(UPLOAD["data"])
        why = "总大小变了" if size != UPLOAD["size"] else "中间缺了一段" if offset > got else "重发的内容不一样" if UPLOAD["data"][offset:end] != data[:got - offset] else ""
        if why:
            UPLOAD.clear()
            return restart(why)
        UPLOAD["data"] += data[got - offset:]
        UPLOAD["seen"] = now
        if len(UPLOAD["data"]) < size:
            return 200, {"next": len(UPLOAD["data"])}
        UPLOAD["work"] = True


def finish_parts(perform):
    """处理收齐的一篇，记住结果。别的操作占用时保留内容，等重发最后一段。"""
    def act():
        raw = bytes(UPLOAD["data"])
        UPLOAD["data"] = bytearray()
        return do_upload(raw, UPLOAD["name"])

    tail, start = bytes(UPLOAD["data"][-SEGMENT:]), time.monotonic()
    code, out = perform(act)
    with PARTS:
        if out.get("busy"):
            UPLOAD.update(work=False, seen=time.monotonic())
        else:
            ENDED[UPLOAD["who"]] = {"size": UPLOAD["size"], "tail": tail, "answer": (code, out), "seen": time.monotonic()}
            UPLOAD.clear()
            while len(ENDED) > 4:
                del ENDED[next(iter(ENDED))]
    print("分段上传收齐，处理结果", code, f"{time.monotonic() - start:.1f} 秒", flush=True)
    return code, out


def fetch_job(link, version, name):
    """在后台抓取和排版。BUSY 由发起的请求占用，这里负责释放。"""
    def progress(done, total):
        JOB["text"] = f"正在下载 PDF：{done / 1e6:.1f} / {total / 1e6:.1f} MB" if total else f"正在下载 PDF：{done / 1e6:.1f} MB"
        if total and done >= total:
            JOB["text"] = "下载完成，正在识别和排版…"

    try:
        root = source.fetch(link, version, name, ARTICLES, SITE, other_versions=True, progress=progress)
        with contextlib.suppress(Bad):  # 标题过长、没有配图等，到文章页里处理
            layout(root)
        JOB.update(state="done", folder=root.name)
    except source.Stop as e:
        JOB.update(state="fail", error=str(e))
    except Exception as e:
        print("抓取出错", type(e).__name__, flush=True)
        JOB.update(state="fail", error="程序出错，这篇没有抓取成功，请告诉维护人员")
    finally:
        BUSY.release()


def do_save(q):
    root = article(q.get("folder"))
    changes = {}
    for k, (label, limit) in LIMITS.items():
        v = re.sub(r"\s+", " ", str(q.get(k, ""))).strip()
        if not v or len(v) > limit or v.endswith("---"):
            raise Bad(f"{label}要填 1 到 {limit} 字，现在是 {len(v)} 字")
        changes[k] = v
    if root.parent.name == "upload":
        url = str(q.get("source_url", "")).strip()
        if url and not re.fullmatch(r"https?://[^\s<>\"]{3,500}", url):
            raise Bad("原文链接要以 http:// 或 https:// 开头，也可以不填")
        changes["source_url"] = url
    if q.get("cover"):
        try:
            data = base64.b64decode(str(q["cover"]), validate=True)
            img = Image.open(io.BytesIO(data))
            ok = img.format == "JPEG" and max(img.size) <= 2000
            img.verify()
        except Exception:
            ok = False
        if not ok or len(data) >= 1_000_000:
            raise Bad("这张封面图用不了，请换一张")
        n = 1
        while list((root / "source").glob(f"cover-{n}.*")):
            n += 1
        (root / "source" / f"cover-{n}.jpg").write_bytes(data)  # 原来的图保留
        changes["cover"] = f"./images/cover-{n}.jpg"
    write_meta(root, top=q["top"] if type(q.get("top")) is bool else None, **changes)
    note(root, 标题=changes["title"])
    if root.parent.name == "upload":
        note(root, 作者=changes["author"])
    layout(root)
    return {"article": describe(root)}


def do_send(q):
    root = article(q.get("folder"))
    again = q.get("again") is True
    if q.get("confirm") is not True:
        raise Bad("请先勾选确认")
    if issue := problem(root):
        raise Bad(issue)
    if q.get("print") != fingerprint(root):
        raise Bad("内容和你看到的预览不一样了，请刷新页面再看一遍")
    if verify(root)["errors"]:
        raise Bad("正文和原文对不上，没有存进草稿箱。请刷新页面查看核对结果")
    now, others = status(root.name), [v for p, v in siblings(root) if p != root and status(p.name) != "new"]
    if not again and (now != "new" or others):
        raise Bad("这篇已经导入过或上次结果不明，需要另外确认才能再建一篇")
    today = datetime.date.today().isoformat()
    if "- 授权：待填写" in ((root / "导入记录.md").read_text("utf-8") if (root / "导入记录.md").is_file() else ""):
        note(root, 授权=f"运营人员在网页上确认已获作者授权，发布在作者本人的公众号（{today}）")
    rc, out, err = run([sys.executable, "-I", str(REPO / "scripts/push_draft.py"), "send", str(root), *(["--again"] if now != "new" else [])])
    after = status(root.name)
    stage = (re.findall(r"\[(.*?)\]", err) or ["完成"])[0]
    print("存草稿", rc, stage, after, flush=True)
    if after == "done" and (rc == 0 or "草稿已建好" in err):
        note(root, 导入=f"{today} 从网页新建草稿，" + ("标题、作者、正文文字、配图和表格回读一致" if rc == 0 else "回读有问题，须到后台核对"))
    return {"ok": rc == 0, "message": (out.strip().splitlines() or [""])[-1] if rc == 0 else err or "程序出错，请刷新页面查看状态", "article": describe(root)}


def do_hide(q):
    if type(q.get("hidden")) is not bool:
        raise Bad("请求内容不完整，请重试")
    set_hidden(article(q.get("folder")).name, q["hidden"])
    return {"list": listing()}


def do_check(q):
    rc, out, err = run([sys.executable, "-I", str(REPO / "scripts/push_draft.py"), "check"])
    return {"ok": rc == 0, "message": (out.strip().splitlines() or [""])[-1] if rc == 0 else err}


API = {"/api/fetch": do_fetch, "/api/save": do_save, "/api/send": do_send, "/api/hide": do_hide, "/api/check": do_check}


# ---------- 登录 ----------

LOGIN = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>公众号导入</title>
<style>body{font:16px/1.7 system-ui,sans-serif;max-width:320px;margin:12vh auto;padding:0 18px;color:#20343b;background:#fff}h1{font-size:22px}label{display:block;margin:14px 0}input{font:inherit;width:100%%;box-sizing:border-box;padding:9px 10px;border:1px solid #7a8d91;border-radius:4px}button{font:inherit;width:100%%;min-height:44px;background:#00695c;color:#fff;border:0;border-radius:4px}p{color:#a63d22}</style>
<h1>公众号导入</h1>%s<form method="post" action="/login"><label>用户名<input name="user" autocomplete="username" autocapitalize="none" required></label><label>密码<input name="password" type="password" autocomplete="current-password" required></label><button>登录</button></form></html>"""
KEY = secrets.token_bytes(32)  # 重启后需要重新登录
AUTH, FAILS, LOCK, HASHING = {}, {}, threading.Lock(), threading.Semaphore(2)


def save_login(user, pw):
    CONF.mkdir(mode=0o700, parents=True, exist_ok=True)
    salt = secrets.token_bytes(16)
    auth = {"user": user, "salt": salt.hex(), "hash": hashlib.scrypt(pw.encode(), salt=salt, **SCRYPT).hex()}
    for path, text in ((INFO, f"用户名：{user}\n密码：{pw}\n"), (CONF / "auth.json", json.dumps(auth))):
        tmp = path.with_name(path.name + ".new")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)


def random_password():
    return "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(16))


def change_login():
    old = json.loads((CONF / "auth.json").read_text())["user"]
    user = input(f"新用户名（直接回车保留 {old}）：").strip() or old
    pw = getpass.getpass("新密码（至少 10 位，输入时不显示；直接回车则随机生成）：").strip()
    if pw and (len(pw) < 10 or getpass.getpass("再输一次：").strip() != pw):
        sys.exit("密码太短或两次不一样，没有修改。")
    save_login(user, pw or random_password())
    if subprocess.run(["systemctl", "--user", "restart", "web2wechat"]).returncode:
        sys.exit("已保存，但服务没有重启成功，新密码还没生效。")
    print(f"已修改并生效，需要重新登录。查看：cat {INFO}")


def sign(exp):
    return hmac.new(KEY, str(exp).encode(), "sha256").hexdigest()


class Handler(http.server.BaseHTTPRequestHandler):
    timeout, server_version, sys_version = 20, "x", ""

    def send(self, code, body=b"", kind="text/html; charset=utf-8", extra=(), csp=None):
        body = body.encode() if isinstance(body, str) else body
        csp = csp or f"default-src 'none'; script-src {SCRIPT}; style-src 'unsafe-inline'; img-src 'self' blob:; connect-src 'self'; frame-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "private, no-store"), ("X-Robots-Tag", "noindex, nofollow"),
                     ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "same-origin"), ("Content-Security-Policy", csp), *extra):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def text(self, code, s):
        self.send(code, s, "text/plain; charset=utf-8")

    def json(self, code, data):
        self.send(code, json.dumps(data, ensure_ascii=False), "application/json; charset=utf-8")

    def login(self, code, msg=""):
        self.send(code, LOGIN % (msg and f'<p role="alert">{msg}</p>'))

    def allowed(self):
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            exp, _, mac = v.partition(".")
            if k == "w2w" and exp.isascii() and exp.isdigit() and len(exp) < 12 and int(exp) > time.time():
                return exp if hmac.compare_digest(mac.encode(), sign(int(exp)).encode()) else False
        return False

    def page(self, data):
        self.send(200, PAGE.replace("{{DATA}}", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")))

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/robots.txt":
            return self.text(200, "User-agent: *\nDisallow: /\n")
        if path == "/favicon.ico":
            return self.send(204)
        if not self.allowed():
            return self.login(401 if path.startswith("/view/") else 200)
        try:
            if path == "/":
                return self.page({"list": listing(), "job": JOB["id"] if JOB["state"] == "run" else 0})
            if path == "/api/job":
                return self.json(200, JOB)
            if path == "/logout":
                return self.send(303, extra=[("Location", "/"), ("Set-Cookie", "w2w=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")])
            if m := re.fullmatch(r"/a/([a-z0-9-]+)", path):
                return self.page({"article": describe(article(m[1]))})
            if m := re.fullmatch(r"/file/([a-z0-9-]+)/(video-\d+\.(?:mp4|webm|mov))", path):
                video = article(m[1]) / "source" / m[2]
                if not video.is_file():
                    return self.text(404, "没有这个视频")
                return self.send(200, video.read_bytes(), "application/octet-stream", [("Content-Disposition", f'attachment; filename="{m[2]}"')])
            if m := re.fullmatch(r"/view/([a-z0-9-]+)/([\w-]+\.jpg)?", path):
                root = article(m[1])
                if m[2]:
                    img = root / "images" / m[2]
                    return self.send(200, img.read_bytes(), "image/jpeg") if img.is_file() else self.text(404, "没有这张图")
                if issue := unready(root):
                    return self.text(200, issue)
                meta, _ = read_meta(root)
                body = VIEW.replace("@@TITLE@@", html.escape(meta["title"])).replace("@@AUTHOR@@", html.escape(meta["author"])).replace("@@BODY@@", (root / "draft.html").read_text("utf-8"))
                return self.send(200, body, csp="default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; frame-ancestors 'self'; base-uri 'none'")
        except Bad as e:
            return self.text(404, str(e))
        self.text(404, "没有这个页面")

    do_HEAD = do_GET

    def answer(self, code, data):
        try:
            self.json(code, data)
        except ConnectionError:  # 对方已关闭页面，或隧道断开
            print("回应没有送到", code, flush=True)

    def receive(self, size, tick=lambda: None):
        """读请求内容。没读全时记下原因和字节数，返回 None。"""
        data, start, why = bytearray(), time.monotonic(), "对方提前结束"
        try:
            while len(data) < size and (piece := self.rfile.read1(min(size - len(data), 65536))):
                data += piece
                tick()
        except TimeoutError:
            why = "等待超时"
        except ConnectionError:
            why = "连接被重置"
        if len(data) == size:
            return bytes(data)
        print("接收中断", why, f"{len(data)}/{size}", f"{time.monotonic() - start:.1f} 秒", flush=True)

    def discard(self, size, budget=5):
        """拒绝前边读边丢，不留在内存里；不读就关，连接会被重置，网页收不到原因。最多用 budget 秒。"""
        end = time.monotonic() + budget
        with contextlib.suppress(TimeoutError, ConnectionError):
            while size > 0 and (left := end - time.monotonic()) > 0:
                self.connection.settimeout(min(left, 2))
                piece = self.rfile.read1(min(size, 8192))
                if not piece:
                    break
                size -= len(piece)
        self.connection.settimeout(self.timeout)

    def perform(self, act):
        """占住 BUSY 执行一个操作，返回状态码和回答。"""
        if not BUSY.acquire(blocking=False):
            return 409, {"error": "正在处理上一个操作，请稍等再试", "busy": True}
        out = {}
        try:
            code, out = 200, act()
        except Bad as e:
            code, out = 400, {"error": str(e)}
        except Exception as e:
            print("出错", self.path, type(e).__name__, flush=True)
            code, out = 500, {"error": "程序出错，请刷新页面查看状态，不要直接重试"}
        finally:
            if "job" not in out:  # 后台任务结束时自己释放
                BUSY.release()
        return code, out

    def api(self, size):
        size = int(size) if re.fullmatch("[0-9]{1,9}", size) else -1
        part, upload = self.path == "/api/upload-part", self.path == "/api/upload"
        owner, refuse = self.allowed(), None
        if not owner:
            refuse = "登录已失效，请刷新页面重新登录"
        elif self.headers.get("X-Requested-With") != "web2wechat" or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            refuse = "请求来源不对"
        if refuse:
            if part and 0 < size <= SEGMENT:
                self.discard(size)
            return self.answer(403, {"error": refuse})
        if part:
            return self.part(owner, size)
        if not 0 <= size <= (webpage.LIMIT if upload else 2_000_000):
            return self.answer(413, {"error": f"文件太大，最多 {webpage.LIMIT // 1_000_000}MB" if upload else "内容太大，没有处理"})
        q = self.receive(size)
        try:
            if q is None:
                raise ValueError
            if not upload:
                q = json.loads(q)
                if not isinstance(q, dict):
                    raise ValueError
        except ValueError:
            return self.answer(400, {"error": "没有传完整，请重试"})
        self.answer(*self.perform(lambda: do_upload(q, self.file_name()) if upload else API[self.path](q)))

    def file_name(self):
        return urllib.parse.unquote(self.headers.get("X-File-Name", ""))

    def part(self, owner, length):
        """收一段。X-Upload-Id 只用来认出是哪一次上传，不是凭据，也不写进日志。"""
        if length > SEGMENT:
            return self.answer(413, {"error": "这一段太大，没有接收"})
        key, *numbers = (self.headers.get(f"X-Upload-{k}", "") for k in ("Id", "Size", "Offset"))
        who = owner, key
        data = self.receive(length, lambda: touch(who)) if length > 0 else b""
        if data is None:
            return self.answer(408, {"error": "这一段没有传完整，请重试", "retry": True})
        if not data or not re.fullmatch("[0-9a-f]{32}", key) or not all(re.fullmatch("[0-9]{1,12}", n) for n in numbers):
            return self.answer(400, {"error": "上传请求不对，请刷新页面再试"})
        total, offset = map(int, numbers)
        if total > webpage.LIMIT:
            return self.answer(413, {"error": f"文件太大，最多 {webpage.LIMIT // 1_000_000}MB"})
        if offset + length > total:
            return self.answer(400, {"error": "上传请求不对，请刷新页面再试"})
        self.answer(*(add_part(who, total, offset, data, self.file_name()) or finish_parts(self.perform)))

    def do_POST(self):
        size = self.headers.get("Content-Length", "")
        self.close_connection = True
        if self.path in API or self.path in ("/api/upload", "/api/upload-part"):
            return self.api(size)
        if self.path != "/login" or not size.isdigit() or int(size) > 2000:
            return self.text(400, "请求不对")
        form = urllib.parse.parse_qs(self.rfile.read(int(size)).decode("utf-8", "replace"))
        user, pw = (form.get(k, [""])[0].strip() for k in ("user", "password"))
        ip, now = self.headers.get("CF-Connecting-IP", "local"), time.time()
        with LOCK:  # 10 分钟内同一来源错 10 次、全站错 200 次就暂停；先记一次，成功再撤销
            for k in [k for k, v in FAILS.items() if v[-1] < now - 600]:
                del FAILS[k]
            mine = [t for t in FAILS.get(ip, []) if t > now - 600]
            blocked = len(mine) >= 10 or sum(map(len, FAILS.values())) >= 200
            if not blocked:
                FAILS[ip] = mine + [now]
        if blocked:
            return self.login(429, "试错次数太多，请 10 分钟后再试。")
        with HASHING:
            digest = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(AUTH["salt"]), **SCRYPT).hex()
        if not (hmac.compare_digest(digest, AUTH["hash"]) & hmac.compare_digest(user.encode(), AUTH["user"].encode())):
            return self.login(401, "用户名或密码不对。")
        with LOCK:
            FAILS.pop(ip, None)
        exp = int(now) + DAYS * 86400
        self.send(303, extra=[("Location", "/"), ("Set-Cookie", f"w2w={exp}.{sign(exp)}; Path=/; Max-Age={DAYS * 86400}; HttpOnly; Secure; SameSite=Lax")])

    def log_message(self, fmt, *args):
        print(fmt % args, flush=True)


def serve(port=PORT):
    AUTH.update(json.loads((CONF / "auth.json").read_text()))
    threading.Thread(target=expire_forever, daemon=True).start()
    return http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    if sys.argv[1:] == ["init"]:
        if (CONF / "auth.json").exists():
            sys.exit("已有登录信息，没有改动。")
        save_login("yunying", random_password())
        print(f"已生成。查看：cat {INFO}")
    elif sys.argv[1:] == ["passwd"]:
        change_login()
    elif sys.argv[1:]:
        sys.exit(__doc__)
    else:
        serve().serve_forever()
