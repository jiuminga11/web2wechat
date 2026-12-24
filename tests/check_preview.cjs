// 在手机和桌面宽度下检查预览页，并模拟“复制正文 → 粘贴到富文本编辑器”。
// 用法: heavy-run --mem 1G -- node check_preview.cjs <playwright-core 路径> <chrome 路径> <preview 目录> <截图目录>
const http = require("http"), fs = require("fs"), path = require("path");
const [pw, chrome, dir, shots] = process.argv.slice(2);
const { chromium } = require(pw);
const types = { ".html": "text/html; charset=utf-8", ".jpg": "image/jpeg" };
const norm = (s) => s.replace(/\s/g, "");

(async () => {
  fs.mkdirSync(shots, { recursive: true });
  const srv = http.createServer((q, r) => {
    const name = path.basename(q.url === "/" ? "index.html" : q.url);
    if (name === "editor") return r.writeHead(200, { "Content-Type": types[".html"] }).end('<div id="e" contenteditable style="width:360px">x</div>');
    const f = path.join(dir, name);
    if (!fs.existsSync(f)) return r.writeHead(404).end();
    r.writeHead(200, { "Content-Type": types[path.extname(f)] || "application/octet-stream" }).end(fs.readFileSync(f));
  });
  await new Promise((ok) => srv.listen(0, "127.0.0.1", ok));
  const base = `http://127.0.0.1:${srv.address().port}/`;
  const browser = await chromium.launch({ executablePath: chrome });
  try {
    const ctx = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const page = await ctx.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto(base);
    console.log("390px", await page.evaluate(() => ({
      overflow: document.documentElement.scrollWidth - innerWidth,
      wide: [...document.querySelectorAll("#body *")].filter((e) => e.getBoundingClientRect().right > innerWidth + 1).length,
      imgs: [...document.querySelectorAll("#body img")].map((e) => e.naturalWidth),
      height: document.documentElement.scrollHeight,
    })));
    const h = await page.evaluate(() => document.documentElement.scrollHeight);
    for (let y = 0, i = 0; y < h; y += 3600, i++)
      await page.screenshot({ path: path.join(shots, `m${String(i).padStart(2, "0")}.png`), fullPage: true, clip: { x: 0, y, width: 390, height: Math.min(3600, h - y) } });
    await page.click("#copy");
    console.log("复制提示:", await page.textContent("#msg"));
    const ed = await ctx.newPage();
    await ed.goto(base + "editor");
    await ed.click("#e");
    await ed.keyboard.press("Control+A");
    await ed.keyboard.press("Control+V");
    const got = await ed.evaluate(() => ({ t: document.querySelector("#e").textContent, tables: document.querySelectorAll("#e table").length, img: document.querySelectorAll("#e img").length, green: !!document.querySelector('#e [style*="0, 105, 92"],#e [style*="00695c"]') }));
    const want = norm(await page.evaluate(() => document.querySelector("#clean").content.textContent));
    console.log("粘贴后文字一致:", norm(got.t) === want, "表格", got.tables, "图片", got.img, "样式保留", got.green);
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.screenshot({ path: path.join(shots, "desktop.png") });
    console.log("页面错误:", errors.length, errors.join("; "));
  } finally {
    await browser.close();
    srv.close();
  }
})().catch((e) => { console.error(e); process.exit(1); });
