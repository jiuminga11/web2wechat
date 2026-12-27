"""把一篇排好版的文章存进公众号草稿箱。只新建草稿，不发表、不修改、不删除。

  python3 -I push_draft.py setup              在你自己的终端里录入 AppID / AppSecret
  python3 -I push_draft.py check              只读：验证密钥、IP 白名单和草稿权限
  python3 -I push_draft.py send <文章目录>     上传图片并新建一篇草稿，然后回读核对
      --again   已导入过或上次结果不明时，仍要再新建一篇

输出只含阶段名、错误码和处理建议，不打印密钥、token 或接口原文。
"""
import getpass
import hashlib
import html
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I 不会自动加入脚本目录
from draft_fields import LIMITS, too_long

CONF = Path.home() / ".config/hu-wechat-mp"
CRED = CONF / "credentials.json"
OFFICIAL = "https://api.weixin.qq.com"
ADVICE = {
    40164: "这台机器的出口 IP 不在白名单，请在开发者平台添加",
    40013: "AppID 不正确",
    40125: "AppSecret 不正确或已被重置",
    40001: "AppSecret 或 access_token 无效",
    40243: "AppSecret 已被冻结，需在开发者平台解冻",
    48001: "这个账号没有该接口的权限",
    45009: "今天的接口调用次数已用完",
    45002: "正文超过长度限制，这篇改用预览页复制粘贴",
    45003: "标题超过长度限制",
    45004: "摘要超过长度限制",
    45110: "微信判定作者名过长，请缩短署名后再试（最多约 8 个汉字）",
    40007: "封面素材无效",
    50007: "账号已被冻结",
}


IMG = r'<img src="([\w-]+\.jpg)"'


class Stop(Exception):
    pass


def api_base():
    base = os.environ.get("WECHAT_API_BASE_FOR_TEST")
    if not base:
        return OFFICIAL
    if urllib.parse.urlsplit(base).hostname != "127.0.0.1":
        raise Stop("[配置] 测试地址只允许 127.0.0.1")
    return base


def call(stage, path, query=None, data=None, headers=None):
    url = api_base() + path + ("?" + urllib.parse.urlencode(query) if query else "")
    if isinstance(data, dict):
        data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise Stop(f"[{stage}] 失败：HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise Stop(f"[{stage}] 失败：网络错误 {type(e).__name__}") from None
    except ValueError:
        raise Stop(f"[{stage}] 失败：返回内容不是 JSON") from None
    code = body.get("errcode", 0)
    if code:
        extra = ""
        if code == 40164 and (ip := re.search(r"invalid ip ([0-9a-fA-F.:]+)", body.get("errmsg", ""))):
            extra = f"（微信看到的 IP：{ip[1]}）"
        raise Stop(f"[{stage}] 失败：错误码 {code}，{ADVICE.get(code, '请查微信错误码文档')}{extra}")
    return body


def need(stage, body, key):
    if not body.get(key):
        raise Stop(f"[{stage}] 失败：返回里缺少 {key}")
    return body[key]


def credentials():
    if not CRED.exists():
        raise Stop("[密钥] 还没有录入，请先在自己的终端运行 setup")
    if stat.S_IMODE(CRED.stat().st_mode) & 0o077:
        raise Stop("[密钥] 文件权限过宽，请执行 chmod 600 后重试")
    c = json.loads(CRED.read_text("utf-8"))
    return c["appid"], c["secret"]


def token():
    appid, secret = credentials()
    body = call("获取凭证", "/cgi-bin/stable_token", data={"grant_type": "client_credential", "appid": appid, "secret": secret})
    print("[获取凭证] 通过")
    return appid, need("获取凭证", body, "access_token")


def setup():
    if CRED.exists():
        raise Stop(f"[密钥] {CRED} 已存在，为避免覆盖没有改动；如需更换请自行处理该文件")
    if not sys.stdin.isatty():
        raise Stop("[密钥] 请在你自己的终端里运行")
    appid = input("AppID: ").strip()
    secret = getpass.getpass("AppSecret（输入时不显示）: ").strip()
    if not re.fullmatch(r"wx[0-9a-f]{16}", appid) or not re.fullmatch(r"[0-9a-f]{32}", secret):
        raise Stop("[密钥] 格式不对，未保存，请检查是否复制完整")
    CONF.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(CRED, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"appid": appid, "secret": secret}, f)
    print("已保存，仅当前用户可读")


def check():
    _, tok = token()
    body = call("草稿权限", "/cgi-bin/draft/count", {"access_token": tok})
    print(f"[草稿权限] 通过，草稿箱现有 {body.get('total_count', '未知')} 篇")


def upload(stage, path, query, name, blob):
    b = uuid.uuid4().hex
    head = f'--{b}\r\nContent-Disposition: form-data; name="media"; filename="{name}"\r\nContent-Type: image/jpeg\r\n\r\n'
    data = head.encode() + blob + f"\r\n--{b}--\r\n".encode()
    return call(stage, path, query, data, {"Content-Type": f"multipart/form-data; boundary={b}"})


def plain(s):
    return re.sub(r"[\s\u200b\ufeff]", "", html.unescape(re.sub(r"<[^>]+>", "", s)))


def read_jpg(path):
    if not path.is_file():
        raise Stop(f"[本地检查] 找不到图片 {path.name}，请先运行 build.py")
    blob = path.read_bytes()
    if len(blob) >= 1_000_000 or not blob.startswith(b"\xff\xd8"):
        raise Stop(f"[本地检查] 图片必须是小于 1MB 的 JPG：{path.name}")
    return blob


def between_images(s):
    """按图片切开的各段文字，用来核对每张图是否还在原位。"""
    return [plain(x) for x in re.split(r"<img[^>]*>", s)]


def fractions(s):
    """分数靠样式排成上下两行，样式丢了 80/500 会变成 80500，所以要核对。"""
    return len(re.findall(r"display:\s*inline-block;\s*vertical-align:\s*middle", s))


def load_article(root):
    _, front, _ = (root / "article.md").read_text("utf-8").split("---\n", 2)
    meta = dict(l.split(": ", 1) for l in front.strip().split("\n"))
    for key, (label, _) in LIMITS.items():
        if not meta.get(key, "").strip():
            raise Stop(f"[本地检查] {label}不能为空")
        if issue := too_long(key, meta[key]):
            raise Stop(f"[本地检查] {issue}")
    draft = root / "draft.html"
    if not draft.exists() or draft.stat().st_mtime < (root / "article.md").stat().st_mtime:
        raise Stop("[本地检查] draft.html 缺失或比 article.md 旧，请先运行 build.py")
    content = draft.read_text("utf-8")
    names = re.findall(IMG, content)
    if len(names) != content.count("<img"):
        raise Stop("[本地检查] 正文里有无法识别的图片，只支持 images/ 里的 JPG")
    images = {n: read_jpg(root / "images" / n) for n in names}
    cover = read_jpg(root / meta["cover"])
    if len(content.encode()) >= 1_000_000:
        raise Stop("[本地检查] 正文超过 1MB")
    note = "，超过 2 万，微信可能拒收" if len(content) >= 20000 else ""
    print(f"[本地检查] 通过：文字 {len(plain(content))}，含排版代码 {len(content)}，正文图片 {len(names)} 张{note}")
    return meta, content, images, cover


def send(root, again):
    meta, content, images, cover = load_article(root)
    appid, tok = token()
    (CONF / "state").mkdir(mode=0o700, parents=True, exist_ok=True)
    path = CONF / "state" / f"{appid}-{root.name}.json"
    state = json.loads(path.read_text("utf-8")) if path.exists() else {}

    def save():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)

    if state.get("draft") and not again:
        why = "上次提交结果不明，请先到后台草稿箱确认有没有这篇" if state["draft"] == "unknown" else "这篇已经导入过"
        raise Stop(f"[防重复] {why}；确需再建一篇请加 --again")
    q = {"access_token": tok}
    # 按图片内容记住已上传的结果，重试时不重复上传。旧版记录只有一张图，先转成新格式
    urls, covers = state.setdefault("urls", {}), state.setdefault("covers", {})
    if old := state.pop("image", None):
        for store, value in ((urls, state.pop("url", None)), (covers, state.pop("cover", None))):
            if value:
                store[old] = value
    sha = {n: hashlib.sha256(b).hexdigest() for n, b in images.items()}
    for i, (name, blob) in enumerate(images.items(), 1):
        if sha[name] not in urls:
            stage = f"上传正文图片 {i}/{len(images)}"
            urls[sha[name]] = need(stage, upload(stage, "/cgi-bin/media/uploadimg", q, name, blob), "url")
            save()
    print(f"[上传正文图片] 通过，共 {len(images)} 张")
    cover_sha = hashlib.sha256(cover).hexdigest()
    if cover_sha not in covers:
        body = upload("上传封面", "/cgi-bin/material/add_material", {**q, "type": "image"}, "cover.jpg", cover)
        covers[cover_sha] = need("上传封面", body, "media_id")
        save()
    print("[上传封面] 通过")

    content = re.sub(IMG, lambda m: f'<img src="{html.escape(urls[sha[m[1]]])}"', content)
    article = {
        "article_type": "news",
        "title": meta["title"],
        "author": meta["author"],
        "digest": meta["digest"],
        "content": content,
        "content_source_url": meta["source_url"],
        "thumb_media_id": covers[cover_sha],
    }
    previous = state.get("draft")
    state["draft"] = "unknown"
    save()
    try:
        media_id = need("新建草稿", call("新建草稿", "/cgi-bin/draft/add", q, {"articles": [article]}), "media_id")
    except Stop as e:
        if "错误码" in str(e):  # 微信明确拒绝，草稿没有建成
            state["draft"] = previous
            save()
            raise
        raise Stop(f"{e}；结果不明，请先到后台草稿箱确认，不要直接重试") from None
    state["draft"] = media_id
    save()
    print("[新建草稿] 通过")

    try:
        item = call("回读核对", "/cgi-bin/draft/get", q, {"media_id": media_id})["news_item"][0]
    except (Stop, KeyError, IndexError) as e:
        raise Stop(f"草稿已建好，但回读失败，请到后台人工核对（{e if isinstance(e, Stop) else '返回结构异常'}）") from None
    got = item.get("content", "")
    bad = [n for n, ok in (
        ("标题", item.get("title") == meta["title"]),
        ("作者", item.get("author") == meta["author"]),
        ("正文文字", plain(got) == plain(content)),
        ("配图", between_images(got) == between_images(content)),
        ("表格", got.count("<table") == content.count("<table")),
        ("公式", fractions(got) == fractions(content)),
    ) if not ok]
    if bad:
        raise Stop(f"草稿已建好，但这些内容和本地不一致，请到后台核对：{'、'.join(bad)}")
    print("[回读核对] 通过：标题、作者、正文文字、配图位置和表格都一致。请到公众号后台草稿箱修改、预览和发表")


def main():
    args = sys.argv[1:]
    again = "--again" in args
    args = [a for a in args if a != "--again"]
    if args == ["setup"]:
        setup()
    elif args == ["check"]:
        check()
    elif len(args) == 2 and args[0] == "send":
        send(Path(args[1]).resolve(), again)
    else:
        raise Stop(__doc__)


try:
    main()
except Stop as e:
    print(e, file=sys.stderr)
    sys.exit(1)
