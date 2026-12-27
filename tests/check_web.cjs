// 由 test_web.py 调用：在手机和桌面宽度下，从登录走到存草稿。密码从标准输入读。
const [pw, chrome, base, link, picture, shots, webpage] = process.argv.slice(2);
const { chromium } = require(pw);
const fs = require("fs"), path = require("path");
const must = (ok, what) => { console.log(ok ? "  好" : "  坏", what); if (!ok) throw Error(what); };

(async () => {
  fs.mkdirSync(shots, { recursive: true });
  const browser = await chromium.launch({ executablePath: chrome });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
    const shot = (n) => page.screenshot({ path: path.join(shots, n + ".png"), fullPage: true });
    const fits = async (n) => must(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), n + "没有横向溢出");
    await page.goto(base);
    await page.fill("[name=user]", "tester");
    await page.fill("[name=password]", fs.readFileSync(0, "utf8"));
    await page.click("button");
    await page.waitForSelector("#link");
    await fits("首页"); await shot("1-home");
    await page.fill("#link", link);
    await page.click("#go button");
    await page.waitForURL("**/a/**");
    const frame = page.frameLocator("#view");
    await frame.locator("h1").waitFor();
    must((await frame.locator("h1").textContent()).includes("浏览器里走一遍"), "预览显示文章");
    must(await page.isVisible("#proof") && (await page.textContent("#proof")).includes("已和原文逐字核对"), "看得见核对结果");
    must(await page.isDisabled("#send"), "没勾选时按钮不能点");
    await page.check("#c1");
    must(await page.isEnabled("#send"), "勾选后可以点");
    await page.fill("#digest", "在网页里改过的摘要");
    must(await page.isDisabled("#send"), "有没保存的修改时不能点");
    await page.setInputFiles("#file", picture);
    await page.waitForFunction(() => document.querySelector("#cover").src.startsWith("blob:"));
    await page.waitForFunction(() => document.querySelector("#cover").naturalWidth > 0);
    must(!(await page.isChecked("#lead")), "默认不把封面放进正文");
    await page.check("#lead");
    await page.click("#b-save");
    await page.waitForFunction(() => document.querySelector("#m3").textContent.includes("已保存"));
    await frame.locator('img[src="cover-1.jpg"]').waitFor();
    must(await page.isChecked("#lead"), "勾选后预览开头出现封面图");
    must((await page.getAttribute("#cover", "src")).includes("cover-1.jpg"), "封面已换");
    must(!(await page.isChecked("#c1")), "修改后要重新确认");
    await fits("文章页"); await shot("2-article");
    await page.check("#c1");
    await page.click("#send");
    await page.waitForFunction(() => document.querySelector("#m4").textContent.includes("回读核对"));
    must(await page.isDisabled("#send") && await page.isVisible("#warn"), "存完后拦住重复提交");
    await shot("3-sent");
    await page.check("#c1");
    must(await page.isDisabled("#send"), "再建一篇需要第二个确认");
    await page.setViewportSize({ width: 1280, height: 900 });
    await fits("桌面"); await page.screenshot({ path: path.join(shots, "4-desktop.png") });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(base);
    // 让文件跨三段。第二段模拟隧道和网络中断，最后一段丢掉响应。
    const size = 512 * 1024;
    const upload = Buffer.concat([fs.readFileSync(webpage), Buffer.alloc(2 * size, 32)]);
    const offsets = [];
    page.on("request", r => {
      if (r.url() === base + "/api/upload-part") offsets.push(Number(r.headers()["x-upload-offset"]));
    });
    await page.evaluate(size => {
      const request = window.fetch;
      const delay = window.setTimeout;
      window.setTimeout = (fn, ms, ...args) => delay(fn, ms <= 3000 ? 5 : ms, ...args);
      let failed = 0, lost = false, waits = 0;
      window.fetch = async (url, opts) => {
        if (url !== "/api/upload-part") return request(url, opts);
        const offset = Number(opts.headers["X-Upload-Offset"]);
        if (offset === size) {
          if (++failed === 1) return new Response(null, {status: 530});
          if (failed === 2) return new Response("{", {status: 409});
          if (failed === 3) throw new TypeError("模拟传输中断");
          if (++waits <= 4) return Response.json({busy:true,error:"正在排版"}, {status:409});
        }
        const response = await request(url, opts);
        if (offset === 2 * size && !lost) {
          lost = true;
          await response.text();
          throw new TypeError("模拟确认丢失");
        }
        return response;
      };
    }, size);
    await page.setInputFiles("#page", {name: "公众号排版稿.html", mimeType: "text/html", buffer: upload});
    await fits("带上传的首页"); await shot("5-upload");
    await page.click("#up button");
    await page.waitForFunction(() => document.querySelector("#up button").textContent === "继续上传");
    must(await page.locator("#transfer").evaluate(e => e.value) === size, "断线时保留已确认进度");
    must((await page.textContent("#m5")).includes("不会提交公众号草稿"), "提示可继续上传，不是草稿结果不明");
    await page.click("#up button");
    await page.waitForURL("**/a/**");
    must(offsets.join() === [0, size, 2 * size, 2 * size].join(), "只补传未确认段，最后一段可安全重发");
    must((await page.textContent("#m3")).includes("作者还没有填"), "上传后提示填作者");
    must(await page.isVisible("#videos a"), "可以下载视频");
    await page.fill("#author", "作者甲");
    await page.click("#b-save");
    await page.waitForFunction(() => document.querySelector("#m3").textContent.includes("已保存"));
    await page.check("#c1");
    must(await page.isEnabled("#send"), "填好后可以存草稿");
    await fits("上传的文章页"); await shot("6-uploaded");
    await page.goto(base);
    const title = await page.textContent("#list li:first-child a span:first-child");
    const count = await page.locator("#list li").count();
    await page.click("#list li:first-child button");
    await page.waitForFunction(() => !document.querySelector("#away").hidden);
    must(await page.locator("#list li").count() === count - 1, "点移出后从列表消失");
    await page.click("#away summary");
    must((await page.textContent("#gone")).includes(title), "在已移出里能找到");
    await fits("有移出按钮的首页"); await shot("7-hidden");
    await page.click("#gone button");
    await page.waitForFunction(() => document.querySelector("#away").hidden);
    must(await page.locator("#list li").count() === count, "可以放回");
    must(errors.length === 0, "页面没有报错 " + errors.join("; "));
  } finally {
    await browser.close();
  }
})().catch((e) => { console.error(String(e).slice(0, 600)); process.exit(1); });
