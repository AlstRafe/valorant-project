// 一時的な調査（マージ前に消す）
"use strict";
const { chromium } = require("playwright");
const base = process.argv[2];
(async () => {
  const browser = await chromium.launch({ channel: "msedge", args: ["--disable-gpu"] });
  for (const [lang, width, scale] of [["en-GB", 1180, 1.25], ["ko", 1180, 1.5], ["ja", 1180, 1.25], ["en-GB", 1000, 1.25], ["en-GB", 1180, 1]]) {
    const context = await browser.newContext({ viewport: { width, height: 800 }, deviceScaleFactor: scale, reducedMotion: "no-preference" });
    await context.addCookies([{ name: "lang", value: lang, url: base }]);
    const page = await context.newPage();
    await page.goto(base + "/", { waitUntil: "load" });
    const tag = `${lang}-${width}-${scale}`;
    for (const t of [300, 3000]) {
      await page.waitForTimeout(t);
      const state = await page.evaluate(() => document.getAnimations().map((a) => {
        const t = a.effect.target;
        return `${t.tagName}.${[...t.classList].join(".")}${a.effect.pseudoElement || ""} ${a.animationName} ${a.playState} ct=${Math.round(a.currentTime || 0)} p=${a.effect.getComputedTiming().progress} tl=${a.timeline && a.timeline.constructor.name}`;
      }).slice(0, 14));
      console.log(tag, t, "\n  " + state.join("\n  "));
      await page.screenshot({ path: `probe/${tag}-${t}.png` });
    }
    await page.evaluate(async () => { for (let y = 0; y < document.documentElement.scrollHeight; y += 400) { scrollTo(0, y); await new Promise((r) => setTimeout(r, 80)); } });
    await page.waitForTimeout(2000);
    await page.evaluate(() => scrollTo(0, 0));
    await page.waitForTimeout(2000);
    await page.screenshot({ path: `probe/${tag}-after.png`, fullPage: true });
    const state = await page.evaluate(() => document.getAnimations().filter((a) => a.playState !== "finished").map((a) => {
      const t = a.effect.target;
      return `${t.tagName}.${[...t.classList].join(".")}${a.effect.pseudoElement || ""} ${a.animationName} ${a.playState} ct=${Math.round(a.currentTime || 0)} p=${a.effect.getComputedTiming().progress} start=${a.startTime}`;
    }).slice(0, 20));
    console.log(tag, "after\n  " + state.join("\n  "));
    await context.close();
  }
  await browser.close();
})();
