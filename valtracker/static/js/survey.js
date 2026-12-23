// 設問診断（好み・傾向・力だめし）の共通部品。NewsBridge・CoreLab・VAL Tracker・Y2 Converter・サイト一覧で同じファイル
// （home-page の homepage/survey/survey.js が元。直すときは 5 つともそろえる）。設問は各サイトの survey-data.js。
//
// - 答えも結果もこのブラウザの localStorage "survey" にだけ残し、どこへも送らない。
//   {"/news": {v, at, answers: {設問: [選択肢]}, result: {...}}}。result は文を 4 言語とも持つので、サイト一覧の
//   まとめ（/survey）は各サイトの設問を知らなくても、どの言語でも出せる
// - 点: 選択肢の add {軸: 点} を足し、その軸で取れる最大で割る（0〜100）。lean {傾向: 点} は両端のある傾向（-で左、+で右）
// - 文は [日本語, 한국어, English, 繁體中文] の順
(() => {
  "use strict";
  const LANGS = ["ja", "ko", "en-GB", "zh-TW"];
  const KEY = "survey";
  const DRAFT = "survey-draft";
  const VERSION = 1;

  /** どのサイトにも共通の傾向: 左の端と右の端。 */
  const LEANS = {
    depth: [
      ["広く見る", "넓게 본다", "Broad", "廣泛瀏覽"],
      ["ひとつを深く", "하나를 깊게", "Deep", "深入一項"],
    ],
    plan: [
      ["その場で決める", "그때그때 정한다", "Decide on the spot", "臨場決定"],
      ["先に決めておく", "미리 정해 둔다", "Plan ahead", "事先規劃"],
    ],
    people: [
      ["ひとりで進める", "혼자 한다", "On your own", "獨自進行"],
      ["人と進める", "함께 한다", "With others", "與人合作"],
    ],
    check: [
      ["感覚を信じる", "감을 믿는다", "Go by feel", "憑感覺"],
      ["数字や記録で確かめる", "숫자와 기록으로 확인한다", "Check the numbers", "用數字和紀錄確認"],
    ],
    steady: [
      ["気が向いたとき", "내킬 때", "When the mood strikes", "想到才做"],
      ["少しずつ毎日", "매일 조금씩", "A little every day", "每天一點"],
    ],
  };

  const WORDS = {
    start: ["答えはじめる", "시작하기", "Start", "開始作答"],
    resume: [
      "続きから答える（{n} 問目）",
      "이어서 답하기({n}번째 문항)",
      "Carry on from question {n}",
      "從第 {n} 題繼續",
    ],
    amount: ["{n} 問、{m} 分ほど", "{n}문항, 약 {m}분", "{n} questions, about {m} minutes", "共 {n} 題，約 {m} 分鐘"],
    privacy: [
      "答えと結果はこのブラウザにだけ残り、サーバーには送りません。",
      "답과 결과는 이 브라우저에만 남고 서버로 보내지 않습니다.",
      "Your answers and result stay in this browser and are never sent to the server.",
      "答案與結果只留在這個瀏覽器，不會傳送到伺服器。",
    ],
    count: ["{all} 問中 {n} 問目", "{all}문항 중 {n}번째", "Question {n} of {all}", "第 {n} 題，共 {all} 題"],
    one: ["1 つ選ぶと次へ進みます", "하나를 고르면 다음으로 넘어갑니다", "Pick one to move on", "選一個就會進到下一題"],
    many: ["{n} つまで選べます", "{n}개까지 고를 수 있습니다", "Pick up to {n}", "最多可選 {n} 個"],
    next: ["次へ", "다음", "Next", "下一題"],
    finish: ["結果を見る", "결과 보기", "See the result", "查看結果"],
    skip: ["わからない・とばす", "모르겠음·건너뛰기", "Not sure, skip", "不確定，跳過"],
    back: ["前の設問", "이전 문항", "Previous question", "上一題"],
    result: ["結果", "결과", "Your result", "結果"],
    near: [
      "次に近いのは「{name}」です。",
      "그다음으로 가까운 것은 ‘{name}’입니다.",
      "Next closest: {name}.",
      "其次接近的是「{name}」。",
    ],
    thin: [
      "答えた数が少ないので、大まかな結果です。",
      "답한 문항이 적어 대략적인 결과입니다.",
      "You skipped a lot, so this is only a rough result.",
      "作答的題數較少，結果僅供參考。",
    ],
    leans: ["進め方の傾向", "진행 방식의 경향", "How you go about it", "做事的傾向"],
    middle: ["どちらとも言えない", "어느 쪽도 아님", "In between", "介於兩者之間"],
    gaps: ["補うとよいところ", "보완하면 좋은 점", "Worth working on", "可以加強的地方"],
    none: [
      "この設問の範囲では、大きく欠けているところはありません。",
      "이 문항 범위에서는 크게 부족한 점이 없습니다.",
      "Nothing stands out as missing in what was asked here.",
      "就這些題目來看，沒有明顯不足的地方。",
    ],
    next3: ["次にすること", "다음에 할 일", "What to do next", "接下來可以做的事"],
    missed: ["まちがえた・とばした設問", "틀리거나 건너뛴 문항", "Questions you missed", "答錯或跳過的題目"],
    answer: ["答え: {a}", "답: {a}", "Answer: {a}", "答案：{a}"],
    facts: [
      "このブラウザに残っている記録から",
      "이 브라우저에 남은 기록에서",
      "From the records in this browser",
      "根據這個瀏覽器裡的紀錄",
    ],
    again: ["答え直す", "다시 답하기", "Answer again", "重新作答"],
    copy: ["結果をコピー", "결과 복사", "Copy the result", "複製結果"],
    copied: ["コピーしました", "복사했습니다", "Copied", "已複製"],
    clear: ["この結果を消す", "이 결과 지우기", "Delete this result", "刪除這個結果"],
    all: ["全サイトのまとめを見る", "모든 사이트 요약 보기", "See the summary for every site", "查看所有網站的總結"],
    at: ["{day} に回答", "{day}에 답함", "Answered on {day}", "{day} 作答"],
    unsaved: [
      "このブラウザでは保存できないため、ページを閉じると消えます。",
      "이 브라우저에는 저장할 수 없어 페이지를 닫으면 사라집니다.",
      "This browser can't save it, so it goes when you close the page.",
      "這個瀏覽器無法儲存，關閉頁面後就會消失。",
    ],
  };

  const langNow = () => {
    const lang = document.documentElement.lang;
    const found = LANGS.findIndex((l) => l === lang || l.slice(0, 2) === lang.slice(0, 2));
    return found < 0 ? 0 : found;
  };
  const pick = (text, n) => (Array.isArray(text) ? text[n] || text[0] : text);
  const fill = (text, values) => text.replace(/\{(\w+)\}/g, (all, k) => (values && k in values ? values[k] : all));

  // --- 保存 ---------------------------------------------------------------------------------------
  const read = (key) => {
    try {
      const value = JSON.parse(localStorage.getItem(key) || "{}");
      return value && typeof value === "object" && !Array.isArray(value) ? value : {};
    } catch (_) {
      return {};
    }
  };
  const write = (key, value) => {
    try {
      if (Object.keys(value).length) localStorage.setItem(key, JSON.stringify(value));
      else localStorage.removeItem(key);
      return true;
    } catch (_) {
      return false; // プライベートブラウズなど
    }
  };
  /** 残っている結果（形の合うものだけ）。 */
  const saved = () => {
    const out = {};
    for (const [site, entry] of Object.entries(read(KEY)))
      if (
        /^\/[a-z0-9-]*$/.test(site) &&
        entry &&
        entry.v === VERSION &&
        entry.result &&
        Array.isArray(entry.result.axes)
      )
        out[site] = entry;
    return out;
  };
  const put = (key, site, entry) => {
    const all = read(key);
    if (entry) all[site] = entry;
    else delete all[site];
    return write(key, all);
  };

  // --- 採点 ---------------------------------------------------------------------------------------
  const best = (points, n) =>
    points
      .filter((p) => p > 0)
      .sort((a, b) => b - a)
      .slice(0, n)
      .reduce((sum, p) => sum + p, 0);

  /** 答えから結果を作る（画面には触らない）。answers: {設問の id: [選択肢の id]}。 */
  function score(def, answers) {
    const got = {};
    const most = {};
    const lean = {};
    const reach = {};
    const chosen = new Set();
    const missed = [];
    let answered = 0;
    for (const q of def.questions) {
      const mine = q.options.filter((o) => (answers[q.id] || []).includes(o.id));
      if (mine.length) answered += 1;
      for (const o of mine) chosen.add(`${q.id}.${o.id}`);
      for (const axis of def.axes) {
        const points = q.options.map((o) => (o.add && o.add[axis.id]) || 0);
        most[axis.id] = (most[axis.id] || 0) + best(points, q.pick || 1);
        for (const o of mine) got[axis.id] = (got[axis.id] || 0) + ((o.add && o.add[axis.id]) || 0);
      }
      if (mine.length)
        for (const id of Object.keys(LEANS)) {
          const points = q.options.map((o) => (o.lean && o.lean[id]) || 0);
          reach[id] = (reach[id] || 0) + Math.max(...points.map(Math.abs));
          const sum = mine.reduce((n, o) => n + ((o.lean && o.lean[id]) || 0), 0);
          lean[id] = (lean[id] || 0) + sum / mine.length;
        }
      const right = q.options.find((o) => o.right);
      if (right && !mine.includes(right)) missed.push({ q: q.text, a: right.text, why: q.why });
    }
    const axes = def.axes
      .map((axis, at) => ({
        id: axis.id,
        group: axis.group,
        name: axis.name,
        at,
        got: Math.max(0, got[axis.id] || 0),
        of: most[axis.id],
        n: Math.round((Math.max(0, got[axis.id] || 0) / (most[axis.id] || 1)) * 100),
      }))
      .sort((a, b) => b.n - a.n || a.at - b.at);
    const value = Object.fromEntries(axes.map((a) => [a.id, a.n]));
    const tops = Object.fromEntries(
      def.groups.map((g) => [g.id, (axes.find((a) => a.group === g.id && a.n) || {}).id]),
    );
    const holds = (when) =>
      !when ||
      Object.entries(when).every(([kind, what]) => {
        if (kind === "pick") return [].concat(what).some((w) => chosen.has(w));
        if (kind === "not") return ![].concat(what).some((w) => chosen.has(w));
        if (kind === "top") return [].concat(what).some((w) => Object.values(tops).includes(w));
        if (kind === "low") return [].concat(what).some((w) => value[w] < 50);
        if (kind === "high") return [].concat(what).every((w) => value[w] >= 60);
        return false;
      });
    // 型: by の軸のうちいちばん高いもの（when があれば当てはまる最初のもの）
    const special = def.types.find((t) => t.when && holds(t.when));
    const ranked = def.types
      .filter((t) => t.axis)
      .map((t) => ({ t, n: value[t.axis], at: axes.findIndex((a) => a.id === t.axis) }))
      .sort((a, b) => b.n - a.n || a.at - b.at);
    const type = special || ranked[0].t;
    const second = special
      ? null
      : ranked[1] && ranked[1].n >= 40 && ranked[1].n >= ranked[0].n - 25
        ? ranked[1].t
        : null;
    const low = axes
      .filter((a) => (def.groups.find((g) => g.id === a.group) || {}).gaps && a.n < 60)
      .reverse()
      .slice(0, 3);
    const gaps = low.map((a) => {
      const axis = def.axes.find((x) => x.id === a.id);
      return { id: a.id, name: a.name, text: axis.gap, href: axis.href };
    });
    const extra = (def.gaps || [])
      .filter((g) => holds(g.when))
      .map((g) => ({ name: g.name, text: g.text, href: g.href }));
    return {
      type: { name: type.name, body: type.body },
      second: second ? second.name : null,
      axes: axes.map(({ at, ...a }) => a),
      leans: Object.keys(LEANS)
        .filter((id) => reach[id] >= 2)
        .map((id) => ({ id, n: Math.round((lean[id] / reach[id]) * 100) })),
      gaps: [...gaps, ...extra].slice(0, 4),
      next: def.advice
        .filter((a) => holds(a.when))
        .slice(0, 4)
        .map(({ text, label, href }) => ({ text, label, href })),
      missed,
      answered,
      asked: def.questions.length,
    };
  }

  // --- 改行（日本語・中国語は語の途中で折らない。CSS は keep-all） --------------------------------------
  const HELD = new RegExp(
    "読み比べ|見比べ|立ち回り|撃ち合い|撃ち切|振り返|振り向|使い分|切り分|切り替|切り出|引き受|引き継|組み合|受け答え|" +
      "受け入れ|受け取|答え直|答え合わせ|聞き手|聞き取|取り組|取り返|取り出|取り直|思い切|書き出|書き残|書き留|持ち帰|" +
      "持ち歩|手伝い|当てはま|呼び出|立て直|落ち着|勝ち負け|見落と|割り当|作り直|倒し返|くり返|抜き打ち|お金|行き来|" +
      "生き物|読み終|目を通|突き止|読み込|気持ち|か所|呼び名",
    "g",
  );
  function pieces(text, lang) {
    if (lang === 3 && /** @type {any} */ (Intl).Segmenter) {
      const out = [];
      for (const { segment } of new Intl.Segmenter("zh-TW", { granularity: "word" }).segment(text)) {
        const last = out[out.length - 1];
        // 1 字の語と閉じる記号は前の語と、開く記号は次の語と
        if (
          last &&
          (/^[，。、；：！？）」』\s]/.test(segment) ||
            /[（「『\s]$/.test(last) ||
            (segment.length === 1 && last.length < 4))
        )
          out[out.length - 1] += segment;
        else out.push(segment);
      }
      return out;
    }
    if (lang !== 0) return [text];
    const held = [];
    for (const m of text.matchAll(HELD)) held.push([m.index, m.index + m[0].length]);
    const cuts = [0];
    for (const m of text.matchAll(/(?<=[ぁ-んー、。）」])(?=[一-龥ァ-ヶA-Za-z0-9「（])(?!方)/g))
      if (
        m.index > cuts[cuts.length - 1] + 1 && // 「お知らせ」「ご覧」の頭の 1 字で切らない
        !/[ァ-ヶ]ー$/.test(text.slice(0, m.index)) &&
        !held.some(([a, b]) => m.index > a && m.index < b)
      )
        cuts.push(m.index);
    return cuts.map((at, n) => text.slice(at, cuts[n + 1]));
  }

  // --- 画面 ---------------------------------------------------------------------------------------
  function make(tag, name, text) {
    const el = document.createElement(tag);
    if (name) el.className = name;
    if (text != null) flow(el, text);
    return el;
  }
  function flow(el, text) {
    String(text)
      .replace(/(\d) (?=[ぁ-んァ-ヶ一-龥])/g, "$1\u00a0") // 「1 ページ」を数のあとで折らない
      .split("`")
      .forEach((part, at) => {
        if (at % 2) return el.append(Object.assign(document.createElement("code"), { textContent: part })); // `コマンド`
        pieces(part, langNow()).forEach((piece, n) => {
          if (n) el.append(document.createElement("wbr"));
          el.append(piece);
        });
      });
    return el;
  }
  const button = (name, text, act) => {
    const el = /** @type {HTMLButtonElement} */ (make("button", name, text));
    el.type = "button";
    el.addEventListener("click", act);
    return el;
  };
  const day = (at, lang) =>
    new Date(at).toLocaleDateString(LANGS[lang], { year: "numeric", month: "long", day: "numeric" });

  /** 傾向の線: 左の端と右の端の間のどこか。 */
  function leanRow(id, n, lang) {
    const [left, right] = LEANS[id].map((end) => pick(end, lang));
    const row = make("div", "sv-lean");
    const said = Math.abs(n) < 15 ? pick(WORDS.middle, lang) : n < 0 ? left : right;
    const line = make("span", "sv-line");
    line.setAttribute("role", "img");
    line.setAttribute("aria-label", said);
    const dot = /** @type {any} */ (document.createElementNS("http://www.w3.org/2000/svg", "svg"));
    dot.setAttribute("viewBox", "0 0 200 12");
    dot.setAttribute("aria-hidden", "true");
    const at = 100 + Math.max(-94, Math.min(94, n * 0.94));
    dot.innerHTML = `<path d="M0 6h200M100 2v8"/><circle cx="${at}" cy="6" r="5"/>`;
    line.append(dot);
    const a = make("span", n <= -15 ? "sv-end on" : "sv-end", left);
    const b = make("span", n >= 15 ? "sv-end right on" : "sv-end right", right);
    row.append(a, line, b);
    return row;
  }

  /** 軸の棒。力だめしは「3 / 4」、好みは棒だけ。 */
  function bars(axes, group, lang) {
    const list = make("ul", "sv-bars");
    for (const axis of axes) {
      const li = make("li");
      const name = make("span", "sv-name", pick(axis.name, lang));
      const meter = /** @type {any} */ (document.createElementNS("http://www.w3.org/2000/svg", "svg"));
      meter.setAttribute("viewBox", "0 0 100 6");
      meter.setAttribute("preserveAspectRatio", "none");
      meter.setAttribute("aria-hidden", "true");
      meter.innerHTML =
        `<path class="sv-rail" d="M0 3h100"/>` + (axis.n ? `<path class="sv-fill" d="M0 3h${axis.n}"/>` : "");
      li.append(name, meter, make("span", "sv-num", group.marks ? `${axis.got} / ${axis.of}` : `${axis.n}`));
      list.append(li);
    }
    return list;
  }

  function links(items, lang, base) {
    const list = make("ul", "sv-links");
    for (const item of items) {
      const li = make("li");
      if (item.name) li.append(make("b", "", pick(item.name, lang)));
      li.append(make("p", "", pick(item.text, lang)));
      if (item.href && item.label) {
        const a = /** @type {HTMLAnchorElement} */ (make("a", "", pick(item.label, lang)));
        a.href = base + item.href;
        li.append(a);
      } else if (item.href) {
        const b = li.querySelector("b");
        const a = /** @type {HTMLAnchorElement} */ (make("a", "", pick(item.name, lang)));
        a.href = base + item.href;
        if (b) b.replaceChildren(a);
      }
      list.append(li);
    }
    return list;
  }

  /** 結果の文（コピー用）。 */
  function asText(def, result, lang) {
    const w = (key, values) => fill(pick(WORDS[key], lang), values);
    const lines = [`${pick(def.title, lang)}: ${pick(result.type.name, lang)}`, pick(result.type.body, lang)];
    for (const g of def.groups) {
      const axes = result.axes.filter((a) => a.group === g.id && (g.gaps || a.n)).slice(0, g.show || 99);
      if (axes.length)
        lines.push(
          "",
          pick(g.name, lang),
          ...axes.map((a) => `- ${pick(a.name, lang)} ${g.marks ? `${a.got}/${a.of}` : a.n}`),
        );
    }
    if (result.gaps.length)
      lines.push("", w("gaps"), ...result.gaps.map((g) => `- ${pick(g.name, lang)}: ${pick(g.text, lang)}`));
    return lines.join("\n");
  }

  /**
   * 設問を el に出す。def は survey-data.js。options: base（サイトの付け根、例 "/news"）、home（全サイトのまとめの
   * アドレス。単独で動くときは空）、facts()（このブラウザの記録から言えること [[4 言語], ...]）、
   * act(result, answers)（結果をサイトで使うボタン {label, done, run} か null）、onChange()。
   */
  function mount(el, def, options) {
    const lang = langNow();
    const base = options.base || "";
    const w = (key, values) => fill(pick(WORDS[key], lang), values);
    const all = def.questions.length;
    const minutes = Math.max(1, Math.round((all * 12) / 60));
    let answers = {};
    let kept = true;

    const changed = () => options.onChange && options.onChange();
    const show = (...nodes) => {
      el.replaceChildren(...nodes);
      el.removeAttribute("aria-busy");
    };
    const focus = (node) => {
      node.tabIndex = -1;
      node.focus({ preventScroll: true });
      if (el.getBoundingClientRect().top < 0 || el.getBoundingClientRect().top > innerHeight * 0.6)
        el.scrollIntoView({ block: "start" });
    };

    function intro() {
      const draft = read(DRAFT)[def.key];
      const at = draft && Number.isInteger(draft.at) && draft.at > 0 && draft.at < all ? draft.at : 0;
      const box = make("div", "sv-intro");
      const go = make("p", "sv-go");
      if (at)
        go.append(
          button("sv-main", w("resume", { n: at + 1 }), () => {
            answers = draft.answers || {};
            ask(at);
          }),
        );
      go.append(
        button(at ? "sv-quiet" : "sv-main", at ? w("again") : w("start"), () => {
          answers = {};
          ask(0);
        }),
        make("span", "sv-hint", w("amount", { n: all, m: minutes })),
      );
      box.append(go, make("p", "sv-hint", w("privacy")));
      show(box);
    }

    function ask(n) {
      const q = def.questions[n];
      const limit = q.pick || 1;
      const box = make("div", "sv-ask");
      const bar = /** @type {HTMLProgressElement} */ (document.createElement("progress"));
      bar.max = all;
      bar.value = n;
      bar.setAttribute("aria-label", w("count", { n: n + 1, all }));
      const head = make("h2", "sv-q", pick(q.text, lang));
      head.id = "sv-q";
      const group = make("div", "sv-options");
      group.setAttribute("role", "group");
      group.setAttribute("aria-labelledby", "sv-q");
      const mine = new Set(answers[q.id] || []);
      const go = (chosen) => {
        answers[q.id] = chosen;
        if (n + 1 < all) {
          put(DRAFT, def.key, { at: n + 1, answers });
          ask(n + 1);
        } else finish();
      };
      const next = button("sv-main", n + 1 < all ? w("next") : w("finish"), () => go([...mine]));
      const paint = () => {
        next.disabled = !mine.size;
        group.querySelectorAll("button").forEach((b) => {
          const on = mine.has(b.dataset.id);
          b.setAttribute("aria-pressed", String(on));
          b.disabled = limit > 1 && !on && mine.size >= limit;
        });
      };
      q.options.forEach((o) => {
        const b = button("sv-option", pick(o.text, lang), () => {
          if (limit === 1) return go([o.id]);
          if (mine.has(o.id)) mine.delete(o.id);
          else mine.add(o.id);
          paint();
        });
        b.dataset.id = o.id;
        group.append(b);
      });
      const foot = make("p", "sv-go");
      if (limit > 1) foot.append(next);
      foot.append(button("sv-quiet", w("skip"), () => go([])));
      if (n) foot.append(button("sv-quiet", w("back"), () => ask(n - 1)));
      box.append(
        make("p", "sv-count", w("count", { n: n + 1, all })),
        bar,
        head,
        make("p", "sv-hint", limit > 1 ? w("many", { n: limit }) : w("one")),
        group,
        foot,
      );
      show(box);
      paint();
      focus(head);
    }

    function finish() {
      const made = score(def, answers);
      if (!made.answered) {
        put(DRAFT, def.key, null); // 全部とばした: 結果は作らない
        return intro();
      }
      const result = {
        ...made,
        gaps: made.gaps.map((g) => ({ ...g, href: g.href ? base + g.href : "" })),
        next: made.next.map((g) => ({ ...g, href: base + g.href })),
        missed: made.missed.length,
        groups: def.groups,
      };
      const entry = { v: VERSION, at: Date.now(), answers, result };
      kept = put(KEY, def.key, entry);
      put(DRAFT, def.key, null);
      focus(report(entry));
      changed();
    }

    function report(entry) {
      const lang0 = lang;
      const result = score(def, entry.answers); // 設問や文を直したあとも、いまの文で出す
      const box = make("div", "sv-report");
      const head = make("h2", "sv-type", pick(result.type.name, lang0));
      box.append(make("p", "sv-count", `${w("result")} · ${w("at", { day: day(entry.at, lang0) })}`), head);
      const body = make("p", "sv-body", pick(result.type.body, lang0));
      box.append(body);
      if (result.second) box.append(make("p", "sv-hint", w("near", { name: pick(result.second, lang0) })));
      if (result.answered < result.asked * 0.6) box.append(make("p", "sv-hint", w("thin")));
      if (!kept) box.append(make("p", "sv-hint", w("unsaved")));
      const part = (title, ...nodes) => {
        const section = make("section", "sv-part");
        section.append(make("h3", "", title), ...nodes);
        box.append(section);
        return section;
      };
      for (const g of def.groups) {
        const axes = result.axes.filter((a) => a.group === g.id && (g.gaps || a.n)).slice(0, g.show || 99);
        if (axes.length) part(pick(g.name, lang0), bars(axes, g, lang0));
      }
      if (result.leans.length) part(w("leans"), ...result.leans.map((l) => leanRow(l.id, l.n, lang0)));
      if (def.groups.some((g) => g.gaps) || (def.gaps || []).length)
        part(w("gaps"), result.gaps.length ? links(result.gaps, lang0, base) : make("p", "", w("none")));
      const facts = (options.facts && options.facts()) || [];
      if (facts.length) {
        const list = make("ul", "sv-facts");
        facts.forEach((f) => list.append(make("li", "", pick(f, lang0))));
        part(w("facts"), list);
      }
      const next = part(w("next3"), links(result.next, lang0, base));
      const act = options.act && options.act(result, entry.answers);
      if (act) {
        const row = make("p", "sv-go");
        const said = make("span", "sv-hint");
        said.setAttribute("role", "status");
        row.append(
          button("sv-main", pick(act.label, lang0), () => {
            act.run();
            said.replaceChildren();
            flow(said, pick(act.done, lang0));
          }),
          said,
        );
        next.append(row);
      }
      if (result.missed.length) {
        const list = make("ul", "sv-missed");
        result.missed.forEach((m) => {
          const li = make("li");
          li.append(make("b", "", pick(m.q, lang0)), make("p", "", w("answer", { a: pick(m.a, lang0) })));
          if (m.why) li.append(make("p", "sv-hint", pick(m.why, lang0)));
          list.append(li);
        });
        part(w("missed"), list);
      }
      const foot = make("p", "sv-go sv-foot");
      const said = make("span", "sv-hint");
      said.setAttribute("role", "status");
      if (options.home) {
        const a = /** @type {HTMLAnchorElement} */ (make("a", "sv-main", w("all")));
        a.href = options.home;
        foot.append(a);
      }
      foot.append(
        button("sv-quiet", w("again"), () => {
          answers = {};
          ask(0);
        }),
        button("sv-quiet", w("copy"), () => {
          const text = asText(def, result, lang0);
          navigator.clipboard.writeText(text).then(
            () => flow(said, w("copied")),
            () => {},
          );
        }),
        button("sv-quiet", w("clear"), () => {
          put(KEY, def.key, null);
          intro();
          changed();
        }),
        said,
      );
      box.append(foot, make("p", "sv-hint", w("privacy")));
      show(box);
      return head;
    }

    const before = saved()[def.key];
    if (before && !(read(DRAFT)[def.key] || {}).at) report(before);
    else intro();
  }

  /** @type {any} */ (window).Survey = {
    LANGS,
    LEANS,
    mount,
    score,
    saved,
    remove: (site) => put(KEY, site, null),
    pick,
    make,
    flow,
    leanRow,
    bars,
    links,
    langNow,
    pieces,
  };
})();
