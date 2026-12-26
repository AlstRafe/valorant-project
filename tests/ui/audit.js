// サイトのページの崩れを探す: 画面より広いもの、文字の重なり、切れた文字、折り返したヘッダーのタブとボタン、
// スマホで小さすぎるタップ領域、読み込めなかった絵、スクリプトや CSP のエラー、読み込めなかったと言うページ。
// スクリーンリーダーと目のために: 名前の無いリンクと入力欄、飛んでいる見出し、同じ id が 2 つ、
// 背景に対して薄すぎる文字（WCAG AA、薄くした親も数える）、紙の上に出した暗い画面向けの絵（白地に白い印）、
// 場所がわからないほど薄い入力欄やボタンの縁（WCAG 1.4.11）。全ページを全言語で、
// サイトが想定している幅で（docs/CONVENTIONS.md）。
//
//   node tests/ui/audit.js <base, e.g. http://127.0.0.1:5077> [--live] [--quick] [--desktop]
//
// --live: the real site (fewer pages at once, follows the leaderboard to a real player and match). Exit code 1
// when something is found, with one line per problem and where it shows.
// --desktop: only the pages the PC app has and the site has not, or shows differently (the server run with
// tests/ui/serve.py --desktop).
"use strict";

const { chromium } = require("playwright");

const [base, ...flags] = process.argv.slice(2);
const live = flags.includes("--live");
const quick = flags.includes("--quick");
const desktop = flags.includes("--desktop");
// --app: PC アプリのサーバー（serve.py --desktop）で、サイトと同じ全ページを（アプリのヘッダー、body.app の見た目で）。
const app = flags.includes("--app");
// --edge: Microsoft Edge（PC アプリのウィンドウ WebView2 と同じエンジン）を、アプリと同じくグラフィックカード無しで。
// Windows で動かせば文字も PC と同じ書体（Yu Gothic UI、Malgun Gothic、Microsoft JhengHei）。
const edge = flags.includes("--edge");
// --scale=1.5: Windows の表示スケール（125 %、150 %）。
const scale = Number((flags.find((flag) => flag.startsWith("--scale=")) || "=1").split("=")[1]);
// --motion: 動きを止めずに（アプリと同じ）、ページを下までスクロールしてから測る。動きが途中で止まって
// 薄いまま・ずれたままのものも探す。
const motion = flags.includes("--motion");
// --still: 開いたあとに自分で動くページだけを探す（jumps()）。
const still = flags.includes("--still");
const only = (flags.find((flag) => flag.startsWith("--widths=")) || "").split("=")[1];
// --pages=/p/,/weapons: アドレスにどれかを含むページだけ（直した所を手早く見る）。
const some = (flags.find((flag) => flag.startsWith("--pages=")) || "").slice("--pages=".length);
// PC アプリ専用のページ: フレンド、チェックアップ、設定と、そのリンク元。
const DESKTOP_PAGES = [
  "/friends",
  "/checkup",
  "/settings",
  "/help",
  "/changes",
  "/survey",
  "/",
  "/?client=closed",
  "/?update=1&playing=1",
];
const WIDTHS = only ? only.split(",").map(Number) : [360, 760, 1000, 1440];
const asked = (flags.find((flag) => flag.startsWith("--langs=")) || "").split("=")[1];
const LANGS = asked ? asked.split(",") : quick ? ["ja", "en-GB"] : ["ja", "ko", "en-GB", "zh-TW"];
const THEMES = live || quick ? ["light"] : ["light", "dark"];
// 各言語の訪問者をいつもの時計で（サーバーのページは訪問者自身の時計で時間を数える）。
const ZONES = { "ja": "Asia/Tokyo", "ko": "Asia/Seoul", "en-GB": "Europe/London", "zh-TW": "Asia/Taipei" };
const PAGES = [
  "/",
  "/leaderboard?full=1",
  "/status",
  "/crosshair?code=0;P;c;5;h;0;0l;4;0o;2;0a;1;1b;0",
  "/shop",
  "/tools",
  "/servers",
  "/ranks",
  "/queues?rank=14&rank=17",
  "/sensitivity?sens=0.35&dpi=800&new_dpi=1600",
  "/economy",
  "/economy?side=defend&r=WLLLWWLLLLLL&p=000101",
  "/agents",
  "/news",
  "/esports",
  "/esports?show=results",
  "/skins",
  "/skins?weapon=all&tier=ultra",
  "/agents/stats",
  "/maps",
  "/maps/7eaecc1b-4337-bbf6-6ab9-04b8f06b3319",
  "/weapons",
  "/weapons/9c82e19d-4575-0200-1a81-3eacf00cf872?vs=ec845bf4-4f79-ddda-a3da-0db3774b2794",
  "/weapons/29a0cfab-485b-f5d5-779a-b59f85e204a8",
  "/weapons/loadouts?a=9c82e19d-4575-0200-1a81-3eacf00cf872&b=ec845bf4-4f79-ddda-a3da-0db3774b2794",
  "/crosshair/gallery",
  "/compare",
  "/help",
  "/changes",
  "/survey",
  "/changes?only=app",
  "/search?q=Tester",
  "/search?q=Tester%20JP1",
  "/p/nobody-here/0000",
];
// テストの作りものの答え（tests/ui/serve.py）で: そのプレイヤー、試合、エージェント。
const MADE_UP = [
  "/p/Tester/JP1?full=1",
  "/p/Tester/JP1?span=all&full=1",
  "/p/Tester/JP1?span=all&page=4&full=1",
  "/p/Tester/JP1?span=act&full=1",
  "/compare?a=Tester%23JP1&b=Other%23KR1&span=act",
  "/p/Tester/JP1/seasons",
  "/p/Tester/JP1/analysis",
  "/m/ap/aaaaaaaa-0000-4000-8000-000000000001",
  "/m/ap/aaaaaaaa-0000-4000-8000-000000000001?me=Tester%23JP1",
  // デスマッチ（個人戦の順位）、チームデスマッチ、スカーミッシュ（tests/modes.py）
  "/m/ap/bbbbbbbb-0000-4000-8000-000000000002?me=Tester%23JP1",
  "/m/ap/bbbbbbbb-0000-4000-8000-000000000101?me=Tester%23JP1",
  "/m/ap/bbbbbbbb-0000-4000-8000-000000000201?me=Tester%23JP1",
  "/p/Tester/JP1?mode=deathmatch&full=1",
  "/p/Tester/JP1?mode=teamdeathmatch&full=1",
  "/agents/11111111-1111-4111-8111-111111111111",
  "/collection",
  "/settings",
  "/skins/aa000000-0000-4000-8000-000000000001",
  "/skins/aa000000-0000-4000-8000-000000000001?chroma=aa000000-0000-4000-8000-000000000022",
  "/shop/history",
  "/progress",
  "/live",
  "/live?phase=menus",
  "/live?phase=queue",
  "/live?phase=found",
  "/live?phase=pregame",
  "/live?phase=ingame",
  // 席のサブ垢の推定を押して開いた根拠（ポップオーバー）
  "/live?phase=ingame#smurf-open",
  "/collection?show=cards",
  "/collection?weapon=9c82e19d-4575-0200-1a81-3eacf00cf872&equip=ok",
  "/collection?show=titles",
  "/collection?show=sprays",
  "/collection?show=buddies",
  "/collection?show=flex",
  "/collection?show=sets",
  "/collection?weapon=29a0cfab-485b-f5d5-779a-b59f85e204a8",
  // 装備を Riot から読めなかった（tests/ui/serve.py: 作りものの PD にはロードアウトが無い）
  "/collection?weapon=9c82e19d-4575-0200-1a81-3eacf00cf872&loadout=none",
  "/compare?a=Tester%23JP1&b=Other%23KR1",
  "/leaderboard?q=RiotTop%23AP1&full=1",
  "/agents/stats?queue=competitive",
];
// ページを見る前に見つけたもの（本番のスキン動画）: 最後に問題に足す。
const early = [];

// ページの中で動く: 問題ごとに {kind, where, text}。
function inspect() {
  const width = document.documentElement.clientWidth;
  const found = [];
  const path = (el) => {
    const parts = [];
    for (let node = el; node && node !== document.body && parts.length < 4; node = node.parentElement) {
      let part = node.tagName.toLowerCase();
      if (node.id) part += "#" + node.id;
      else if (node.classList.length) part += "." + [...node.classList].slice(0, 2).join(".");
      parts.unshift(part);
    }
    return parts.join(" > ");
  };
  const words = (el) =>
    (el.innerText || el.getAttribute("aria-label") || el.alt || "").trim().replace(/\s+/g, " ").slice(0, 40);
  const styles = new Map();
  const css = (el) => {
    if (!styles.has(el)) styles.set(el, getComputedStyle(el));
    return styles.get(el);
  };
  const shown = (el) => {
    const style = css(el);
    const box = el.getBoundingClientRect();
    return style.visibility !== "hidden" && style.display !== "none" && box.width > 0 && box.height > 0;
  };
  // 祖先がスクロールかクリップしているか（または固定バーの中か）と、fixed か sticky か: 要素ごとに、
  // 親の答えと自分のスタイルから求めて持つ。
  const kept = new Map();
  const up = (el) => {
    const whole = { left: -Infinity, top: -Infinity, right: Infinity, bottom: Infinity };
    if (!el || el === document.documentElement || el === document.body)
      return { clips: false, fixed: false, box: whole };
    if (!kept.has(el)) {
      const parent = up(el.parentElement);
      const style = css(el);
      const pinned = style.position === "fixed" || style.position === "sticky";
      let box = parent.box;
      // clip-path: inset(…) も同じように切る（.bits の行頭に来た「·」）。
      const inset = /^inset\(([^)]*)\)/.exec(style.clipPath);
      if (inset || style.overflowX !== "visible" || style.overflowY !== "visible") {
        const own = el.getBoundingClientRect();
        const [top, right = top, bottom = top, left = right] = inset ? inset[1].split(" ").map(parseFloat) : [0];
        box = {
          left: Math.max(box.left, own.left + left),
          top: Math.max(box.top, own.top + top),
          right: Math.min(box.right, own.right - right),
          bottom: Math.min(box.bottom, own.bottom - bottom),
        };
      }
      kept.set(el, {
        clips: parent.clips || style.overflowX !== "visible" || pinned,
        fixed: parent.fixed || pinned,
        box, // 祖先が見せてくれるページの部分
      });
    }
    return kept.get(el);
  };
  // 要素の見える部分（祖先がクリップする部分は除く）。
  // 2 行にまたがるインライン要素は 1 行に 1 つの箱: 全体の箱だと次の言葉を覆ってしまう。
  // インライン要素の上下の余白は、押せる範囲を広げるだけで文字を動かさないので数えない。
  const seen = (el) => {
    const room = up(el.parentElement).box;
    const style = css(el);
    const inline = style.display === "inline";
    const [above, below] = inline ? [style.paddingTop, style.paddingBottom].map(parseFloat) : [0, 0];
    const parts = inline ? [...el.getClientRects()] : [el.getBoundingClientRect()];
    return parts.map((box) => ({
      left: Math.max(box.left, room.left),
      top: Math.max(box.top + above, room.top),
      right: Math.min(box.right, room.right),
      bottom: Math.min(box.bottom - below, room.bottom),
    }));
  };
  const clipped = (el) => up(el.parentElement).clips;
  const fixed = (el) => up(el).fixed;
  // 閉じた <details> の中（その details 自身の summary 以外）: 箱はあるが画面には無い。
  // 閉じた details の中の、さらに内側の details の summary も見えない（設定の「アカウントを追加」の中の「詳しく」）。
  const folded = (el) => {
    for (let details = el.closest("details:not([open])"); details;) {
      const summary = el.closest("summary");
      if (!summary || !details.contains(summary) || summary.parentElement !== details) return true;
      details = details.parentElement && details.parentElement.closest("details:not([open])");
    }
    return false;
  };
  const own = (el) => [...el.childNodes].some((node) => node.nodeType === 3 && node.textContent.trim());
  const all = [...document.body.querySelectorAll("*")].filter(
    (el) => !el.closest("svg, script, style, template, noscript, [hidden], .sr") && !folded(el) && shown(el),
  );

  if (document.documentElement.scrollWidth > width + 1) {
    found.push({
      kind: "page wider than the screen",
      where: "html",
      text: `${document.documentElement.scrollWidth}px > ${width}px`,
    });
  }
  for (const el of all) {
    const box = el.getBoundingClientRect();
    if ((box.right > width + 1 || box.left < -1) && !clipped(el)) {
      const parent = el.parentElement.getBoundingClientRect();
      if (!(parent.right > width + 1 || parent.left < -1))
        found.push({ kind: "sticks out of the screen", where: path(el), text: words(el) });
    }
    const style = css(el);
    if (own(el) && style.textOverflow !== "ellipsis" && el.tagName !== "TEXTAREA" && el.tagName !== "INPUT") {
      const cutX = style.overflowX !== "visible" && el.scrollWidth > el.clientWidth + 1;
      const cutY =
        style.overflowY !== "visible" && el.scrollHeight > el.clientHeight + 2 && !/auto|scroll/.test(style.overflowY);
      const tiny = el.clientWidth <= 1 || el.clientHeight <= 1; // スクリーンリーダー専用の言葉
      if (((cutX && !/auto|scroll/.test(style.overflowX)) || cutY) && !tiny)
        found.push({ kind: "text cut off", where: path(el), text: words(el) });
    }
  }
  // 文字の上の文字（ページの上の固定タブバーは意図したものなので除く）。
  const texts = all
    .filter((el) => own(el) && !fixed(el))
    .flatMap((el) => seen(el).map((box) => ({ el, box })))
    .filter(({ box }) => box.right - box.left > 1 && box.bottom - box.top > 1)
    .sort((a, b) => a.box.top - b.box.top);
  for (let i = 0; i < texts.length; i++) {
    const a = texts[i];
    for (let j = i + 1; j < texts.length && texts[j].box.top < a.box.bottom - 3; j++) {
      const b = texts[j];
      if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
      const x = Math.min(a.box.right, b.box.right) - Math.max(a.box.left, b.box.left);
      const y = Math.min(a.box.bottom, b.box.bottom) - Math.max(a.box.top, b.box.top);
      if (x > 3 && y > 3) {
        found.push({
          kind: "text over text",
          where: path(a.el) + "  ×  " + path(b.el),
          text: words(a.el) + " / " + words(b.el),
        });
      }
    }
  }
  // 折り返した 1 行もの: ヘッダー、タブ、ボタン、チップ。
  // 行は文字のある位置で数える（行に合わせて高くなったボタンは折り返しではない）。
  const lines = (el) => {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const boxes = [];
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.textContent.trim() || !shown(node.parentElement)) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      boxes.push(...[...range.getClientRects()].filter((box) => box.width > 1 && box.height > 1));
    }
    boxes.sort((a, b) => a.top - b.top);
    let count = 0;
    let bottom = -Infinity;
    for (const box of boxes) {
      if (box.top >= bottom - 2) count++;
      bottom = Math.max(bottom, box.bottom);
    }
    return count;
  };
  for (const el of document.querySelectorAll(
    "header a, header summary, header button, nav.modes a, .tabbar a, button, .button, .badge, thead th",
  )) {
    if (!shown(el) || el.closest("[hidden]") || folded(el)) continue;
    // 縦に積むボタン（エージェント選択のカード: 絵・名前・勝率）は、積んだ一つ一つが 1 行かを見る
    const look = getComputedStyle(el);
    const stacked = look.display === "grid" || (look.display === "flex" && look.flexDirection === "column");
    const parts = stacked ? [...el.children] : [el];
    if (Math.max(0, ...parts.map(lines)) > 1)
      found.push({ kind: "wraps onto two lines", where: path(el), text: words(el) });
  }
  if (width <= 760) {
    for (const el of document.querySelectorAll(
      "button, .button, select, input:not([type=hidden]), summary, nav a, .tabbar a",
    )) {
      if (!shown(el) || el.closest("[hidden]") || folded(el)) continue;
      // チェックボックスやラジオボタンはラベルでも押せる（WCAG: ラベルもターゲットの一部）
      const target = (el.matches("input[type=radio], input[type=checkbox]") && el.closest("label")) || el;
      const box = target.getBoundingClientRect();
      if (box.width < 24 || box.height < 24)
        found.push({
          kind: "too small to tap",
          where: path(el),
          text: `${Math.round(box.width)}×${Math.round(box.height)} ${words(el)}`,
        });
    }
  }
  // スクリーンリーダーとキーボード用: 名前、ラベル、見出し、id。
  const named = (el) =>
    Boolean(
      (el.textContent || "").trim() ||
      el.getAttribute("aria-label") ||
      el.getAttribute("title") ||
      el.querySelector("img[alt]:not([alt='']), svg title"),
    );
  for (const el of document.querySelectorAll("a[href], button")) {
    if (!el.closest("[hidden]") && !named(el)) found.push({ kind: "link or button without a name", where: path(el) });
  }
  for (const el of document.querySelectorAll("input:not([type=hidden]):not([type=submit]), select, textarea")) {
    const labelled =
      el.closest("label") ||
      el.getAttribute("aria-label") ||
      el.getAttribute("aria-labelledby") ||
      (el.id && document.querySelector(`label[for="${el.id}"]`));
    if (!labelled) found.push({ kind: "field without a label", where: path(el) });
    if (/^(checkbox|radio|range|file|color)$/.test(el.type) || !matchMedia("(pointer: coarse)").matches) continue;
    const size = parseFloat(css(el).fontSize);
    if (size < 16) found.push({ kind: "field that makes an iPhone zoom in", where: path(el), text: `${size}px` });
  }
  // 横に動く並びの中で、いま選んであるものが画面の外にある
  for (const el of document.querySelectorAll("[aria-current]")) {
    const row = el.parentElement;
    if (row.scrollWidth <= row.clientWidth + 1 || !/auto|scroll/.test(css(row).overflowX)) continue;
    const [box, room] = [el.getBoundingClientRect(), row.getBoundingClientRect()];
    if (Math.min(box.right, room.right) - Math.max(box.left, room.left) < box.width * 0.6)
      found.push({ kind: "chosen item out of sight", where: path(el), text: words(el) });
  }
  for (const img of document.querySelectorAll("img:not([alt])"))
    found.push({ kind: "picture without alt", where: path(img) });
  // 日付だけの <time>（リリースノートの日）に、app.js が時刻を付けていないか
  for (const time of document.querySelectorAll("time[datetime]"))
    if (!time.getAttribute("datetime").includes("T") && /\d:\d\d/.test(time.textContent))
      found.push({ kind: "a day shown with a time", where: path(time), text: words(time) });
  const ids = new Map();
  for (const el of document.querySelectorAll("[id]")) ids.set(el.id, (ids.get(el.id) || 0) + 1);
  for (const [id, count] of ids)
    if (count > 1) found.push({ kind: "same id twice", where: "#" + id, text: `${count}×` });
  const headings = [...document.querySelectorAll("main h1, main h2, main h3, main h4")].filter(
    (el) => !el.closest("[hidden]"),
  );
  if (headings.filter((el) => el.tagName === "H1").length !== 1)
    found.push({
      kind: "not one h1",
      where: "main",
      text: String(headings.filter((el) => el.tagName === "H1").length),
    });
  for (let i = 1; i < headings.length; i++) {
    if (+headings[i].tagName[1] > +headings[i - 1].tagName[1] + 1)
      found.push({ kind: "heading skips a level", where: path(headings[i]), text: words(headings[i]) });
  }
  // 後ろのものに対して薄すぎて読めない文字（WCAG AA: 4.5、大きい文字は 3）。
  const canvas = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  const colors = new Map();
  const rgba = (value) => {
    if (!colors.has(value)) {
      canvas.clearRect(0, 0, 1, 1);
      canvas.fillStyle = "#000";
      canvas.fillStyle = value;
      canvas.fillRect(0, 0, 1, 1);
      const [r, g, b, a] = canvas.getImageData(0, 0, 1, 1).data;
      colors.set(value, [r, g, b, a / 255]);
    }
    return colors.get(value);
  };
  const over = (top, under) => top.slice(0, 3).map((part, i) => part * top[3] + under[i] * (1 - top[3]));
  const behind = (el) => {
    const layers = [];
    for (let node = el; node; node = node.parentElement) {
      const style = css(node);
      if (style.backgroundImage !== "none") return null; // 絵かグラデーション: わからない
      const color = rgba(style.backgroundColor);
      if (color[3] > 0) layers.push(color);
      if (color[3] >= 1) break;
    }
    let under = [255, 255, 255];
    for (const layer of layers.reverse()) under = over(layer, under);
    return under;
  };
  const light = (rgb) => {
    const [r, g, b] = rgb.map((part) => {
      const c = part / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  // 自分と親の opacity を通して要素がどれだけ見えるか
  const faded = (el) => {
    let shown = 1;
    for (let node = el; node; node = node.parentElement) shown *= +css(node).opacity;
    return shown;
  };
  for (const el of all) {
    if (!own(el) || el.closest("[aria-disabled=true], :disabled")) continue;
    const style = css(el);
    const back = behind(el);
    if (!back) continue;
    const color = rgba(style.color);
    const ink = over([color[0], color[1], color[2], color[3] * faded(el)], back);
    const [high, low] = [light(ink), light(back)].sort((a, b) => b - a);
    const ratio = (high + 0.05) / (low + 0.05);
    const size = parseFloat(style.fontSize);
    const large = size >= 24 || (size >= 18.6 && +style.fontWeight >= 700);
    if (ratio < (large ? 3 : 4.5))
      found.push({ kind: "text too faint", where: path(el), text: `${ratio.toFixed(2)} ${words(el)}` });
  }
  // 後ろのものに対する印やアイコン（透ける部分のある絵）: 描かれたピクセルの平均色を CSS の filter を通して。
  // 写真とカードは自分の背景を持つので測らない。
  const sample = document.createElement("canvas");
  sample.width = sample.height = 24;
  const draw = sample.getContext("2d", { willReadFrequently: true });
  for (const img of document.images) {
    if (!img.complete || !img.naturalWidth || !shown(img) || img.closest("[hidden], .sr") || folded(img)) continue;
    const box = img.getBoundingClientRect();
    if (box.width < 10 || box.height < 10) continue;
    const back = behind(img);
    if (!back) continue;
    const filter = css(img).filter;
    draw.clearRect(0, 0, 24, 24);
    draw.filter = filter && filter !== "none" ? filter : "none";
    let data;
    try {
      draw.drawImage(img, 0, 0, 24, 24);
      data = draw.getImageData(0, 0, 24, 24).data;
    } catch {
      continue; // ほかのサイトの絵: 読めない
    }
    draw.filter = "none";
    let solid = 0;
    const sum = [0, 0, 0];
    for (let i = 0; i < data.length; i += 4) {
      if (data[i + 3] < 128) continue;
      solid++;
      for (let c = 0; c < 3; c++) sum[c] += data[i + c];
    }
    if (!solid || solid / (data.length / 4) > 0.92) continue;
    const ink = over([...sum.map((part) => part / solid), faded(img)], back);
    const [high, low] = [light(ink), light(back)].sort((a, b) => b - a);
    const ratio = (high + 0.05) / (low + 0.05);
    if (ratio < 2)
      found.push({
        kind: "picture too faint",
        where: path(img),
        text: `${ratio.toFixed(2)} ${(img.alt || img.getAttribute("src") || "").slice(-40)}`,
      });
  }
  // 入力欄・セレクト・枠付きボタンの場所: 縁か塗りがページから浮いて見えないといけない。
  for (const el of document.querySelectorAll(
    "input:not([type=hidden], [type=radio], [type=checkbox], [type=range], [type=color]), select, textarea, button, .button, nav.modes a",
  )) {
    if (!shown(el) || el.closest("[hidden]") || folded(el)) continue;
    const style = css(el);
    const field = el.matches("input, select, textarea");
    const edged = parseFloat(style.borderTopWidth) > 0 && rgba(style.borderTopColor)[3] > 0;
    if (!field && !edged) continue; // 押す文字やアイコン: その色は上で測っている
    const back = behind(el.parentElement);
    if (!back) continue;
    const fill = over(rgba(style.backgroundColor), back);
    const edge = edged ? over(rgba(style.borderTopColor), back) : fill;
    const stands = (rgb) => {
      const [high, low] = [light(rgb), light(back)].sort((a, b) => b - a);
      return (high + 0.05) / (low + 0.05);
    };
    const ratio = Math.max(stands(fill), stands(edge));
    if (ratio < 2) found.push({ kind: "edge too faint", where: path(el), text: `${ratio.toFixed(2)} ${words(el)}` });
  }
  for (const img of document.images) {
    if (img.complete && img.naturalWidth === 0 && img.getAttribute("src"))
      found.push({ kind: "picture did not load", where: path(img), text: img.getAttribute("src").slice(-60) });
  }
  const meets = (a, b) => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
  // ヘッダーの中身（ロゴ、タブ、ボタン）が互いに重なる（広いウィンドウの /live でタブにボタンが重なった）
  const bar = document.querySelector(".top .bar");
  if (bar) {
    const parts = [...bar.querySelectorAll(":scope > *, :scope > .tabs > *")].filter(
      (el) => !el.matches(".tabs") && shown(el) && css(el).position !== "fixed",
    );
    for (let i = 0; i < parts.length; i++)
      for (let j = i + 1; j < parts.length; j++)
        if (!parts[i].contains(parts[j]) && meets(parts[i].getBoundingClientRect(), parts[j].getBoundingClientRect()))
          found.push({ kind: "header items overlap", where: path(parts[i]), text: words(parts[j]) });
  }
  // 本文の列がウィンドウより不自然に細い（body の幅と --pad の計り方がずれた: 中身が細い列に押し込まれる）
  const main = document.querySelector("main");
  if (main) {
    const style = css(main);
    const inner = main.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    if (inner < Math.min(width - 6 * rem, 65 * rem) - 2)
      found.push({ kind: "page column squeezed", where: "main", text: `${Math.round(inner)}px of ${width}px` });
  }
  // /live の席: 名前と文の列が狭すぎない、ランクと重ならない、席が列からはみ出さない
  for (const seat of document.querySelectorAll(".seat")) {
    if (!shown(seat)) continue;
    const text = seat.querySelector(".seat-text");
    const ranks = seat.querySelector(".seat-ranks");
    const box = seat.getBoundingClientRect();
    const list = seat.parentElement.getBoundingClientRect();
    if (box.right > list.right + 1 || box.left < list.left - 1)
      found.push({ kind: "seat wider than its column", where: path(seat), text: words(seat) });
    if (text && text.getBoundingClientRect().width < 10 * parseFloat(css(seat).fontSize))
      found.push({ kind: "seat text squeezed", where: path(text), text: words(text) });
    if (text && ranks && shown(ranks) && meets(text.getBoundingClientRect(), ranks.getBoundingClientRect()))
      found.push({ kind: "seat ranks over the name", where: path(ranks), text: words(text) });
  }
  return found;
}

// 押せるものの上に、別のものが重なっていないか。見た目ではわからない: 絵の透明なところが「検索」の右端に、
// 題の字の余白が「← ツール」の下半分に重なり、押すと別のページへ行くか、何も起きなかった（2026-12-24）。
// 1 つにつき 9 か所で、そこを押すと当たるものを見る。同じ形のもの（一覧の 1,400 本のスキン）は 12 個まで。
function covered() {
  const found = [];
  const name = (el) => el.tagName.toLowerCase() + (el.id ? "#" + el.id : el.classList[0] ? "." + el.classList[0] : "");
  const pinned = (el) => {
    for (let node = el; node; node = node.parentElement)
      if (/fixed|sticky/.test(getComputedStyle(node).position)) return true;
    return false;
  };
  const start = scrollY;
  const alike = new Map();
  for (const el of document.querySelectorAll("a[href], button:enabled, input:enabled, select:enabled, summary")) {
    if (el.type === "hidden" || !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
    const shape = `${name(el.parentElement.parentElement)} ${name(el.parentElement)} ${name(el)}`;
    alike.set(shape, (alike.get(shape) || 0) + 1);
    if (alike.get(shape) > 12) continue;
    el.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
    const box = getComputedStyle(el).display === "inline" ? el.getClientRects()[0] : el.getBoundingClientRect();
    if (!box || box.width < 4 || box.height < 4) continue;
    let bad = 0;
    let over = null;
    for (const x of [0.08, 0.5, 0.92])
      for (const y of [0.2, 0.5, 0.8]) {
        const hit = document.elementFromPoint(box.left + box.width * x, box.top + box.height * y);
        if (!hit || hit.contains(el) || el.contains(hit) || pinned(hit)) continue;
        if (el.labels && [...el.labels].some((label) => label.contains(hit))) continue;
        bad++;
        over = hit;
      }
    if (bad > 1)
      found.push({
        kind: "something else over a control",
        where: `${name(el)} under ${name(over)}`,
        text: (el.innerText || el.getAttribute("aria-label") || el.name || "").trim().slice(0, 40),
      });
  }
  scrollTo({ top: start, behavior: "instant" });
  return found;
}

// --motion: ページを下までスクロールして戻り、動きが終わるのを待つ。そのあと、画面に入ったのに
// 最後まで動いていない（止まった・途中の）動きの要素。アプリでは入ったときに一度だけ再生する（app.js の reveal()）。
async function stuckMotion() {
  const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
  const end = document.documentElement.scrollHeight;
  for (let y = 0; y <= end; y += Math.max(200, innerHeight / 2)) {
    scrollTo(0, y);
    await sleep(80);
  }
  scrollTo(0, end);
  await sleep(1800);
  const found = new Set();
  for (const running of document.getAnimations()) {
    const target = running.effect && running.effect.target;
    if (!target || !target.isConnected || running.effect.getComputedTiming().iterations === Infinity) continue;
    const box = target.getBoundingClientRect();
    if (!box.width || !box.height || getComputedStyle(target).visibility === "hidden") continue;
    if (box.top > innerHeight) continue; // まだ画面に入っていない（ページの最後より下）
    const progress = running.effect.getComputedTiming().progress;
    const scrolled = running.timeline && !(running.timeline instanceof DocumentTimeline);
    if (
      running.playState === "paused" ||
      (!scrolled && running.playState === "running") ||
      (scrolled && progress !== null && progress < 0.99 && box.bottom > 0 && box.bottom < innerHeight * 0.7)
    ) {
      let name = target.tagName.toLowerCase();
      if (target.classList.length) name += "." + [...target.classList].slice(0, 2).join(".");
      found.add(`${name}${running.effect.pseudoElement || ""} ${running.animationName || ""} ${running.playState}`);
    }
  }
  scrollTo(0, 0);
  await sleep(1800);
  return [...found];
}

async function main() {
  const browser = await chromium.launch(edge ? { channel: "msedge", args: ["--disable-gpu"] } : {});
  const problems = new Map(); // "kind | page | where" -> {text, seen: "lang width theme" の Set}
  const add = (kind, page, where, text, at) => {
    const key = `${kind} | ${page} | ${where}`;
    if (!problems.has(key)) {
      problems.set(key, { text, seen: new Set() });
      // すぐにも出す: 途中で切られた実行（時間制限）でも見つけたものを伝える
      console.log(`found: ${key}${text ? "  “" + text + "”" : ""}  (${at})`);
    }
    problems.get(key).seen.add(at);
  };
  let pages = app ? PAGES.concat(MADE_UP) : desktop ? DESKTOP_PAGES : live ? PAGES : PAGES.concat(MADE_UP);
  if (some) pages = pages.filter((path) => some.split(",").some((part) => path.includes(part)));
  if (still) pages = STILL;
  for (const theme of still ? [] : THEMES) {
    for (const lang of LANGS) {
      for (const width of WIDTHS) {
        const context = await browser.newContext({
          viewport: { width, height: 800 },
          hasTouch: width < 760 && !app && !desktop, // スマホの幅は指で使う画面として見る
          colorScheme: theme,
          // 動き終わった見た目を測る（開いたときの本文のフェードの途中だと文字が薄く見える）
          reducedMotion: motion ? "no-preference" : "reduce",
          deviceScaleFactor: scale,
          locale: lang,
          timezoneId: ZONES[lang],
        });
        await context.addCookies([{ name: "lang", value: lang, url: base }]);
        const page = await context.newPage();
        const errors = [];
        page.on("console", (message) => message.type() === "error" && errors.push(message.text().slice(0, 120)));
        page.on("pageerror", (error) => errors.push(String(error).slice(0, 120)));
        page.on(
          "response",
          (answer) =>
            answer.status() >= 400 && errors.push(`${answer.status()} ${answer.url().replace(base, "").slice(0, 90)}`),
        );
        if (live && pages === PAGES) pages = PAGES.concat(await follow(page));
        process.stderr.write(`${theme} ${lang} ${width}px\n`);
        for (const where of pages) {
          errors.length = 0;
          // PC アプリのページは Riot Client の次のイベントを待つ（/live/next は 25 秒開いたまま）
          // : ネットが静かになるのを待たず、読み込んだら見る
          await page
            .goto(base + where, { waitUntil: desktop || app ? "load" : "networkidle", timeout: 60000 })
            .catch((error) => errors.push(String(error).slice(0, 120)));
          await page.waitForTimeout(desktop || app ? 700 : live ? 400 : 200);
          if (motion) {
            const stuck = await page.evaluate(stuckMotion).catch((error) => [String(error).slice(0, 120)]);
            for (const item of stuck) add("motion stuck", where, item, "", `${lang} ${width} ${theme}`);
          }
          if (where.endsWith("#smurf-open"))
            await page
              .click("button.smurf", { timeout: 5000 })
              .catch((error) => errors.push(String(error).slice(0, 120)));
          // 遅い本番では読み込みが 60 秒を過ぎてから次の文書に移ることがある: 移り終わるのを待ってもう一度だけ見る
          const found = await page.evaluate(inspect).catch(async (error) => {
            await page.waitForLoadState("load", { timeout: 30000 }).catch(() => {});
            return page.evaluate(inspect).catch(() => {
              errors.push(String(error).split("\n")[0].slice(0, 120));
              return [];
            });
          });
          found.push(...(await page.evaluate(covered).catch(() => [])));
          for (const item of found) add(item.kind, where, item.where, item.text, `${lang} ${width} ${theme}`);
          // 動くはずなのに動かないと言うページ（そう言ってよいのは作りものの誰もいないページ、タグ無しの検索、
          // ロードアウトの無いコレクションだけ）
          const failed = await page
            .$eval(".problem, main [role=alert]", (el) => el.innerText.trim().slice(0, 60))
            .catch(() => "");
          const meant =
            where.startsWith("/p/nobody-here/") || where.startsWith("/search?") || where.includes("loadout=none");
          if (failed && !meant) add("page shows an error", where, "", failed, `${lang} ${width} ${theme}`);
          for (const error of errors) {
            // 誰もいないページはわざと 404 を返す（ブラウザーもコンソールでそう言う）
            if (where.startsWith("/p/nobody-here/") && error.includes("404")) continue;
            if (where.startsWith("/search?") && error.includes("400")) continue; // タグ無しの検索も
            add("error", where, error, "", `${lang} ${width} ${theme}`);
          }
        }
        await context.close();
      }
    }
  }
  if (!live && !desktop && !app) {
    if (!still) await livePage(browser);
    await jumps(browser);
    await clocks(browser);
  }
  await browser.close();
  for (const [kind, where, what, text] of early) add(kind, where, what, text, "once");
  console.log("\n--- all problems, and everywhere they show ---");
  for (const [key, { text, seen }] of [...problems].sort()) {
    const at = [...seen];
    console.log(
      `${key}${text ? "  “" + text + "”" : ""}\n    at ${at.length > 6 ? at.slice(0, 6).join(", ") + ` … (${at.length})` : at.join(", ")}`,
    );
  }
  console.log(`${problems.size} problem(s) on ${pages.length} pages`);
  process.exitCode = problems.size ? 1 : 0;
}

// /live はページを再読み込みせずに数秒ごとに読み直し、ボタンも送る（持ち主は毎回エージェントの中の位置を見失っていた）
// : タイマーとピックの間もページは同じ文書のまま、エージェントの絵は同じ要素のままで、
// 確認のたびに作り直して取り直さない（持ち主にはまた読み込むのが見えていた）。
async function livePage(browser) {
  const page = await browser.newPage({ viewport: { width: 390, height: 800 }, reducedMotion: "reduce" });
  await page.goto(base + "/live?phase=pregame", { waitUntil: "networkidle", timeout: 60000 });
  let loads = 0; // 開いたあとの読み直し（Firefox は、開く前の空のページの load も言うので、ここから数える）
  page.on("load", () => loads++);
  const timer = () => page.$eval(".live-head", (head) => head.textContent).catch(() => "");
  const before = await timer();
  await page.evaluate(() => {
    window.auditMark = true;
    document.querySelectorAll(".pick-grid img, .seats img").forEach((img) => (img.auditKept = true));
  });
  let pictures = 0;
  const counting = (request) => request.url().includes("/media/") && pictures++;
  page.on("request", counting);
  await page.waitForTimeout(6500); // タイマー: エージェント選択では 2 秒ごと。作りもののタイマーは減っていく
  page.off("request", counting);
  const looked = (await timer()) !== before; // 作りもののタイマーが動いた: ページを読み直して差し込んだ
  const remade = await page.evaluate(
    () => [...document.querySelectorAll(".pick-grid img, .seats img")].filter((img) => !img.auditKept).length,
  );
  if (!looked) early.push(["/live not updated", "/live?phase=pregame", "", before]);
  if (remade || pictures)
    early.push(["pictures made again", "/live?phase=pregame", "", `${remade} remade, ${pictures} fetched`]);
  // 作りもののゲームのエージェント 1 つは味方のもの: それでも押す（作りものの Riot は受け付ける）
  const sent = page
    .waitForResponse((answer) => answer.url().includes("/live/act"), { timeout: 15000 })
    .then(() => true)
    .catch(() => false);
  const pressed = await page.evaluate(() => {
    const button = document.querySelector(".pick-grid button.pick");
    if (!button) return false;
    button.disabled = false;
    button.form.requestSubmit(button);
    return true;
  });
  if (!pressed) early.push(["no agent to pick", "/live?phase=pregame", "", ""]);
  else if (!(await sent)) early.push(["pick not sent", "/live?phase=pregame", "", ""]);
  await page.waitForTimeout(1500);
  const kept = await page
    .evaluate(() => window.auditMark === true && performance.getEntriesByType("navigation")[0].type !== "reload")
    .catch(() => false);
  if (!kept || loads) early.push(["page reloads", "/live?phase=pregame", "", `${loads} more loads`]);
  else if (!(await page.locator(".verdict").count()))
    early.push(["no note after a pick", "/live?phase=pregame", "", ""]);
  // 席のサブ垢の根拠: 開いたまま読み直しが来ても閉じない（見ている間に消えない）
  const open = () => page.evaluate(() => Boolean(document.querySelector(".smurf-pop:popover-open")));
  await page.click("button.smurf", { timeout: 5000 }).catch(() => {});
  if (!(await open())) early.push(["smurf reasons do not open", "/live?phase=pregame", "", ""]);
  else {
    await page.waitForTimeout(4500); // 2 秒ごとの読み直しが 2 回
    if (!(await open())) early.push(["smurf reasons closed by a refresh", "/live?phase=pregame", "", ""]);
  }
  await page.close();
}

// 開いたあとに自分で動くページ（layout shift）: 初めての訪問者には、スクリプトと、それが頼む部分が、最初の画面より
// 1 秒ほど遅れて届く。手元では速すぎて動きが見えないので、わざと遅らせて測る。遅れて出るものは、最初からページに
// 置くか、場所を取っておく（2026-12-25: ランキングでフッターが画面の下まで跳んでいた）。
const STILL = [
  "/",
  "/leaderboard?region=",
  "/esports",
  "/sensitivity",
  "/survey",
  "/status",
  "/servers",
  "/ranks",
  "/crosshair",
  "/economy",
  "/p/Tester/JP1",
  "/", // もう一度: 最近見たプレイヤーが入っている（people.js）
];
const MOVED = 0.02; // 画面の高さの 2 % ほど
async function jumps(browser) {
  // トップページの障害のお知らせ: サーバーが 1 度読めば、次の訪問者からは最初から入っている（home.notice）
  await (await browser.newContext()).request.get(base + "/status/notice").catch(() => {});
  for (const [width, height] of [
    [390, 740],
    [1366, 860],
  ]) {
    const context = await browser.newContext({ viewport: { width, height }, locale: "ja", timezoneId: ZONES.ja });
    // 訪問者として（serve.py）: 持ち主の新しい端末には、VM にある一覧があとから届く
    await context.addCookies(
      ["lang=ja", "visitor=1"].map((one) => one.split("=")).map(([name, value]) => ({ name, value, url: base })),
    );
    await context.addInitScript(() => {
      window.auditMoved = [];
      if (!PerformanceObserver.supportedEntryTypes.includes("layout-shift")) return; // Chromium だけにある
      new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          const node = entry.sources[0] && entry.sources[0].node;
          const el = node && (node.nodeType === 1 ? node : node.parentElement);
          const name = el ? el.tagName.toLowerCase() + [...el.classList].map((item) => "." + item).join("") : "?";
          window.auditMoved.push([entry.value, name]);
        }
      }).observe({ type: "layout-shift", buffered: true });
    });
    const page = await context.newPage();
    await page.route(/./, async (route) => {
      if (["script", "fetch", "xhr"].includes(route.request().resourceType()))
        await new Promise((go) => setTimeout(go, 600));
      await route.continue().catch(() => {}); // ページが移ったあとに届いた
    });
    for (const where of STILL) {
      // まだ誰も開いていない地域のランキング: 一覧はあとから届く
      const at = where.endsWith("=") ? where + (width < 760 ? "eu" : "na") : where;
      await page.goto(base + at, { waitUntil: "load", timeout: 60000 });
      await page.waitForTimeout(1600);
      const moved = await page.evaluate(() => window.auditMoved);
      const sum = moved.reduce((all, [value]) => all + value, 0);
      if (sum <= MOVED) continue;
      const [, most] = moved.sort((a, b) => b[0] - a[0])[0];
      early.push(["jumps while loading", at, most, `${sum.toFixed(3)} at ${width}px`]);
    }
    await context.close();
  }
}

// 時刻はサーバーが言語の国の時計で書き、スクリプト（app.js の times）は訪問者の時計が違うときだけ書き直す。その国にいる人には、
// 開いたあとも同じ文字のまま（2026-12-25: 韓国語と中国語で「23:00」が「오후 11:00」に替わり、去年の試合から年が消えていた）。
async function clocks(browser) {
  for (const lang of LANGS) {
    const seen = {}; // 「ページ 時刻」-> サーバーが書いた文字
    for (const javaScriptEnabled of [false, true]) {
      const context = await browser.newContext({ locale: lang, timezoneId: ZONES[lang], javaScriptEnabled });
      await context.addCookies(
        [`lang=${lang}`, "visitor=1"].map((one) => one.split("=")).map(([name, value]) => ({ name, value, url: base })),
      );
      const page = await context.newPage();
      for (const where of ["/", "/esports", "/news", "/m/ap/aaaaaaaa-0000-4000-8000-000000000001"]) {
        await page.goto(base + where, { waitUntil: "load", timeout: 60000 });
        const texts = await page.$$eval('time[datetime*="T"]', (all) =>
          all.map((el) => [el.getAttribute("datetime"), el.textContent.replace(/\s+/g, " ").trim()]),
        );
        for (const [moment, text] of texts) {
          const key = `${where} ${moment}`;
          if (!javaScriptEnabled) seen[key] = text;
          else if (seen[key] && seen[key] !== text)
            early.push(["time rewritten", where, "", `${lang}: ${seen[key]} → ${text}`]);
        }
      }
      await context.close();
    }
  }
  // cookie を断るブラウザーで、時計の違う国から: 時計を cookie に入れて読み直すページ（app.js の zone）が、cookie が
  // 残らないのに読み直し続けていた（2026-12-25: /servers が 1 秒に 200 回）
  const context = await browser.newContext({ locale: "ja", timezoneId: "Europe/Paris" });
  await context.addInitScript(() => Object.defineProperty(document, "cookie", { get: () => "", set: () => {} }));
  const page = await context.newPage();
  // 「load」ではなく、ページを取りに行った回数を数える: Firefox は開く前の空のページの load も言い、読み直しが速いと
  // load まで届かない
  let loads = 0;
  page.on("request", (request) => request.isNavigationRequest() && request.frame() === page.mainFrame() && loads++);
  await page.goto(base + "/servers", { waitUntil: "load", timeout: 60000 }).catch(() => {});
  await page.waitForTimeout(1500);
  if (loads > 1) early.push(["reloads for ever", "/servers", "", `${loads} loads without cookies`]);
  await context.close();
}

// 本番のサイト: 本物のプレイヤー（ランキングに最初に出る人）、その最新の試合、エージェント。
async function follow(page) {
  const more = [];
  await page.goto(base + "/leaderboard?full=1", { waitUntil: "networkidle", timeout: 60000 });
  // ランキングの出どころ: Riot 自身のもの（持ち主の Riot アカウント）か HenrikDev のもの
  const source = await page.$eval("table.board", (table) => table.dataset.source).catch(() => "none");
  console.log("leaderboard from: " + source);
  const player = await page
    .$eval("table.board th[scope=row] a[href*='/p/']", (a) => a.getAttribute("href"))
    .catch(() => null);
  if (player) {
    const at = player.replace(new URL(base).pathname.replace(/\/$/, ""), "");
    more.push(at + "?full=1");
    // そのプレイヤーを Riot ID でランキングから探す
    const id = decodeURIComponent(at.split("/").slice(2, 4).join("#"));
    more.push("/leaderboard?q=" + encodeURIComponent(id) + "&full=1");
    await page.goto(base + at + "?full=1", { waitUntil: "networkidle", timeout: 90000 });
    const match = await page.$eval("a[href*='/m/']", (a) => a.getAttribute("href")).catch(() => null);
    if (match) more.push(match.replace(new URL(base).pathname.replace(/\/$/, ""), ""));
  }
  await page.goto(base + "/agents", { waitUntil: "networkidle", timeout: 60000 });
  const agent = await page.$eval("a[href*='/agents/']", (a) => a.getAttribute("href")).catch(() => null);
  if (agent) more.push(agent.replace(new URL(base).pathname.replace(/\/$/, ""), ""));
  // スキン図鑑の最初のスキン（ヴァンダルの最上位ティア: バリアント、レベル、動画）と、その動画が再生されること
  await page.goto(base + "/skins", { waitUntil: "networkidle", timeout: 60000 });
  const skin = await page.$eval("a.skin-link", (a) => a.getAttribute("href")).catch(() => null);
  if (skin) {
    const at = skin.replace(new URL(base).pathname.replace(/\/$/, ""), "");
    more.push(at);
    await page.goto(base + at, { waitUntil: "networkidle", timeout: 60000 });
    const video = await page.$eval("video source", (source) => source.src).catch(() => null);
    if (!video) early.push(["no video", at, "", ""]);
    else {
      const answer = await page.request.get(video, { headers: { Range: "bytes=0-1023" } }).catch(() => null);
      if (!answer || answer.status() >= 400 || !/video|octet/.test(answer.headers()["content-type"] || ""))
        early.push(["video does not play", at, video.slice(-70), answer ? String(answer.status()) : "no answer"]);
    }
  } else early.push(["no skin listed", "/skins", "", ""]);
  return more;
}

main().catch((error) => {
  console.error(error);
  // 開いたままのブラウザーで node が終わらず、ジョブが 40 分の時間切れまで止まっていた
  process.exit(2);
});
