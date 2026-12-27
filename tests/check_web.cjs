// 由 test_web.py 调用：在手机和桌面宽度下，从登录走到存草稿。密码从标准输入读。
const [pw, chrome, base, link, picture, shots, webpage] = process.argv.slice(2);
const { chromium } = require(pw);
const fs = require("fs"), path = require("path"), crypto = require("crypto");
// 密码只留在内存里。输出前一律遮掉，填写时不经过会把内容写进报错的 fill()。
const secrets = [];
const hide = (text) => secrets.reduce((t, s) => t.split(s).join("***"), String(text));
const secret = () => { const s = crypto.randomBytes(18).toString("base64url"); secrets.push(s); return s; };
const must = (ok, what) => { console.log(ok ? "  好" : "  坏", hide(what)); if (!ok) throw Error(hide(what)); };
const type = async (box, value) => {
  await box.waitFor();
  const ok = await box.evaluate((e, v) => { e.value = v; e.dispatchEvent(new Event("input", { bubbles: true })); return true; }, value).catch(() => false);
  if (!ok) throw Error("密码框没有填上");
};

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
    const adminPassword = fs.readFileSync(0, "utf8");
    secrets.push(adminPassword);
    await type(page.locator("[name=password]"), adminPassword);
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
    must(await page.isVisible("#covers") === await page.evaluate(() => A.covers.length > 0), "只在有候选时显示封面选择");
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
    await page.fill("#author", "胡祥恩与他的 AI 智能体");
    must(await page.textContent("#n-author") === "11 / 8" && await page.isVisible("#author:invalid"), "长署名按中英文混排计字并阻止保存");
    await page.fill("#author", "胡祥恩与AI智能体");
    must(await page.textContent("#n-author") === "8 / 8" && await page.isVisible("#author:valid"), "缩短署名后解除限制");
    await page.fill("#author", "作者甲");
    await page.click("#b-save");
    await page.waitForFunction(() => document.querySelector("#m3").textContent.includes("已保存"));
    await page.check("#c1");
    must(await page.isEnabled("#send"), "填好后可以存草稿");
    // 自动选中的是 option-1.jpg，另一张候选是视频海报 img-1.jpg。
    const option = (n) => `#options input[value="${n}"]`;
    const picked = () => page.locator("#options input:checked").evaluateAll(a => a.map(e => e.value).join());
    const coverSrc = () => page.getAttribute("#cover", "src");
    const save = async () => {
      const sent = page.waitForRequest(r => r.url() === base + "/api/save");
      await page.click("#b-save");
      const body = (await sent).postDataJSON();
      await page.waitForFunction(() => document.querySelector("#m3").textContent.includes("已保存") && !document.querySelector("#covers").disabled);
      return body;
    };
    must(await page.isVisible("#covers") && await picked() === "option-1.jpg" && (await coverSrc()).includes("/option-1.jpg"), "自动选中封面图并列出候选");
    must(await page.locator(option("img-1.jpg")).count() === 1, "视频海报也在候选里");
    await page.waitForFunction(() => [...document.querySelectorAll("#options img")].every(i => i.naturalWidth > 0));
    must(await page.locator("#options img").evaluateAll(a => a.every(i => getComputedStyle(i).objectFit === "contain")), "候选缩略图完整显示");
    await page.focus(option("option-1.jpg"));
    for (let i = await page.locator("#options input").count(); i > 0 && await picked() !== "img-1.jpg"; i--) await page.keyboard.press("ArrowDown");
    must(await picked() === "img-1.jpg" && (await coverSrc()).includes("/img-1.jpg"), "用键盘改选，大图跟着换");
    must(await page.isDisabled("#send"), "改选封面后没保存不能存草稿");
    let body = await save();
    must(body.cover_choice === "img-1.jpg" && !("cover" in body), "选候选时只传文件名");
    must(await picked() === "img-1.jpg" && (await coverSrc()).includes("/img-1.jpg"), "保存后保持选中");
    // 扣住手动图片的读取，先改选候选再放行，旧图片不能盖掉新选择。
    await page.evaluate(() => {
      const Native = window.Image;
      window.Image = function () {
        window.Image = Native;
        const img = new Native();
        Object.defineProperty(img, "src", { configurable: true, set(v) {
          window.releaseCover = () => new Promise((done, fail) => {
            img.addEventListener("load", () => done());
            img.addEventListener("error", () => fail(Error("测试图片打不开")));
            delete img.src; img.src = v;
          });
        } });
        return img;
      };
    });
    await page.check("#c1");
    must(await page.isEnabled("#send"), "保存候选并重新确认后可以存草稿");
    await page.setInputFiles("#file", picture);
    await page.waitForFunction(() => !!window.releaseCover);
    must(await page.isDisabled("#send"), "图片读取时不能存草稿");
    await page.check(option("option-1.jpg"));
    await page.evaluate(() => window.releaseCover());
    must(await picked() === "option-1.jpg" && (await coverSrc()).includes("/option-1.jpg"), "晚读完的图片不会盖掉候选");
    await page.setInputFiles("#file", picture);
    await page.waitForFunction(() => document.querySelector("#cover").src.startsWith("blob:"));
    must(await picked() === "", "手动上传后取消候选");
    body = await save();
    must(!!body.cover && !("cover_choice" in body), "手动上传时只传图片");
    must((await coverSrc()).includes("/cover-1.jpg") && await picked() === "cover-1.jpg", "手动封面保存后也在候选里并选中");
    await page.setInputFiles("#file", picture);
    await page.waitForFunction(() => document.querySelector("#cover").src.startsWith("blob:"));
    await page.check(option("option-1.jpg"));
    body = await save();
    must(body.cover_choice === "option-1.jpg" && !("cover" in body), "从手动上传切回候选");
    must(await picked() === "option-1.jpg" && (await coverSrc()).includes("/option-1.jpg"), "切回后保持选中");
    await page.check("#c1");
    must(await page.isEnabled("#send"), "切换封面并保存后可以存草稿");
    await fits("上传的文章页"); await shot("6-uploaded");
    // 排版模板：换一套马上预览，保存后才算数。
    const settled = () => page.waitForFunction(() => !document.querySelector("#view").classList.contains("wait") && !checking);
    const inFrame = () => page.evaluate(() => { const b = copyBody(); return { html: b.innerHTML, text: b.textContent.replace(/\s/g, ""), query: document.querySelector("#view").contentWindow.location.search }; });
    const theme = (k) => page.locator(`#themes input[value="${k}"]`);
    must(await page.locator("#themes input").count() === 6 && await page.locator("#modes input").count() === 3, "列出三种方式和六套模板");
    const [first, second] = await page.evaluate(() => Object.keys(D.themes).filter(k => k !== D.default_theme && k !== A.theme));
    let writes = 0;
    page.on("request", r => { if (r.url() === base + "/api/save") writes++; });
    await page.check("#c1");
    await theme(first).check(); await settled();
    const one = await inFrame();
    must(one.query.includes("theme=" + first) && !(await page.textContent("#proof")).includes("没有核对成功"), "换模板后马上预览并核对");
    must(await page.isDisabled("#send") && await page.isVisible("#b-look") && writes === 0, "只是试看，没有保存，也不能存草稿");
    // 扣住前一套的核对结果，先换到后一套再放行，旧结果不能显示出来。
    let release, held = new Promise(ok => { release = ok; }), asked = [];
    await page.route("**/api/verify-theme", async route => {
      asked.push(route.request().postDataJSON().theme);
      if (asked.length > 1) return route.continue();
      await held;
      await route.fulfill({ json: { check: { done: "", errors: ["过期的核对结果"], warnings: [] } } });
    });
    const waiting = page.waitForRequest("**/api/verify-theme");
    await page.locator('#modes input[value="original"]').check();
    await waiting;
    must(await page.isDisabled("#b-save"), "核对时不能保存");
    await theme(first).check(); await theme(second).check();
    release(); await settled();
    await page.unroute("**/api/verify-theme");
    must(asked.length === 2 && asked[1] === second && !(await page.textContent("#proof")).includes("过期的核对结果"), "连续切换时只采用最后一套的核对结果");
    const two = await inFrame();
    must(two.query.includes("theme=" + second) && two.html !== one.html && two.text === one.text, "两套模板样式不同，文字一样");
    await page.check("#def");
    await fits("选模板时的文章页"); await shot("8-themes");
    body = await save(); await settled();
    must(body.mode === await page.evaluate(() => A.mode) && body.theme === second && body.make_default === true, "保存排版方式、模板和默认设置");
    must(await page.evaluate(() => D.default_theme) === second && await theme(second).isChecked() && await page.isDisabled("#def"), "保存后成为默认模板");
    must(!(await page.isChecked("#c1")) && await page.isHidden("#b-look"), "换模板后要重新确认");
    await page.reload(); await settled();
    must(await theme(second).isChecked() && (await inFrame()).html === two.html, "重新打开后还是保存的模板");
    body = await (async () => { await page.fill("#digest", "换模板以后的摘要"); return save(); })();
    must(body.make_default === false && body.theme === second, "平常保存不会改动默认模板");
    await settled();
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
    // 用户管理。临时账号只在测试服务器里，密码随机生成。
    const name = "test-" + crypto.randomBytes(4).toString("hex");
    const said = (text) => page.waitForFunction(t => document.querySelector("#m7").textContent.includes(t), text);
    const row = page.locator("#people li").filter({ hasText: name });
    let password = secret();
    await page.click("#b-users");
    await page.locator("#people li").first().waitFor();
    await page.fill("#u-name", name);
    await type(page.locator("#u-pass"), password);
    await type(page.locator("#u-again"), password);
    await page.click("#add button");
    await said("已创建");
    must(await row.count() === 1 && await page.evaluate(() => !document.querySelector("#u-pass").value && !document.querySelector("#u-again").value), "新增用户后清空密码框");
    await fits("用户管理"); await page.screenshot({ path: path.join(shots, "9-users.png") });

    const other = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const guest = await other.newPage();
    guest.on("pageerror", (e) => errors.push(String(e)));
    const enter = async (value) => {
      await guest.goto(base);
      await guest.fill("[name=user]", name);
      await type(guest.locator("[name=password]"), value);
      await Promise.all([guest.waitForEvent("load"), guest.click("button")]);
      return await guest.locator("#link").count() === 1;
    };
    const out = async () => { await guest.goto(base); return await guest.locator("[name=user]").count() === 1; };
    const guestFits = async (n) => must(await guest.evaluate(() => document.documentElement.scrollWidth <= innerWidth), n + "没有横向溢出");
    must(await enter(password), "普通用户可以登录");
    must(await guest.locator(".adm, #check, #send, #c1, #c2, .tag").count() === 0 && await guest.isHidden("#b-users"), "普通用户看不到微信检查、存稿和用户管理");
    must(await guest.evaluate(() => D.list.length === 0 && D.me.admin === false), "普通用户看不到别人的文章");
    await guestFits("普通用户首页"); await guest.screenshot({ path: path.join(shots, "10-guest-home.png"), fullPage: true });
    await guest.setInputFiles("#page", webpage);
    await guest.click("#up button");
    await guest.waitForURL("**/a/**");
    await guest.fill("#author", "作者乙");
    must(await guest.isDisabled("#copy"), "没保存时不能复制");
    await guest.click("#b-save");
    await guest.waitForFunction(() => document.querySelector("#m3").textContent.includes("已保存") && !document.querySelector("#copy").disabled);
    must(await guest.locator(".adm, #send, #c1, #c2, #warn").count() === 0 && await guest.evaluate(() => !("status" in A)), "普通用户的文章页没有导入状态和存稿控件");
    await guest.evaluate(() => window.addEventListener("copy", e => { window.copied = e.clipboardData.getData("text/html"); }));
    await guest.click("#copy");
    must((await guest.textContent("#m8")).includes("已复制"), "可以复制排版正文");
    must(await guest.evaluate(() => {
      const images = copyBody().querySelectorAll("img").length;
      return copied.length > 0 && !copied.includes("<img") && copied.split("请在此插入图片").length - 1 === images && document.querySelectorAll("#pics a").length === images;
    }), "复制内容标出图片位置，图片可以下载");
    await guestFits("普通用户文章页"); await guest.screenshot({ path: path.join(shots, "11-guest-article.png"), fullPage: true });

    await guest.goto(base);
    const changed = secret();
    await guest.click("#b-pass");
    await type(guest.locator("#p-old"), password);
    await type(guest.locator("#p-new"), changed);
    await type(guest.locator("#p-again"), changed);
    await guest.click("#change button");
    await guest.waitForSelector("[name=user]");
    must(await enter(changed), "改密码后用新密码重新登录");

    password = secret();
    await row.locator("button", { hasText: "重置密码" }).click();
    must((await row.textContent()).includes("立即下线"), "重置前提示会下线");
    await type(row.locator(".ask input").nth(0), password);
    await type(row.locator(".ask input").nth(1), password);
    await row.locator(".ask button.main").click();
    await said("已重置");
    must(await out() && await enter(password), "重置后原来的登录失效，新密码可用");
    await row.locator("button", { hasText: "停用" }).click();
    must((await row.textContent()).includes("立即下线"), "停用前提示会下线");
    await row.locator(".ask button.main").click();
    await said("已停用");
    must(await out() && !(await enter(password)), "停用后立即下线，不能登录");
    await row.locator("button", { hasText: "启用" }).click();
    await said("已启用");
    must(await enter(password), "重新启用后可以登录");
    await other.close();
    must(errors.length === 0, "页面没有报错 " + errors.join("; "));
  } finally {
    await browser.close();
  }
})().catch((e) => { console.error(hide(e).slice(0, 600)); process.exit(1); });
