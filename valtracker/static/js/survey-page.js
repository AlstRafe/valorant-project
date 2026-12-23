// プレイスタイル診断（/survey）: 設問は survey-data.js、出し方と採点は survey.js（全サイト共通、元は home-page）。
(() => {
  "use strict";
  const el = document.getElementById("survey");
  if (el && window.Survey && window.SURVEY)
    window.Survey.mount(el, window.SURVEY, { base: el.dataset.base, home: el.dataset.summary });
})();
