"""用本机模拟的微信接口测试 push_draft.py，不联网、不用真实密钥。

用法: python3 -I test_push_draft.py <文章目录>
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/push_draft.py"
BUILD = SCRIPT.with_name("build.py")
ART = sys.argv[1]
SECRET, TOKEN = "a1" * 16, "MOCK-TOKEN-VALUE"
fault, calls, drafts, sent = {}, [], {}, {}


def payload(body):
    return body.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.reply()

    def do_POST(self):
        self.reply()

    def reply(self):
        name = self.path.split("?")[0].removeprefix("/cgi-bin/")
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        calls.append(name)
        f = fault.get(name)
        if f == "drop":
            self.connection.close()
            return
        if isinstance(f, dict):
            out = f
        elif name == "stable_token":
            assert json.loads(body)["secret"] == SECRET
            out = {"access_token": TOKEN, "expires_in": 7200}
        elif TOKEN not in self.path:
            out = {"errcode": 40001, "errmsg": "x"}
        elif name == "draft/count":
            out = {"total_count": len(drafts)}
        elif name == "media/uploadimg":
            assert b"\xff\xd8" in body and b'name="media"' in body
            if f == "second" and calls.count(name) == 2:
                out = {"errcode": 45009, "errmsg": "x"}
            else:
                sha = hashlib.sha256(payload(body)).hexdigest()
                out = {"url": f"http://mmbiz.qpic.cn/{sha}?a=1&b=2"}
        elif name == "material/add_material":
            assert "type=image" in self.path
            sent["cover"] = payload(body)
            out = {"media_id": "COVER", "url": "x"}
        elif name == "draft/add":
            assert b"\\u" not in body
            a = json.loads(body)["articles"][0]
            assert a["thumb_media_id"] == "COVER" and not re.search(r'<img src="(?!http://mmbiz)', a["content"])
            drafts["D1"] = a
            out = {"media_id": "D1"}
        elif name == "draft/get":
            a = dict(drafts["D1"])
            if f == "cut":
                a["content"] = a["content"][:3000]
            if f == "swap":  # 图片都在，但全挪到了文末
                imgs = re.findall(r"<img[^>]*>", a["content"])
                a["content"] = re.sub(r"<img[^>]*>", "", a["content"]) + "".join(imgs)
            out = {"news_item": [a]}
        data = json.dumps(out, ensure_ascii=False).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)


srv = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
threading.Thread(target=srv.serve_forever, daemon=True).start()


def home(mode=0o600):
    h = Path(tempfile.mkdtemp(prefix="hu-wechat-test-", dir="/tmp/opencode"))
    d = h / ".config/hu-wechat-mp"
    d.mkdir(parents=True)
    c = d / "credentials.json"
    c.write_text(json.dumps({"appid": "wx" + "0" * 16, "secret": SECRET}))
    c.chmod(mode)
    return h


def run(h, *args, base=None):
    calls.clear()
    env = {**os.environ, "HOME": str(h), "WECHAT_API_BASE_FOR_TEST": base or f"http://127.0.0.1:{srv.server_port}", "NO_PROXY": "127.0.0.1"}
    r = subprocess.run([sys.executable, "-I", str(SCRIPT), *args], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    out = r.stdout + r.stderr
    assert SECRET not in out and TOKEN not in out and "Traceback" not in out, out
    return r.returncode, out


def case(name, faults, args, code, expect, h=None, called=None, not_called=None, **kw):
    fault.clear()
    fault.update(faults)
    h = h or home()
    rc, out = run(h, *args, **kw)
    ok = rc == code and re.search(expect, out) and (not called or called in calls) and (not not_called or not_called not in calls)
    print("通过" if ok else "失败", name, "" if ok else f"\n  rc={rc} calls={calls}\n  {out}")
    results.append(bool(ok))
    return h


def article(body, cover="./images/card.jpg", names=("card", "a", "b"), author="测试"):
    """临时文章：封面 card、正文图片 a 和 b 是三张不同的图。"""
    from PIL import Image

    root = Path(tempfile.mkdtemp(prefix="hu-wechat-art-", dir="/tmp/opencode"))
    (root / "source").mkdir()
    for i, n in enumerate(names):
        Image.new("RGB", (40, 30), (80 * i, 90, 200)).save(root / "source" / f"{n}.png")
    (root / "article.md").write_text(f"---\ntitle: 测试\nauthor: {author}\ncover: {cover}\nsource_url: https://example.com/\ndigest: 测试\n---\n\n{body}\n", "utf-8")
    r = subprocess.run([sys.executable, "-I", str(BUILD), str(root)], capture_output=True, text=True)
    return root, r.returncode, r.stdout + r.stderr


def check(name, ok, detail=""):
    print("通过" if ok else "失败", name, "" if ok else f"\n  {detail}")
    results.append(bool(ok))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


results = []
S = ["send", ART]
case("只读检查", {}, ["check"], 0, "草稿权限. 通过", not_called="draft/add")
h = case("完整导入", {}, S, 0, "回读核对. 通过", called="draft/get")
case("重复导入被拦", {}, S, 1, "已经导入过", h=h, not_called="draft/add")
case("--again 复用已传图片", {}, [*S, "--again"], 0, "回读核对. 通过", h=h, not_called="material/add_material")
case("IP 不在白名单", {"stable_token": {"errcode": 40164, "errmsg": "invalid ip 1.2.3.4 ipv6 ::ffff:1.2.3.4, not in whitelist"}}, ["check"], 1, r"40164.*1\.2\.3\.4")
case("密钥错误", {"stable_token": {"errcode": 40125, "errmsg": "x"}}, ["check"], 1, "获取凭证.*40125")
case("无草稿权限", {"draft/count": {"errcode": 48001, "errmsg": "x"}}, ["check"], 1, "草稿权限.*48001")
case("封面上传失败即停", {"material/add_material": {"errcode": 45009, "errmsg": "x"}}, S, 1, "上传封面.*45009", not_called="draft/add")
h = case("正文超长被拒", {"draft/add": {"errcode": 45002, "errmsg": "x"}}, S, 1, "新建草稿.*45002.*复制粘贴")
case("被拒后可直接重试", {}, S, 0, "回读核对. 通过", h=h, not_called="media/uploadimg")
h = case("提交时断网", {"draft/add": "drop"}, S, 1, "新建草稿.*网络错误.*结果不明")
case("结果不明时拦住重试", {}, S, 1, "结果不明", h=h, not_called="draft/add")
case("回读内容缺失", {"draft/get": "cut"}, S, 1, "不一致.*正文文字")
case("回读接口失败", {"draft/get": {"errcode": 45009, "errmsg": "x"}}, S, 1, "草稿已建好，但回读失败")
case("密钥文件权限过宽", {}, ["check"], 1, "权限过宽", h=home(0o644), not_called="stable_token")
case("拒绝非本机测试地址", {}, ["check"], 1, "只允许 127", base="http://example.com")
case("setup 不覆盖已有密钥", {}, ["setup"], 1, "已存在")

for author, valid in (("甲" * 8, True), ("甲" * 9, False), ("a" * 16, True), ("a" * 17, False),
                      ("胡祥恩与他的 AI 智能体", False), ("胡祥恩与AI智能体", True), ("胡祥恩与 AI智能体", False), ("甲" * 7 + "😀", False)):
    sample, rc, out = article("测试署名", names=("card",), author=author)
    check("排版时提示署名超长但仍可预览", rc == 0 and ("最多 8 字" in out) != valid, out)
    if valid:
        case("八字以内署名通过", {}, ["send", str(sample)], 0, "回读核对. 通过")
        check("不截断署名", drafts["D1"]["author"] == author)
    else:
        case("署名超长在请求前拦住", {}, ["send", str(sample)], 1, "本地检查.*作者.*最多 8 字", not_called="stable_token")
h = case("微信仍拒绝署名时提示改短", {"draft/add": {"errcode": 45110}}, S, 1, "45110.*缩短署名")
case("明确拒绝后不需另建确认", {}, S, 0, "回读核对. 通过", h=h)

# 多张配图
MULTI = "![图甲](./images/a.jpg)\n\n第一段\n\n![图乙](./images/b.jpg)\n\n第二段\n\n![图甲](./images/a.jpg)"
root, rc, out = article(MULTI)
check("多图排版", rc == 0, out)
M = ["send", str(root)]
h = case("多图导入", {}, M, 0, "共 2 张[\\s\\S]*回读核对. 通过")
check("同一张图只传一次", calls.count("media/uploadimg") == 2, calls)
order = [sha(root / f"images/{n}.jpg") for n in "aba"]
check("每张图回到原位", re.findall(r"qpic\.cn/(\w+)", drafts["D1"]["content"]) == order, drafts["D1"]["content"])
check("封面用的是封面图", sent["cover"] == (root / "images/card.jpg").read_bytes())
page = (root / "preview/index.html").read_text("utf-8")
check("预览页列出封面和各图位置", all(x in page for x in ("只作封面", "配图 3", "插到“第一段”之后", "插到文首")), page[:3000])
h = case("第二张上传失败即停", {"media/uploadimg": "second"}, M, 1, "上传正文图片 2/2.*45009", not_called="draft/add")
case("重试只补传缺的图", {}, M, 0, "回读核对. 通过", h=h)
check("补传一张", calls.count("media/uploadimg") == 1, calls)
case("图片挪位能发现", {"draft/get": "swap"}, M, 1, "不一致.*配图")
only, rc, out = article("只有文字")
case("只有封面、正文无图", {}, ["send", str(only)], 0, "共 0 张[\\s\\S]*回读核对. 通过", not_called="media/uploadimg")

(root / "images/b.jpg").rename(root / "images/b-moved.jpg")
case("正文图片缺失", {}, M, 1, "找不到图片 b.jpg", not_called="stable_token")
(root / "images/b.jpg").write_bytes(b"\x89PNG")
case("正文图片不是 JPG", {}, M, 1, "小于 1MB 的 JPG：b.jpg", not_called="stable_token")
for name, body in (("外链图片", "![x](https://example.com/a.jpg)"), ("source 里没有的图", "![x](./images/none.jpg)"), ("夹在文字里的图", "前![x](./images/a.jpg)后")):
    _, rc, out = article(body)
    check(f"排版时拒绝{name}", rc and "Traceback" not in out, out)

# 旧版导入记录只有一张图，格式不同
h = home()
state = h / f".config/hu-wechat-mp/state/{'wx' + '0' * 16}-{Path(ART).resolve().name}.json"
state.parent.mkdir()
state.write_text(json.dumps({"image": sha(Path(ART) / "images/body.jpg"), "url": "http://mmbiz.qpic.cn/old", "cover": "COVER", "draft": "D0"}))
case("旧记录仍能防重复", {}, S, 1, "已经导入过", h=h, not_called="draft/add")
case("旧记录的图片可复用", {}, [*S, "--again"], 0, "回读核对. 通过", h=h, not_called="media/uploadimg")
check("封面也没有重传", "material/add_material" not in calls and "mmbiz.qpic.cn/old" in drafts["D1"]["content"], calls)
print(f"{sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
