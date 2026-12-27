# web2wechat

把网页上的文章排成公众号样式，存进草稿箱。修改、预览和发表都在公众号后台手动完成。

目前的来源只有[胡思有迹](https://web.xiangenhu.info/writings)。中文文章不论网页还是 PDF 都可以直接抓取，英文文章不处理。

## 用网页导入

登录导入网页，贴上文章链接，点“抓取并排版”。文章页会显示与原文核对的结果，以及没有放进正文的文字；核对不通过时不能存草稿。看过预览后勾选确认，点“存进公众号草稿箱”。标题、作者、摘要和封面可以在网页里改，勾选“封面图也放在正文开头”会在正文最前面放同一张图，正文到公众号后台改。

- 列表里的“移出”只是不再显示，可以放回；文件不删，公众号后台的草稿也不受影响。名单在 `articles/hidden.json`。
- 网页服务是 `web/server.py`，只监听本机 `127.0.0.1:4197`，由 Cloudflare 隧道对外。
- 查看登录账号：`cat ~/.config/web2wechat/登录信息.txt`。修改：`python3 web/server.py passwd`。
- 服务状态：`systemctl --user status web2wechat`。重启后要重新登录。
- 首次安装：运行 `python3 web/server.py init`，把 `web/web2wechat.service` 复制到 `~/.config/systemd/user/`，再执行 `systemctl --user enable --now web2wechat`。

文章和抓取到的原件存在 `articles/`，只留在本机，不进 Git 仓库。

## 用命令导入

以下命令都在本目录运行，`$A` 是文章目录，例如 `articles/xiangenhu/28d95a24-ai-friend`。

1. 抓取原文，生成 `$A/`。有第 2 版时默认用第 2 版，`--version 1` 可改用原版；`--name` 是文件夹名里的英文短名：

   ```bash
   python3 -I scripts/sources/xiangenhu.py fetch <文章链接> --name lifelong-empowerment
   ```
2. 排版，生成草稿和预览页：

   ```bash
   heavy-run --mem 512M --disk 256M -- python3 -I scripts/build.py $A
   ```

3. 与原文逐字比对：

   ```bash
   python3 -I scripts/sources/xiangenhu.py check $A
   ```

4. 填齐 `$A/导入记录.md`。看过预览并确认后，先只读检查，再导入：

   ```bash
   python3 -I scripts/push_draft.py check
   python3 -I scripts/push_draft.py send $A
   ```

5. 到[公众号后台](https://mp.weixin.qq.com/)的草稿箱修改、预览，勾选 AI 创作和原创声明，然后发表。

首次使用要在自己的终端运行 `python3 -I scripts/push_draft.py setup` 录入密钥，并在[微信开发者平台](https://developers.weixin.qq.com/platform/)把本机公网 IP 加入 API IP 白名单。

## 上传单独的网页

在导入网页选一个 `.html` 文件（最大 30MB），其余步骤相同。命令行写法：

```bash
python3 -I scripts/sources/webpage.py add <网页文件>
```

- 网页按段上传，进度条显示服务器已经确认的部分。网络中断时只重试当前段；如果仍未成功，保持页面打开，网络恢复后点“继续上传”。刷新页面或进度过期后需从头上传。
- 上传文件只生成本地预览，不会提交微信。若是点“存进公众号草稿箱”后断线，请先到公众号后台确认结果，不要直接重试。
- 只解析，不运行网页里的脚本。靠脚本才显示内容的网页，要先在浏览器里另存为单个文件。
- 看得见的文字都放进正文，与原网页逐字比对；按钮、菜单和隐藏文字不放，在文章页逐条列出。
- 图片要包含在文件里。放在别的网站上的图片不会下载，会给出提醒。
- 视频不能随草稿一起存，原位放封面图，视频在文章页下载后到公众号后台上传。
- 公式、动图和复杂的矢量图不支持。

## PDF 文章

`scripts/pdf_article.py` 按字号、颜色、竖条和底色判断标题、引用、公式、列表和表格。转换后由 `scripts/pdf_check.py` 重新读一遍 PDF 来核对，不采用转换时的判断。

- 会拦住：文字对不上，或去掉了不像页眉页脚的文字。
- 会提醒：上标、加粗、链接、注释编号对不上。
- 查不出：标题级别、分段、引用和表格的样子，要在预览里看一眼。


- 去掉的只有页眉页脚、首页标题和署名，逐条记在 `source/removed.json`。
- 注释编号排成上标，每页底部的脚注移到文末的“注释”里，网址直接写在注释后面。
- 和正文同色、看不出来的链接不保留，网址写进 `导入记录.md`。
- 扫描版、加密的 PDF 和内嵌小图不支持，会说明原因。

## 图片、链接和公式

- 原图放在 `source/`，`build.py` 把它转成 `images/` 里同名的 JPG，例如 `source/fig1.png` → `./images/fig1.jpg`。转换后须小于 1MB。
- 封面写在 `article.md` 开头的 `cover` 字段。正文图片单独成段，写成 `![说明](./images/fig1.jpg)`，可以有多张。封面要不要也放进正文，由正文里写不写它决定。
- 正文里的外链在公众号里点不开，排版时改成编号，网址列在文末。

- 公式写成 `\(…\)`（行内）或 `\[…\]`（单独成段），支持分数、上下标、希腊字母和常用符号，排成文字而不是图片。遇到不支持的写法会报错。

## 文件

| 路径 | 用途 |
| --- | --- |
| `scripts/build.py` | `article.md` → `draft.html`（导入用）和 `preview/`（预览、复制粘贴用） |
| `scripts/pdf_layout.py`、`scripts/pdf_article.py` | 读出 PDF 的文字和图形，转成 `article.md` |
| `scripts/pdf_check.py` | 独立核对 PDF 与排版结果 |
| `scripts/check_pdf.py` | 只用于手工整理的第一篇文章 |
| `scripts/push_draft.py` | 录入密钥、只读检查、新建草稿并回读核对 |
| `scripts/sources/` | 各来源的抓取模块 |
| `tests/test_push_draft.py` | 用模拟接口测试导入脚本 |
| `tests/test_xiangenhu.py`、`tests/test_pdf.py`、`tests/test_webpage.py` | 用模拟网站、小 PDF 和小网页测试抓取、转换和比对 |
| `web/` | 导入网页：服务、页面和 systemd 单元 |
| `tests/test_web.py`、`tests/check_web.cjs` | 用模拟接口测试导入网页，可加浏览器完整流程 |
| `tests/check_preview.cjs` | 检查手机宽度显示和复制粘贴 |

运行测试：

```bash
python3 -I tests/test_xiangenhu.py
python3 -I tests/test_pdf.py
python3 -I tests/test_webpage.py
heavy-run --mem 512M -- python3 -I tests/test_web.py
heavy-run --mem 512M -- python3 -I tests/test_push_draft.py articles/xiangenhu/28d95a24-ai-friend
```

## 微信接口的限制

- 标题不超过 32 字，作者不超过 16 字，摘要不超过 120 字。
- 官方文档写明正文少于 2 万字符、小于 1MB。2026-12-24 实测：文字 9478、含排版代码 39123 字符的正文可以导入。文字本身超过 2 万的情况没有测过。
- 正文图片必须先上传到微信，外链图片会被过滤。
- 个人号可以用接口建草稿，不能用接口发表。
- 原创声明、快捷转载和 AI 创作声明在后台设置，脚本不处理。
- 回读只核对标题、作者、正文文字、配图和表格数量，摘要和原文链接要在后台看一眼。
