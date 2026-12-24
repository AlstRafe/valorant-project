// プレイスタイル診断（/survey）: 設問は survey-data.js、出し方と採点は survey.js（全サイト共通、元は home-page）。
// 自分のアカウントを選ぶと、戦績ページが残した数字（app.js の numbers: val.numbers）を答えと合わせて見る。
(() => {
  "use strict";
  const el = document.getElementById("survey");
  if (!el || !window.Survey || !window.SURVEY) return;
  const ME = "val.me";
  const stored = (key) => {
    try {
      return JSON.parse(localStorage.getItem(key));
    } catch {
      return null; // 残っていないか、読めない
    }
  };
  const seen = (Array.isArray(stored("val.numbers")) ? stored("val.numbers") : []).filter(
    (one) => one && typeof one.name === "string" && typeof one.tag === "string",
  );
  const idOf = (one) => `${one.name}#${one.tag}`;
  const mine = seen.find((one) => idOf(one) === stored(ME));

  const note = (n, games) => [
    `直近 ${games} 試合の数字は、同じランク帯の上位 ${Math.max(1, 100 - n)}%`,
    `최근 ${games}경기 수치는 같은 랭크대에서 상위 ${Math.max(1, 100 - n)}%`,
    `Over the last ${games} matches: top ${Math.max(1, 100 - n)}% of your rank band`,
    `最近 ${games} 場的數據為同牌位段的前 ${Math.max(1, 100 - n)}%`,
  ];
  const measured = () =>
    Object.fromEntries(
      ["aim", "sense"]
        .filter((axis) => mine && mine[axis] >= 0 && mine[axis] <= 100)
        .map((axis) => [axis, { n: mine[axis], note: note(mine[axis], Number(mine.games) || 0) }]),
    );
  // 計画の 1 つ「戦績を開いて目標を見る」は、開いた跡があれば終わり
  const done = (task, since) => task.id === "goal" && !!mine && mine.at > since;

  const form = document.getElementById("survey-me");
  if (form && seen.length) {
    const select = form.querySelector("select");
    for (const one of seen) select.add(new Option(idOf(one), idOf(one), false, one === mine));
    select.addEventListener("change", () => {
      try {
        localStorage.setItem(ME, JSON.stringify(select.value));
        location.reload();
      } catch {
        // 保存できない: 答えだけの結果のまま
      }
    });
    form.hidden = false;
  }
  window.Survey.mount(el, window.SURVEY, { base: el.dataset.base, home: el.dataset.summary, measured, done });
})();
