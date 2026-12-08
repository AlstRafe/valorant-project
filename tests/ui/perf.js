// PC アプリのウィンドウが CPU をどれだけ使うか: グラフィックカード無し（desktop.py の --disable-gpu）の Chromium で、
// アプリのページ（tests/ui/serve.py --desktop）を開いて放っておいたとき（ライブの各場面）と、ホイールで
// スクロールし続けたときの、ブラウザーの全プロセスの CPU（1 コアに対する %）。Linux の /proc で数える。
//
//   node tests/ui/perf.js <base, e.g. http://127.0.0.1:5077> [seconds idle, default 20]
//
// 数字は PC によって違う: 同じ PC で前後を比べる（例: git stash してもう一度）。2026-12-08、クラウドの 4 コアで:
// トップのスクロール 53 % -> 30 %（body.app.reveal、ぼかし無し）、プレイヤー 30 % -> 22 %、待機は 1 % 未満。
"use strict";

const fs = require("fs");
const { chromium } = require("playwright");

const [base, idleArg] = process.argv.slice(2);
const IDLE = Number(idleArg) || 20;
const SCROLLED = ["/", "/p/Owner/JP1", "/live?phase=pregame", "/tools", "/help"];
const LEFT_ALONE = ["/live?phase=menus", "/live?phase=queue", "/live?phase=pregame", "/live?phase=ingame", "/"];

// このプロセスから下の全プロセスの CPU 時間（1/100 秒）。
function busy() {
  const parent = {};
  for (const pid of fs.readdirSync("/proc").filter((name) => /^\d+$/.test(name))) {
    try {
      parent[pid] = fs.readFileSync(`/proc/${pid}/stat`, "utf8").split(") ")[1].split(" ");
    } catch {
      // 終わったプロセス
    }
  }
  const ours = new Set([String(process.pid)]);
  for (let grew = true; grew;) {
    grew = false;
    for (const pid in parent) {
      if (!ours.has(pid) && ours.has(parent[pid][1])) {
        ours.add(pid);
        grew = true;
      }
    }
  }
  let ticks = 0;
  for (const pid of ours) if (parent[pid]) ticks += Number(parent[pid][11]) + Number(parent[pid][12]);
  return ticks;
}

async function measure(page, work) {
  const before = busy();
  const started = Date.now();
  await work();
  return (100 * (busy() - before)) / 100 / ((Date.now() - started) / 1000);
}

(async () => {
  const browser = await chromium.launch({ args: ["--disable-gpu", "--disable-features=ElasticOverscroll"] });
  const page = await browser.newPage({ viewport: { width: 1180, height: 860 } });
  for (const address of LEFT_ALONE) {
    await page.goto(base + address, { waitUntil: "load" });
    await page.waitForTimeout(2000);
    let asked = 0;
    const count = () => asked++;
    page.on("request", count);
    const share = await measure(page, () => page.waitForTimeout(IDLE * 1000));
    page.off("request", count);
    console.log(`idle   ${address.padEnd(22)} ${share.toFixed(2).padStart(6)} %  ${asked} requests in ${IDLE} s`);
  }
  await page.mouse.move(500, 400);
  for (const address of SCROLLED) {
    let total = 0;
    for (let turn = 0; turn < 2; turn++) {
      await page.goto(base + address, { waitUntil: "load" });
      await page.waitForTimeout(1500);
      total += await measure(page, async () => {
        for (let step = 0; step < 80; step++) {
          await page.mouse.wheel(0, step % 40 < 20 ? 120 : -120);
          await page.waitForTimeout(50);
        }
      });
    }
    console.log(`scroll ${address.padEnd(22)} ${(total / 2).toFixed(2).padStart(6)} %`);
  }
  await browser.close();
})();
