// VAL Tracker のページのスクリプト: お気に入りと最近見たプレイヤーの保存（一覧は people.js）、
// 訪問者のタイムゾーンでの試合時刻と日ごとの試合、ページの共有、コレクションの名前の絞り込み、
// 入力中はスマホのタブバーを隠す。プレイヤーの一覧（このブラウザーにしか無い）以外は、これが無くてもページは動く。
(function () {
  "use strict";

  // 保存したプレイヤーの一覧（people.js）
  var FAVORITES = VT.FAVORITES;
  var RECENT = VT.RECENT;
  var read = VT.read;
  var same = VT.same;
  var ownPicture = VT.ownPicture;
  var lists = VT.lists;
  var NUMBERS = "val.numbers";
  var RECENT_MAX = 8;
  var FAVORITES_MAX = 50;

  function write(key, list) {
    try {
      localStorage.setItem(key, JSON.stringify(list));
    } catch (e) {
      // プライベートブラウズかストレージがいっぱい: 一覧を残さないだけ
    }
  }

  function without(list, person) {
    return list.filter(function (p) {
      return !same(p, person);
    });
  }

  // 診断（/survey、survey-page.js）が答えと見比べる数字: 最近見た人の「同じランク帯の下から何 %」。このブラウザーだけ。
  function numbers(box, person) {
    if (!box.hasAttribute("data-aim")) return;
    try {
      var all = JSON.parse(localStorage.getItem(NUMBERS) || "[]");
      if (!Array.isArray(all)) all = [];
      var found = { name: person.name, tag: person.tag, at: person.at };
      ["aim", "sense", "games"].forEach(function (key) {
        found[key] = Number(box.getAttribute("data-" + key));
      });
      localStorage.setItem(NUMBERS, JSON.stringify([found].concat(without(all, person)).slice(0, RECENT_MAX)));
    } catch (e) {
      // 保存できない: 診断は答えだけで出す
    }
  }

  // プレイヤーページ: 訪問を覚え、☆ ボタン。
  function profile() {
    var box = document.getElementById("profile");
    if (!box) return;
    var person = { name: box.getAttribute("data-name"), tag: box.getAttribute("data-tag") };
    if (box.getAttribute("data-rank")) {
      person.rank = box.getAttribute("data-rank");
      person.icon = ownPicture(box.getAttribute("data-icon"));
    }
    person.at = Date.now();
    write(RECENT, [person].concat(without(read(RECENT), person)).slice(0, RECENT_MAX));
    numbers(box, person);
    // お気に入りは最後に見たときのランクを持つ
    var kept = read(FAVORITES);
    if (
      person.rank &&
      kept.some(function (p) {
        return same(p, person);
      })
    ) {
      write(
        FAVORITES,
        kept.map(function (p) {
          return same(p, person) ? person : p;
        }),
      );
    }
    var button = document.getElementById("fav");
    if (!button) return;
    function show() {
      var on = read(FAVORITES).some(function (p) {
        return same(p, person);
      });
      var words = button.getAttribute(on ? "data-on" : "data-off");
      button.setAttribute("aria-pressed", on ? "true" : "false");
      button.setAttribute("aria-label", words);
      button.title = words;
    }
    button.hidden = false;
    show();
    button.addEventListener("click", function () {
      var favorites = read(FAVORITES);
      var on = favorites.some(function (p) {
        return same(p, person);
      });
      write(FAVORITES, on ? without(favorites, person) : favorites.concat([person]).slice(-FAVORITES_MAX));
      show();
      syncPeople(true);
    });
    addEventListener("storage", function (e) {
      if (e.key === FAVORITES || e.key === null) show();
    });
    addEventListener("val-people", show);
  }

  // 持ち主（サインインした端末）: お気に入りと最近見たプレイヤーを VM（/people）と合わせる。どの端末でも同じ一覧。
  // 最近見たものは見た時刻の新しい順。お気に入りは VM のものが正（この端末で ☆ を押したとき ``mine`` はこちらが正）。
  // この端末で初めて合わせるときだけ、両方を足す（ほかの端末の一覧を消さない）。
  var SYNCED = "val.synced";
  function syncPeople(mine) {
    var address = document.body.getAttribute("data-people");
    if (!address || !window.fetch) return;
    fetch(address, { credentials: "same-origin", cache: "no-store" })
      .then(function (r) {
        return r.ok ? r.json() : null;
      })
      .then(function (server) {
        if (!server) return;
        var first = !localStorage.getItem(SYNCED);
        var local = read(FAVORITES);
        var theirs = Array.isArray(server.favorites) ? server.favorites : null;
        var favorites = mine || !theirs ? local : first ? union(theirs, local) : theirs;
        var recent = union(read(RECENT), Array.isArray(server.recent) ? server.recent : [])
          .sort(function (a, b) {
            return (b.at || 0) - (a.at || 0);
          })
          .slice(0, RECENT_MAX);
        favorites = favorites.slice(-FAVORITES_MAX);
        write(FAVORITES, favorites);
        write(RECENT, recent);
        try {
          localStorage.setItem(SYNCED, "1");
        } catch (e) {
          // 保存できない: 次も足すだけ
        }
        lists();
        dispatchEvent(new Event("val-people"));
        var sent = { favorites: favorites, recent: recent };
        // サーバーは鍵を並べ替えて返す: 同じ並びにしてから比べる（変わっていなければ送らない）
        if (plain(sent) === plain({ favorites: theirs, recent: server.recent })) return;
        return fetch(address, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": document.body.getAttribute("data-csrf") || "",
          },
          body: JSON.stringify(sent),
        }).then(function (r) {
          return r.text(); // 答えを読み切る（読まないと接続が開いたまま残る）
        });
      })
      .catch(function () {
        // VM に届かない: この端末の一覧のまま
      });
  }

  // 鍵の順に関係なく同じものは同じ文字列に。
  function plain(value) {
    return JSON.stringify(value, function (key, item) {
      if (!item || typeof item !== "object" || Array.isArray(item)) return item;
      var sorted = {};
      Object.keys(item)
        .sort()
        .forEach(function (name) {
          sorted[name] = item[name];
        });
      return sorted;
    });
  }

  // a の順で、b のうち a に無い人を後ろに。
  function union(a, b) {
    var found = [];
    a.concat(b).forEach(function (p) {
      if (
        p &&
        typeof p.name === "string" &&
        typeof p.tag === "string" &&
        !found.some(function (q) {
          return same(p, q);
        })
      )
        found.push(p);
    });
    return found;
  }

  // プレイヤーページはランクと試合無しですぐ来る（HenrikDev は数秒かかる）: ここで頼んで差し込む。失敗したら、
  // それを待つページ（?full=1）への道を残す。
  function part() {
    var box = document.getElementById("player");
    if (!box) return;
    var address = box.getAttribute("data-part");
    var checking = box.getAttribute("data-stale");
    if (address && checking) {
      // 前に読んだ戦績を出している: 新しいものを裏で頼み、来たら差し替える（来なければそのまま）
      var read = document.getElementById("read-at");
      if (read) {
        var note = document.createElement("span");
        note.className = "checking";
        note.setAttribute("role", "status");
        note.textContent = " · " + checking;
        read.appendChild(note);
      }
      box.setAttribute("aria-busy", "true");
    }
    if (address) load(box, address, "");
    // モードの絞り込み: 変わるのは試合だけなので、頼み直すのも試合だけ（アカウントとランクはそのまま）。
    box.addEventListener("click", function (e) {
      var link = e.target.closest ? e.target.closest(".modes a") : null;
      if (!link || !window.fetch || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      if (link.getAttribute("aria-current")) return;
      link.parentNode.querySelectorAll("a").forEach(function (other) {
        other.removeAttribute("aria-current");
      });
      link.setAttribute("aria-current", "true");
      var games = document.getElementById("games");
      if (games) games.setAttribute("aria-busy", "true");
      var asked = new URL(link.href);
      asked.pathname += "/part";
      load(box, asked.href, link.href);
    });
  }

  // アクトランク: 全アクトがページにあり、一覧は選んだものを出す（スクリプト無しでは最新）。
  function acts() {
    var pick = document.getElementById("act-pick");
    if (!pick || !pick.hidden) return;
    pick.hidden = false;
    pick.addEventListener("change", function () {
      document.querySelectorAll(".act").forEach(function (act) {
        act.hidden = act.getAttribute("data-act") !== pick.value;
      });
    });
  }

  // それ自体が別のページになる選択（プレイヤーの数値を数えるアクト）: 選んだら移動し、
  // スクリプトの無いブラウザー用のボタンは隠す。
  function autoSubmit() {
    document.querySelectorAll("select[data-auto-submit]").forEach(function (pick) {
      var button = pick.form && pick.form.querySelector("button[type=submit]");
      if (!button || button.hidden) return;
      button.hidden = true;
      pick.addEventListener("change", function () {
        pick.form.submit();
      });
    });
  }

  // 横にはみ出す表は、キーボードでも送れるようにする（はみ出していない間はタブの止まり場所を増やさない）。
  function sideways() {
    document.querySelectorAll("main .table-wrap").forEach(function (box) {
      if (box.scrollWidth > box.clientWidth + 1) box.tabIndex = 0;
      else box.removeAttribute("tabindex");
    });
  }

  // 横に動く並び（スマホ）で先の方にあるもの（モードのプレミア、役割のデュエリスト）を選んだら、
  // 見えるところまでスクロールする。1 ページに並びが 2 つあることもある（ページの切り替えと、絞り込み）。
  function chosen() {
    document.querySelectorAll(".modes a[aria-current]").forEach(function (current) {
      var row = current.parentNode;
      if (row.scrollWidth <= row.clientWidth) return;
      var left = current.offsetLeft - (current.offsetParent === row ? 0 : row.offsetLeft);
      if (left < row.scrollLeft || left + current.offsetWidth > row.scrollLeft + row.clientWidth) {
        row.scrollLeft = left - (row.clientWidth - current.offsetWidth) / 2;
      }
    });
  }

  // 前に読んだ戦績を出したまま、新しいものを待つのをやめる（「確認中」を消す）。
  function quiet() {
    var box = document.getElementById("player");
    if (!box) return;
    box.removeAttribute("data-part");
    box.removeAttribute("data-stale");
    box.removeAttribute("aria-busy");
    var note = box.querySelector(".checking");
    if (note) note.remove();
  }

  // page: 訪問者が絞り込みで選んだアドレス（最初の読み込みなら ""）。
  function load(box, address, page, tries) {
    function failed() {
      if (page) return location.assign(page); // そのモードの普通のページ
      if (box.getAttribute("data-stale")) return quiet(); // 前の戦績を出したまま
      var wait = box.querySelector(".wait");
      if (!wait) return location.reload(); // すでに出しているページでの「データを更新」
      wait.textContent = box.getAttribute("data-failed");
      var retry = box.querySelector(".retry");
      if (retry) retry.hidden = false;
    }
    if (!window.fetch) return failed();
    fetch(address, { headers: { Accept: "text/html" }, credentials: "same-origin" })
      .then(function (answer) {
        // プレイヤーがいない、HenrikDev が混んでいるのもページの一部（404、503）で、その文つき
        if (answer.status >= 500 && answer.status !== 503) throw new Error(String(answer.status));
        // 前の戦績を出している: 混雑やエラーのページで置き換えない
        if (!page && box.getAttribute("data-stale") && answer.status !== 200) {
          quiet();
          return null;
        }
        // 混んでいる（呼び出しの予算が空くまで）: 最初の読み込みなら、言われた秒数のあとに 3 回まで自動で読み直す
        var after = parseInt(answer.headers.get("Retry-After") || "", 10);
        var wait = !page && box.querySelector(".wait span:last-child");
        if (answer.status === 503 && wait && after > 0 && after <= 60 && (tries || 0) < 3) {
          wait.textContent = (box.getAttribute("data-busy") || "").replace("{seconds}", String(after));
          setTimeout(function () {
            load(box, address, page, (tries || 0) + 1);
          }, after * 1000);
          return null;
        }
        return answer.text();
      })
      .then(function (html) {
        if (html === null) return;
        var fresh = document.createElement("template");
        fresh.innerHTML = html; // こちらのサーバーのページ。テンプレートでエスケープ済み
        var games = page ? document.getElementById("games") : null;
        var found = fresh.content.getElementById("games");
        if (games && found) {
          games.replaceWith(found);
          history.replaceState(null, "", page);
        } else {
          box.innerHTML = html;
          box.removeAttribute("data-part");
          box.removeAttribute("data-stale");
          box.removeAttribute("aria-busy");
          profile();
          if (/[?&]fresh=/.test(location.search)) {
            var here = new URL(location.href); // 1 回だけ読み直す: 再読み込みや共有したリンクでは要らない
            here.searchParams.delete("fresh");
            history.replaceState(null, "", here.href);
          }
        }
        chosen();
        acts();
        autoSubmit();
        times();
        days();
        mapPick();
        statCard();
        share();
        showCopies();
        glue(box);
        sideways();
      })
      .catch(failed);
  }

  // HenrikDev が数秒かかるほかの部分（ランキングの 1 ページ、トップページのお知らせ）
  // も同じように頼む: [data-load] がそのアドレス。静かなもの（[data-quiet]）は失敗しても何も出さない。
  function parts() {
    document.querySelectorAll("[data-load]").forEach(function (box) {
      var address = box.getAttribute("data-load");
      box.removeAttribute("data-load");
      function failed() {
        if (box.hasAttribute("data-quiet")) return;
        var wait = box.querySelector(".wait");
        if (wait) wait.textContent = box.getAttribute("data-failed");
        var retry = box.querySelector(".retry");
        if (retry) retry.hidden = false;
      }
      if (!window.fetch) return failed();
      fetch(address, { headers: { Accept: "text/html" }, credentials: "same-origin" })
        .then(function (answer) {
          if (answer.status >= 500 && answer.status !== 503) throw new Error(String(answer.status));
          return answer.text();
        })
        .then(function (html) {
          box.innerHTML = html; // こちらのサーバーの部分。テンプレートでエスケープ済み
          box.hidden = !html.trim();
          times();
          glue(box);
          sideways();
        })
        .catch(failed);
    });
  }

  // 不自然な改行を避ける（英語と韓国語、どの画面幅でも）: 「Riot ID」の間、数字とその単位（"15 matches"、"레벨 120"）の
  // 間では行を分けない。その空白を改行しない空白（U+00A0）に置き換えるだけで、間隔は変わらない。日本語と中国語は
  // サーバーが済ませている（phrases/）: 重ねると、長い名前の開けておいた空白まで閉じて枠からはみ出す。
  // コード・入力欄・コピーするもの・ライブ（20 秒ごとに読み直す）は触らない。
  var GLUE = /(\bRiot) (?=ID\b)|(\d) (?=[A-Za-z%\uac00-\ud7af])|([\uac00-\ud7af]) (?=\d)/g;
  var MARKED = /[\u3041-\u30ff\u3400-\u9fff]/;
  var KEEP = "script, style, textarea, code, pre, kbd, samp, [data-copy], [contenteditable], .pname, .ptag";
  function glue(root) {
    root = root || document.body;
    if (!root || document.querySelector('main[data-page="live"]')) return;
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    var found = [];
    for (var node = walker.nextNode(); node; node = walker.nextNode()) {
      GLUE.lastIndex = 0;
      if (node.data.indexOf(" ") < 0 || MARKED.test(node.data) || !GLUE.test(node.data)) continue;
      if (!node.parentElement.closest(KEEP)) found.push(node);
    }
    found.forEach(function (text) {
      text.data = text.data.replace(GLUE, function (all, riot, digit, letter) {
        return (riot || digit || letter) + "\u00a0";
      });
    });
  }

  // [data-copy]: その文をクリップボードへ（クロスヘアコード、Riot ID）。ボタンはしばらくそう表示する。
  // 絵だけ（アイコン）のボタンは絵のまま、スクリーンリーダーと title でそう伝える。
  function showCopies() {
    if (!navigator.clipboard) return;
    document.querySelectorAll("[data-copy][hidden]").forEach(function (button) {
      button.hidden = false;
    });
  }
  function copies() {
    if (!navigator.clipboard) return;
    showCopies();
    document.addEventListener("click", function (e) {
      var button = e.target.closest ? e.target.closest("[data-copy]") : null;
      if (!button) return;
      navigator.clipboard.writeText(button.getAttribute("data-copy")).then(function () {
        if (button.querySelector("svg")) {
          var said = button.querySelector("[role=status]") || button.appendChild(document.createElement("span"));
          var title = button.title;
          said.className = "sr";
          said.setAttribute("role", "status");
          said.textContent = button.getAttribute("data-done");
          button.setAttribute("data-state", "copied");
          button.title = said.textContent;
          setTimeout(function () {
            button.removeAttribute("data-state");
            button.title = title;
            said.textContent = "";
          }, 1600);
          return;
        }
        var before = button.textContent;
        button.textContent = button.getAttribute("data-done") || before;
        setTimeout(function () {
          button.textContent = before;
        }, 1600);
      });
    });
  }

  // ストアのオファーは決まった時刻に終わる: 残り時間を 1 分ごとに減らす。
  function countdowns() {
    var boxes = document.querySelectorAll("[data-until]");
    if (!boxes.length) return;
    function tick() {
      var now = Date.now() / 1000;
      boxes.forEach(function (box) {
        var left = Math.ceil((Number(box.getAttribute("data-until")) - now) / 60);
        var words;
        if (left <= 0) words = box.getAttribute("data-over");
        else if (left >= 2 * 24 * 60) words = box.getAttribute("data-days").replace("{days}", Math.floor(left / 1440));
        else {
          words = box
            .getAttribute("data-hours")
            .replace("{hours}", Math.floor(left / 60))
            .replace("{minutes}", left % 60);
        }
        box.textContent = words;
      });
    }
    tick();
    setInterval(tick, 30000);
  }

  // プレイヤーや試合のページを共有: スマホ自身の共有シート、無ければアドレスをコピー。
  function share() {
    var button = document.getElementById("share");
    if (!button || !button.hidden) return;
    var copy = navigator.clipboard && navigator.clipboard.writeText;
    if (!navigator.share && !copy) return;
    button.hidden = false;
    button.addEventListener("click", function () {
      var address = location.href.split("#")[0];
      // PC アプリ自身のアドレス（127.0.0.1）はほかの人にはどこにも行かない: 公開サイトのものにする
      var site = document.body.getAttribute("data-public");
      if (site) address = site + location.pathname + location.search;
      if (navigator.share) {
        var shared = { title: document.title, url: address };
        if (button.getAttribute("data-text")) shared.text = button.getAttribute("data-text");
        navigator.share(shared).catch(function () {});
        return;
      }
      navigator.clipboard.writeText(address).then(function () {
        var said = button.querySelector("[role=status]") || button.appendChild(document.createElement("span"));
        said.className = "sr";
        said.setAttribute("role", "status");
        said.textContent = button.getAttribute("data-copied");
        button.setAttribute("data-state", "copied");
        button.title = said.textContent;
        setTimeout(function () {
          button.removeAttribute("data-state");
          said.textContent = "";
        }, 2500);
      });
    });
  }

  // 訪問者のタイムゾーンでの日ごとのプレイヤーの試合。日ごとに勝ち・負け・RR。
  // 日の見出し用: moment -> {key: 日ごとのキー, label: 訪問者自身の時計と言語での日付}。
  // 書き方はサーバーの i18n.weekday（今年）と i18n.day（別の年）と同じ: 1 つの一覧に「12月7日（月）」と
  // 「12月6日(日)」が並んでいた（Intl の書き方は少し違う）。
  function dayNamer() {
    var lang = document.documentElement.lang;
    var months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
    var days = "Sun Mon Tue Wed Thu Fri Sat".split(" ");
    var week = { "ja": "日月火水木金土", "ko": "일월화수목금토", "zh-TW": "日一二三四五六" }[lang];
    var now = new Date().getFullYear();
    return function (moment) {
      var year = moment.getFullYear();
      var month = moment.getMonth() + 1;
      var day = moment.getDate();
      var name;
      var label;
      if (lang === "ko") {
        name = month + "월 " + day + "일";
        label = year === now ? name + " (" + week[moment.getDay()] + ")" : year + "년 " + name;
      } else if (week) {
        name = month + "月" + day + "日";
        label = year === now ? name + "（" + week[moment.getDay()] + "）" : year + "年" + name;
      } else {
        name = day + " " + months[month - 1];
        label = year === now ? days[moment.getDay()] + " " + name : name + " " + year;
      }
      return { key: year + "-" + month + "-" + day, label: label };
    };
  }

  function days() {
    var list = document.querySelector(".match-list[data-day]");
    if (!list) return;
    var name = dayNamer();
    // マップの絞り込みのあと頼み直した: 出している試合の見出しを作り直す
    list.querySelectorAll(".day").forEach(function (head) {
      head.remove();
    });
    var groups = [];
    list.querySelectorAll("li.match").forEach(function (item) {
      if (item.hidden) return;
      var time = item.querySelector("time[datetime]");
      var moment = time ? new Date(time.getAttribute("datetime")) : null;
      if (!moment || isNaN(moment)) return;
      var day = name(moment);
      var last = groups[groups.length - 1];
      if (!last || last.key !== day.key) {
        last = { key: day.key, label: day.label, items: [] };
        groups.push(last);
      }
      last.items.push(item);
    });
    groups.forEach(function (group) {
      var wins = 0;
      var losses = 0;
      var rr = 0;
      var rated = false;
      var kills = 0;
      var deaths = 0;
      group.items.forEach(function (item) {
        var outcome = item.getAttribute("data-outcome");
        if (outcome === "win") wins += 1;
        if (outcome === "loss") losses += 1;
        kills += Number(item.getAttribute("data-k")) || 0;
        deaths += Number(item.getAttribute("data-d")) || 0;
        var change = item.getAttribute("data-rr");
        if (change !== null && !isNaN(Number(change))) {
          rr += Number(change);
          rated = true;
        }
      });
      var head = document.createElement("li");
      head.className = "day";
      var title = document.createElement("strong");
      title.textContent = group.label;
      var record = document.createElement("span");
      // デスマッチだけの日には勝敗が無い: K/D だけ
      if (wins || losses)
        record.textContent = list.getAttribute("data-day").replace("{wins}", wins).replace("{losses}", losses);
      head.appendChild(title);
      head.appendChild(record);
      if (kills || deaths) {
        // tracker.gg の日の見出しと同じく、その日の K/D
        var ratio = "K/D " + (deaths ? kills / deaths : kills).toFixed(2);
        record.appendChild(document.createTextNode((record.textContent ? " · " : "") + ratio));
      }
      if (rated) {
        var net = document.createElement("span");
        net.className = rr > 0 ? "up" : rr < 0 ? "down" : "";
        net.textContent = (rr > 0 ? "+" : "") + rr + " RR";
        record.appendChild(document.createTextNode(" · "));
        record.appendChild(net);
      }
      list.insertBefore(head, group.items[0]);
    });
  }

  // 試合: 上の線のラウンドを押すと、下でそのキルが開く（アドレスの #r5 も）。
  function rounds() {
    function open(hash) {
      var target = /^#r\d+$/.test(hash) ? document.getElementById(hash.slice(1)) : null;
      if (target && target.tagName === "DETAILS") target.open = true;
    }
    if (!document.querySelector(".timeline")) return;
    open(location.hash);
    addEventListener("hashchange", function () {
      open(location.hash);
    });
    document.querySelector(".timeline").addEventListener("click", function (e) {
      var link = e.target.closest ? e.target.closest("a[href^='#r']") : null;
      if (link) open(link.getAttribute("href"));
    });
  }

  // 試合ページから、来た一覧（戦績ページ。絞り込んだまま、並びもそのまま）の隣の試合へ。一覧に戻らずに続けて見られる。
  // 一覧はこのタブだけが覚える（sessionStorage）: 押したときに残し、試合ページがその中の自分の隣を出す。
  var LISTED = "val.listed";
  function listed() {
    document.addEventListener("click", function (e) {
      if (!e.target.closest || !e.target.closest(".match-list a[href]")) return;
      var rows = [];
      document.querySelectorAll(".match-list li.match").forEach(function (item) {
        var link = item.querySelector("a[href]");
        var score = item.querySelector(".score strong");
        if (item.hidden || !link) return;
        rows.push({
          href: link.getAttribute("href"),
          map: item.getAttribute("data-map") || "",
          score: score ? score.textContent.trim() : "",
          outcome: item.getAttribute("data-outcome") || "",
        });
      });
      try {
        sessionStorage.setItem(LISTED, JSON.stringify(rows));
      } catch (e) {
        // 保存できない: 隣の試合を出さないだけ
      }
    });
  }

  function near() {
    var box = document.getElementById("near");
    var top = document.getElementById("near-top");
    if (!box) return;
    var rows = [];
    try {
      rows = JSON.parse(sessionStorage.getItem(LISTED) || "[]");
    } catch (e) {
      return;
    }
    if (!Array.isArray(rows)) return;
    var places = rows.map(function (row) {
      try {
        var to = new URL(String((row || {}).href), location.href);
        return to.origin === location.origin && /\/m\/[^/]+\/[^/]+$/.test(to.pathname) ? to : null;
      } catch (e) {
        return null;
      }
    });
    var here = places.findIndex(function (to) {
      return to && to.pathname === location.pathname;
    });
    if (here < 0) return;
    [
      [here - 1, "newer", "prev"],
      [here + 1, "older", "next"],
    ].forEach(function (side) {
      var row = rows[side[0]];
      var to = places[side[0]];
      if (!row || !to) return;
      var said = box.getAttribute("data-" + side[1]);
      var card = document.createElement("a");
      card.className = "near-" + side[1];
      card.href = to.href;
      card.rel = side[2];
      var small = document.createElement("small");
      small.textContent = said;
      var name = document.createElement("strong");
      name.textContent = row.map;
      var score = document.createElement("span");
      score.textContent = row.score;
      if (/^(win|loss)$/.test(row.outcome)) score.className = row.outcome;
      card.append(small, name, score);
      box.appendChild(card);
      if (top) {
        var arrow = document.createElement("a");
        arrow.href = to.href;
        arrow.rel = side[2];
        arrow.className = "near-" + side[1];
        arrow.title = said + ": " + [row.map, row.score].join(" ").trim();
        arrow.setAttribute("aria-label", arrow.title);
        top.appendChild(arrow);
      }
    });
    box.hidden = !box.childElementCount;
    if (top) top.hidden = box.hidden;
  }

  // 時刻はサーバーが訪問者の時計で書く（初めての訪問では、その言語の国の時計）。訪問者の時計が違うときだけ書き直す。
  // 形はサーバーと同じ（i18n.py の when）: 24 時間で、今年でなければ年も。違う形だと、開いたあとに文字が替わる。
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function clockText(moment) {
    return moment.getHours() + ":" + ("0" + moment.getMinutes()).slice(-2);
  }
  function whenText(moment) {
    var lang = document.documentElement.lang;
    var year = moment.getFullYear() === new Date().getFullYear() ? 0 : moment.getFullYear();
    var month = moment.getMonth();
    var day = moment.getDate();
    if (lang === "en-GB") return day + " " + MONTHS[month] + (year ? " " + year : "") + " " + clockText(moment);
    if (lang === "ko") return (year ? year + "년 " : "") + (month + 1) + "월 " + day + "일 " + clockText(moment);
    return (year ? year + "年" : "") + (month + 1) + "月" + day + "日\u00a0" + clockText(moment);
  }
  function times() {
    document.querySelectorAll("time[datetime]").forEach(function (el) {
      var written = el.getAttribute("datetime");
      if (written.indexOf("T") < 0) return; // 日付だけ（リリースノートの日）: 時刻は無いのでサーバーの文のまま
      var moment = new Date(written);
      if (isNaN(moment)) return;
      // 日ごとの見出しの下の試合は時刻だけ（日付は見出しにある。スマホで「7月14日 3:0…」と切れていた）
      var under = el.closest(".match-list[data-day], .schedule");
      var text = under ? clockText(moment) : whenText(moment);
      if (el.textContent.replace(/\s/g, " ") !== text.replace(/\s/g, " ")) el.textContent = text;
      if (under) el.title = whenText(moment);
    });
  }

  // サーバーのページは訪問者自身の時計で時間を数える: UTC からのずれを cookie に（分）入れ、
  // 別の時計で数えていたらページをもう 1 回読む。cookie が変わったときだけなので、繰り返しにはならない。
  // cookie を断るブラウザーでは読み直さない（同じページが来て、止まらなくなる）。
  function zone() {
    var minutes = String(-new Date().getTimezoneOffset());
    function kept() {
      return (document.cookie.match(/(?:^|; )tz=(-?\d+)/) || [])[1] === minutes;
    }
    if (kept()) return;
    document.cookie =
      "tz=" + minutes + "; path=/; max-age=31536000; SameSite=Lax" + (location.protocol === "https:" ? "; Secure" : "");
    var page = document.querySelector("[data-offset]");
    if (page && page.getAttribute("data-offset") !== minutes && kept()) location.reload();
  }

  // eスポーツ: 訪問者が印を付けたチーム（このブラウザーに保存）の試合を目立たせ、頼まれればそれだけ出す。
  // 試合は訪問者自身の時計で日ごとに。
  var TEAMS = "val.teams";

  function marked() {
    try {
      var value = JSON.parse(localStorage.getItem(TEAMS) || "[]");
      return Array.isArray(value)
        ? value.filter(function (name) {
            return typeof name === "string";
          })
        : [];
    } catch (e) {
      return [];
    }
  }

  // eスポーツのチームのロゴは白いものも黒いものも灰色のものもあり、どの色の台でもどれかが消える（本番で白は紙の上、
  // 黒は暗い台、灰色は灰色の台で消えた）: 描かれた部分の平均の色の明るさを測り、明るいロゴは暗い台、暗いロゴは
  // 明るい台に載せる（台の色は CSS。測れないうちと測れない絵は中くらいの灰色の台のまま）
  function logos() {
    var canvas = document.createElement("canvas");
    canvas.width = canvas.height = 16;
    var draw = canvas.getContext && canvas.getContext("2d", { willReadFrequently: true });
    if (!draw) return;
    function linear(part) {
      var c = part / 255;
      return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    }
    function measure(img) {
      var data;
      try {
        draw.clearRect(0, 0, 16, 16);
        draw.drawImage(img, 0, 0, 16, 16);
        data = draw.getImageData(0, 0, 16, 16).data;
      } catch (e) {
        return; // ほかのサイトの絵: 読めない
      }
      var solid = 0;
      var sum = [0, 0, 0];
      for (var i = 0; i < data.length; i += 4) {
        if (data[i + 3] < 128) continue;
        solid++;
        for (var c = 0; c < 3; c++) sum[c] += data[i + c];
      }
      if (!solid) return;
      var light = 0.2126 * linear(sum[0] / solid) + 0.7152 * linear(sum[1] / solid) + 0.0722 * linear(sum[2] / solid);
      // 0.18: 暗い台（明るさ 0.016）からも明るい台（0.88）からもコントラスト 3.5 以上離れる境目
      img.classList.add(light > 0.18 ? "logo-light" : "logo-dark");
    }
    document.querySelectorAll(".team-row img").forEach(function (img) {
      if (img.complete && img.naturalWidth) measure(img);
      else
        img.addEventListener("load", function () {
          measure(img);
        });
    });
  }

  function teams() {
    var list = document.querySelector(".schedule");
    if (!list) return;
    var only = document.getElementById("fav-only");
    function paint() {
      var names = marked();
      list.querySelectorAll(".game").forEach(function (game) {
        var any = false;
        game.querySelectorAll(".team-row[data-team]").forEach(function (row) {
          var name = row.getAttribute("data-team");
          var on = names.indexOf(name) >= 0;
          any = any || on;
          var star = row.querySelector(".star");
          star.hidden = false;
          star.setAttribute("aria-pressed", on ? "true" : "false");
          star.querySelector(".sr").textContent = list
            .getAttribute(on ? "data-unmark" : "data-mark")
            .replace("{team}", name);
        });
        game.classList.toggle("fav", any);
        game.hidden = Boolean(only && only.checked && !any);
      });
      emptyDays();
      if (only) only.parentNode.parentNode.hidden = names.length === 0;
      // カレンダーに入るのは、いま表示している試合: お気に入りチームのみなら、アドレスに team= を足す
      var mine = only && only.checked ? names.slice(0, 20) : [];
      document.querySelectorAll("[data-cal]").forEach(function (item) {
        var where = item.hasAttribute("data-copy") ? "data-copy" : "href";
        var every = item.getAttribute(where).split("&team=")[0];
        item.setAttribute(
          where,
          mine.reduce(function (address, name) {
            return address + "&team=" + encodeURIComponent(name);
          }, every),
        );
      });
    }
    list.addEventListener("click", function (e) {
      var star = e.target.closest ? e.target.closest(".star") : null;
      if (!star) return;
      var name = star.parentNode.getAttribute("data-team");
      var names = marked();
      var at = names.indexOf(name);
      if (at >= 0) names.splice(at, 1);
      else names.push(name);
      write(TEAMS, names.slice(-100));
      paint();
    });
    // お気に入りだけのとき: 出す試合の無い日は、見出しも隠す
    function emptyDays() {
      list.querySelectorAll(".day").forEach(function (head) {
        var game = head.nextElementSibling;
        while (game && game.hidden && game.className !== "day") game = game.nextElementSibling;
        head.hidden = !game || game.className === "day";
      });
    }
    if (only) only.addEventListener("change", paint);
    dayHeads(list, ".game");
    paint();
  }

  // 各日の最初の項目の前の見出し: 訪問者自身の時計での日付。サーバーが書いてある（world._by_day）ので、日付が
  // 違うとき（初めての訪問で、時計が言語の国と違う人）だけ書き直す。
  function dayHeads(list, items) {
    var name = dayNamer();
    var last = "";
    list.querySelectorAll(items).forEach(function (item) {
      var time = item.querySelector("time[datetime]");
      var moment = time ? new Date(time.getAttribute("datetime")) : null;
      if (!moment || isNaN(moment)) return;
      var day = name(moment);
      var head = item.previousElementSibling;
      head = head && head.className === "day" ? head : null;
      if (day.key === last) {
        if (head) head.remove();
        return;
      }
      last = day.key;
      if (head && head.getAttribute("data-day") === day.key) return;
      if (!head) {
        head = document.createElement("li");
        head.className = "day";
        head.appendChild(document.createElement("strong"));
        list.insertBefore(head, item);
      }
      head.setAttribute("data-day", day.key);
      head.firstElementChild.textContent = day.label;
    });
  }

  // マップ別のプレイヤーの試合: 試合をしたマップを一覧の上の選択肢に（試合はページに残り、隠すだけ）。
  function mapPick() {
    var list = document.querySelector(".match-list");
    var box = document.getElementById("map-pick");
    if (!list || !box || box.options.length > 1) return;
    var names = [];
    list.querySelectorAll("li.match[data-map]").forEach(function (item) {
      var name = item.getAttribute("data-map");
      if (name && names.indexOf(name) < 0) names.push(name);
    });
    if (names.length < 2) return;
    names.sort().forEach(function (name) {
      var option = document.createElement("option");
      option.value = name;
      option.textContent = name;
      box.appendChild(option);
    });
    box.closest(".map-pick").hidden = false;
    box.addEventListener("change", function () {
      list.querySelectorAll("li.match").forEach(function (item) {
        item.hidden = box.value !== "" && item.getAttribute("data-map") !== box.value;
      });
      days();
    });
  }

  // 保存・送信用のプレイヤーの数値の絵（1200 × 630、リンクのプレビューの大きさ）。
  // 中の絵はどれもこのサイトのもの（/media/）なので、キャンバスを保存できる。
  function picture(address) {
    return new Promise(function (done) {
      if (!address) return done(null);
      var image = new Image();
      image.onload = function () {
        done(image);
      };
      image.onerror = function () {
        done(null);
      };
      image.src = address;
    });
  }

  function fitted(context, words, width) {
    var said = String(words);
    while (said.length > 1 && context.measureText(said).width > width) said = said.slice(0, -2) + "…";
    return said;
  }

  function drawCard(card, images) {
    var canvas = document.createElement("canvas");
    canvas.width = 1200;
    canvas.height = 630;
    var c = canvas.getContext("2d");
    var font = 'system-ui, -apple-system, "Segoe UI", "Hiragino Sans", "Noto Sans JP", "Noto Sans KR", sans-serif';
    c.fillStyle = "#121315";
    c.fillRect(0, 0, 1200, 630);
    if (images.wide) {
      c.globalAlpha = 0.35;
      c.drawImage(images.wide, 0, 0, 1200, 340);
      c.globalAlpha = 1;
      var fade = c.createLinearGradient(0, 120, 0, 340);
      fade.addColorStop(0, "rgba(18,19,21,0)");
      fade.addColorStop(1, "#121315");
      c.fillStyle = fade;
      c.fillRect(0, 0, 1200, 340);
    }
    c.fillStyle = "#ef7b85";
    c.fillRect(0, 0, 12, 630);
    c.textBaseline = "alphabetic";
    c.fillStyle = "#ededee";
    c.font = "700 64px " + font;
    var name = fitted(c, card.name, 760);
    c.fillText(name, 64, 120);
    var after = c.measureText(name).width;
    c.fillStyle = "#a3a5ab";
    c.font = "500 40px " + font;
    c.fillText("#" + card.tag, 64 + after + 12, 120);
    var left = 64;
    if (images.rank) {
      c.drawImage(images.rank, 64, 150, 88, 88);
      left = 172;
    }
    c.fillStyle = "#ededee";
    c.font = "700 40px " + font;
    c.fillText(fitted(c, card.rank, 600), left, 196);
    c.fillStyle = "#a3a5ab";
    c.font = "500 26px " + font;
    c.fillText(fitted(c, card.under, 700), left, 234);
    c.fillStyle = "#a3a5ab";
    c.font = "600 26px " + font;
    c.fillText(fitted(c, card.title, 1080), 64, 312);
    card.stats.forEach(function (stat, index) {
      var x = 64 + (index % 3) * 360;
      var y = 330 + Math.floor(index / 3) * 110;
      c.fillStyle = "rgba(255,255,255,0.06)";
      c.fillRect(x, y, 340, 96);
      c.fillStyle = "#a3a5ab";
      c.font = "500 24px " + font;
      c.fillText(stat[0], x + 20, y + 34);
      c.fillStyle = "#ededee";
      c.font = "700 40px " + font;
      c.fillText(String(stat[1]), x + 20, y + 80);
    });
    var x = 64;
    card.agents.forEach(function (agent, index) {
      var image = images.agents[index];
      if (image) {
        c.drawImage(image, x, 560, 44, 44);
        x += 54;
      }
      c.fillStyle = "#ededee";
      c.font = "600 26px " + font;
      var said = fitted(c, agent.name, 220);
      c.fillText(said, x, 592);
      x += c.measureText(said).width + 32;
    });
    c.fillStyle = "#a3a5ab";
    c.font = "500 24px " + font;
    c.textAlign = "right";
    c.fillText(card.site, 1136, 592);
    return canvas;
  }

  function statCard() {
    var button = document.getElementById("stat-card");
    if (!button || !button.hidden || !window.Promise || !window.URL) return;
    var card;
    try {
      card = JSON.parse(button.getAttribute("data-card"));
    } catch (e) {
      return;
    }
    var canvas = document.createElement("canvas");
    if (!canvas.getContext || !canvas.toBlob) return;
    button.hidden = false;
    button.addEventListener("click", function () {
      if (button.getAttribute("aria-busy")) return;
      button.setAttribute("aria-busy", "true");
      Promise.all(
        [picture(card.wide), picture(card.rankIcon)].concat(
          card.agents.map(function (agent) {
            return picture(agent.icon);
          }),
        ),
      )
        .then(function (found) {
          var drawn = drawCard(card, { wide: found[0], rank: found[1], agents: found.slice(2) });
          drawn.toBlob(function (blob) {
            button.removeAttribute("aria-busy");
            if (!blob) return;
            var named = (card.name + "_" + card.tag).replace(/[^\w\-぀-鿿가-힯]+/g, "_") + ".png";
            var file = window.File ? new File([blob], named, { type: "image/png" }) : null;
            if (
              file &&
              navigator.canShare &&
              navigator.canShare({ files: [file] }) &&
              matchMedia("(pointer: coarse)").matches
            ) {
              navigator.share({ files: [file], title: document.title }).catch(function () {});
              return;
            }
            var link = document.createElement("a");
            link.href = URL.createObjectURL(blob);
            link.download = named;
            document.body.appendChild(link);
            link.click();
            link.remove();
            setTimeout(function () {
              URL.revokeObjectURL(link.href);
            }, 10000);
          }, "image/png");
        })
        .catch(function () {
          button.removeAttribute("aria-busy");
        });
    });
  }

  // このブラウザーに保存するクロスヘア: 表示中のものを名前を付けて保存でき、一覧はページに出る。
  var CROSSHAIRS = "val.crosshairs";
  var CROSSHAIRS_MAX = 30;

  function crosshairs() {
    var box = document.getElementById("xh-saved");
    if (!box) return;
    var form = document.getElementById("xh-save");
    var list = box.querySelector("ul");
    function kept() {
      var found;
      try {
        found = JSON.parse(localStorage.getItem(CROSSHAIRS) || "[]");
      } catch (e) {
        found = [];
      }
      return (Array.isArray(found) ? found : []).filter(function (item) {
        return item && typeof item.code === "string" && item.code.length <= 600 && typeof item.name === "string";
      });
    }
    function button(words, kind) {
      var made = document.createElement("button");
      made.type = "button";
      made.className = kind ? "quiet " + kind : "quiet";
      made.textContent = words;
      return made;
    }
    function show() {
      var items = kept();
      list.textContent = "";
      items.forEach(function (item) {
        var row = document.createElement("li");
        var name = document.createElement("strong");
        name.textContent = item.name || box.getAttribute("data-unnamed");
        var code = document.createElement("code");
        code.textContent = item.code;
        var actions = document.createElement("p");
        var link = document.createElement("a");
        link.className = "button quiet";
        link.href = box.getAttribute("data-show") + "?code=" + encodeURIComponent(item.code);
        link.textContent = box.getAttribute("data-view");
        actions.appendChild(link);
        if (navigator.clipboard) {
          var copy = button(box.getAttribute("data-copy-word"), "copy");
          copy.setAttribute("data-copy", item.code);
          copy.setAttribute("data-done", box.getAttribute("data-done"));
          actions.appendChild(document.createTextNode(" "));
          actions.appendChild(copy);
        }
        var remove = button(box.getAttribute("data-remove"));
        remove.addEventListener("click", function () {
          write(
            CROSSHAIRS,
            kept().filter(function (other) {
              return other.code !== item.code;
            }),
          );
          show();
        });
        actions.appendChild(document.createTextNode(" "));
        actions.appendChild(remove);
        row.appendChild(name);
        row.appendChild(code);
        row.appendChild(actions);
        list.appendChild(row);
      });
      box.hidden = !items.length;
    }
    show();
    if (form) form.hidden = false;
    // 保存のフォームは作る欄で差し替わる: 差し替えた後のフォームでも効くように document で受ける
    document.addEventListener("submit", function (e) {
      var saving = e.target;
      if (saving.id !== "xh-save") return;
      e.preventDefault();
      var code = saving.getAttribute("data-code");
      var name = saving.querySelector("input[name=name]").value.trim().slice(0, 30);
      var items = kept().filter(function (item) {
        return item.code !== code;
      });
      items.unshift({ code: code, name: name });
      write(CROSSHAIRS, items.slice(0, CROSSHAIRS_MAX));
      saving.querySelector("[role=status]").textContent = saving.getAttribute("data-saved");
      show();
    });
    addEventListener("storage", function (e) {
      if (e.key === CROSSHAIRS || e.key === null) show();
    });
    making();
  }

  // クロスヘアを作る欄: 値を動かすたびにサーバーが作ったコードのページを読み、プレビュー・コード・設定の表を差し替える
  // （絵はサーバーの SVG のまま。スクリプトが無ければ「反映」ボタンで同じページへ）。
  function making() {
    var form = document.querySelector("form[data-making]");
    if (!form || !window.fetch || !window.DOMParser) return;
    var go = form.querySelector(".xh-make-go");
    if (go) go.hidden = true;
    var asked = 0;
    var timer = 0;
    function swap(fresh) {
      var look = fresh.getElementById("make-look");
      if (look) document.getElementById("make-look").replaceWith(document.importNode(look, true));
      ["look-title", "settings-title"].forEach(function (id) {
        var now = document.querySelector('section[aria-labelledby="' + id + '"]');
        var next = fresh.querySelector('section[aria-labelledby="' + id + '"]');
        if (now && next) now.replaceWith(document.importNode(next, true));
      });
      var save = document.getElementById("xh-save");
      if (save) save.hidden = false;
      var code = fresh.querySelector("form[data-making] input[name=code]");
      if (code) form.querySelector("input[name=code]").value = code.value;
      var search = document.getElementById("code");
      if (search && code) search.value = code.value;
    }
    function load() {
      var mine = ++asked;
      var query = new URLSearchParams(new FormData(form)).toString();
      fetch(form.action + "?" + query, { credentials: "same-origin" })
        .then(function (answer) {
          if (!answer.ok) throw new Error(answer.status);
          return answer.text().then(function (text) {
            return { url: answer.url, text: text };
          });
        })
        .then(function (got) {
          if (mine !== asked) return; // 後から頼んだ方が先に来ていた
          swap(new DOMParser().parseFromString(got.text, "text/html"));
          try {
            history.replaceState(null, "", got.url.split("#")[0]);
          } catch (e) {
            /* 別のオリジンにはならないが念のため */
          }
        })
        .catch(function () {
          if (go) go.hidden = false; // 読めなければボタンで送れるように
        });
    }
    form.addEventListener("input", function (e) {
      var target = e.target;
      if (target.type === "range") {
        var shown = form.querySelector('output[for="' + target.id + '"]');
        if (shown) shown.textContent = target.value;
      }
      if (target.name === "u") form.querySelector("select[name=c]").value = "8";
      clearTimeout(timer);
      timer = setTimeout(load, 160);
    });
  }

  // ナイトマーケット: ゲームがまだ見せていないカードは、ゲームと同じく 1 枚ずつか全部まとめてめくるまで伏せておく。
  // めくったものはそのナイトマーケットの間だけ覚える。
  var NIGHT = "val.night";

  function turned(key) {
    try {
      var value = JSON.parse(localStorage.getItem(NIGHT) || "{}");
      return value && value.key === key && Array.isArray(value.turned) ? value.turned : [];
    } catch (e) {
      return [];
    }
  }

  function night() {
    var shelf = document.querySelector(".night[data-night]");
    if (!shelf) return;
    var key = shelf.getAttribute("data-night");
    var all = shelf.querySelector(".flip-all");
    var cards = shelf.querySelectorAll(".item[data-flip]");
    function turn(card) {
      card.classList.remove("face-down");
      card.classList.add("turned");
      var button = card.querySelector(".flip");
      if (button) button.remove();
      var list = turned(key);
      list.push(card.getAttribute("data-flip"));
      try {
        localStorage.setItem(NIGHT, JSON.stringify({ key: key, turned: list }));
      } catch (e) {
        // 残さない: 次はまた伏せた状態
      }
      if (all) all.hidden = !shelf.querySelector(".face-down");
    }
    var list = turned(key);
    cards.forEach(function (card) {
      if (list.indexOf(card.getAttribute("data-flip")) >= 0) return;
      card.classList.add("face-down");
      var button = document.createElement("button");
      button.type = "button";
      button.className = "flip";
      button.textContent = (all && all.getAttribute("data-flip")) || "めくる";
      button.addEventListener("click", function () {
        turn(card);
      });
      card.appendChild(button);
    });
    if (all && shelf.querySelector(".face-down")) {
      all.hidden = false;
      all.querySelector("button").addEventListener("click", function () {
        shelf.querySelectorAll(".face-down").forEach(function (card) {
          turn(card);
        });
      });
    }
  }

  // プレイ中の持ち主の試合: 見えている間は数秒ごとにページを読み直す。
  // プレイヤーの「データを更新」: その部分をその場で頼み直す（スクロールはそのまま）。
  // JavaScript 無しではリンクでページまるごと読み直す。
  function readAgain() {
    var box = document.getElementById("player");
    if (!box) return;
    box.addEventListener("click", function (e) {
      var link = e.target.closest ? e.target.closest("a.refresh") : null;
      if (!link || !window.fetch || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      if (!link.getAttribute("href")) return; // もう頼んだ
      link.removeAttribute("href");
      link.textContent = link.getAttribute("data-busy");
      box.setAttribute("aria-busy", "true");
      load(box, link.getAttribute("data-part"), "");
    });
  }

  // 長いページの「ページの先頭へ」: 2 画面分下に行ったら出す。
  function toTop() {
    var button = document.querySelector(".to-top");
    if (!button) return;
    function check() {
      var far = window.scrollY > window.innerHeight * 2;
      if (button.hidden === far) button.hidden = !far;
    }
    addEventListener("scroll", check, { passive: true });
    check();
    button.addEventListener("click", function (e) {
      e.preventDefault();
      var still = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
      window.scrollTo({ top: 0, behavior: still ? "auto" : "smooth" });
      var skip = document.querySelector(".brand");
      if (skip) skip.focus({ preventScroll: true });
    });
  }

  // 先に取っておく絵（パーティーがマッチング中のエージェントの四角）
  // : エージェント選択でブラウザー自身の保存からすぐ出る。1 ページにつき 1 回ずつ頼む。
  var warmed = {};
  function warm(addresses) {
    (addresses || []).forEach(function (address) {
      address = ownPicture(address);
      if (!address || warmed[address]) return;
      var picture = new Image();
      warmed[address] = picture; // 読み込み終わるまで持つ
      picture.decoding = "async";
      picture.src = address;
    });
  }

  // ``box`` の中で開いているポップオーバーの id（無い、または :popover-open を知らないブラウザーでは ""）。
  function openPopover(box) {
    try {
      var open = box.querySelector("[popover]:popover-open");
      return open ? open.id : "";
    } catch (error) {
      return "";
    }
  }

  // ``fresh``（同じ部分を読み直したもの）で変わったところを ``old`` に入れる。
  // 残る要素はそのまま: 出している絵は作り直さず（エージェントの四角が確認のたびに点滅して取り直されていた）、
  // ボタンはフォーカスを保つ。子はタグ・id・最初のクラス・ラベルで対応させ、残りは足すか取り除く。
  function morph(old, fresh) {
    function key(node) {
      return node.nodeType === 1
        ? node.nodeName +
            "#" +
            node.id +
            "." +
            (node.classList[0] || "") +
            "@" +
            (node.getAttribute("aria-labelledby") || "")
        : "#" + node.nodeType;
    }
    var a = old.firstChild;
    var b = fresh.firstChild;
    while (b) {
      var next = b.nextSibling;
      var wanted = key(b);
      var match = a;
      while (match && key(match) !== wanted) match = match.nextSibling;
      if (!match) {
        old.insertBefore(b, a); // ここで新しく（a が null なら最後に）
      } else {
        if (match !== a) old.insertBefore(match, a);
        if (match.nodeType === 1) {
          Array.prototype.slice.call(match.attributes).forEach(function (attribute) {
            if (!b.hasAttribute(attribute.name)) match.removeAttribute(attribute.name);
          });
          Array.prototype.slice.call(b.attributes).forEach(function (attribute) {
            if (match.getAttribute(attribute.name) !== attribute.value)
              match.setAttribute(attribute.name, attribute.value);
          });
          morph(match, b);
        } else if (match.nodeValue !== b.nodeValue) {
          match.nodeValue = b.nodeValue;
        }
        a = match.nextSibling;
      }
      b = next;
    }
    while (a) {
      var gone = a;
      a = a.nextSibling;
      old.removeChild(gone);
    }
  }

  // PC アプリ（desktop.py）: PC の Riot Client がゲームの変化（試合成立、エージェント選択、ピック）
  // を瞬時にアプリに伝え、アプリがページに伝える（/live/next がそのとき、または 25 秒何も無ければ答える）
  // : ページは次の確認を待たずにすぐ読み直す。ウィンドウが隠れているか最小化されている間は何も聞かない。
  // サイトにはこのアドレスが無く、何も起きない。
  function pushed(address, version, changed) {
    if (!address || !window.fetch) return;
    var waiting = false;
    function wait() {
      if (waiting || document.visibilityState !== "visible") return;
      waiting = true;
      fetch(address + "?after=" + encodeURIComponent(version), {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
        cache: "no-store",
      })
        .then(function (answer) {
          return answer.ok ? answer.json() : null;
        })
        .then(function (found) {
          waiting = false;
          if (!found) return setTimeout(wait, 10000);
          if (String(found.version) !== String(version)) {
            version = found.version;
            changed();
          }
          // イベントの集中（エージェント選択でのピック）でも、ページを読むのは 1 秒に数回まで
          setTimeout(wait, 250);
        })
        .catch(function () {
          waiting = false;
          setTimeout(wait, 10000);
        });
    }
    document.addEventListener("visibilitychange", wait);
    wait();
  }

  // /live は裏で読み直し（その時に必要な頻度で: 試合が見つかったら毎秒）、
  // 変わったところだけ差し込む: 再読み込みしないので、スクロール、メニューで選んだモード、フォーカスのあるボタン、
  // 絵はそのまま。ボタン（キュー、ピック、ロック）も同じように送り、答え（押したあとのページと説明）をすぐ差し込む。
  // ボタンを押している途中やモードのメニューが開いている間はしない。スクリプト無しでは、
  // ボタンは今までどおりページを送る。
  function refresh() {
    var box = document.querySelector("[data-refresh]");
    if (!box || !window.fetch || !window.DOMParser) return;
    var timer = null;
    var asking = false;
    var again = false; // ページを読んでいる間にゲームが変わった: もう 1 回読む
    var sending = false;
    var pressed = 0; // ボタンを押し下げた時刻（終わらない押下があっても 3 秒後には何も止めない）
    var last = box.innerHTML;

    function pressing() {
      return pressed > 0 && Date.now() - pressed < 3000;
    }

    function later() {
      clearTimeout(timer);
      timer = setTimeout(ask, Math.max(1, Number(box.getAttribute("data-refresh")) || 10) * 1000);
    }

    // フォーカスがあったボタン、または新しい部分の同じもの（名前と値）
    function twin(old) {
      if (box.contains(old)) return old;
      var found = null;
      box.querySelectorAll("button[name]").forEach(function (button) {
        if (!found && old.name && button.name === old.name && button.value === old.value) found = button;
      });
      return found;
    }

    function put(text) {
      var fresh = new DOMParser().parseFromString(text, "text/html").querySelector("[data-refresh]");
      if (!fresh) return false;
      ["data-refresh", "data-live-phase", "data-live-words", "data-warm"].forEach(function (name) {
        box.setAttribute(name, fresh.getAttribute(name) || "");
      });
      warm((fresh.getAttribute("data-warm") || "").split(" "));
      if (fresh.innerHTML === last) return true;
      last = fresh.innerHTML;
      // メニューで選んだがまだ始めていないモードは保つ
      var chosen = {};
      box.querySelectorAll("select[name]").forEach(function (select) {
        var start = select.querySelector("option[selected]");
        if (start && select.value !== start.value) chosen[select.name] = select.value;
      });
      var focused = document.activeElement;
      var left = window.scrollX;
      var top = window.scrollY;
      var shown = openPopover(box);
      morph(box, fresh);
      window.scrollTo(left, top);
      // 開いていた根拠（サブ垢の推定）: 差し込みで要素が動くと閉じる。見ている間は開いたままに
      var again = shown && document.getElementById(shown);
      if (again && again.showPopover && !openPopover(box)) again.showPopover();
      box.querySelectorAll("select[name]").forEach(function (select) {
        if (chosen[select.name] && select.querySelector('option[value="' + chosen[select.name] + '"]'))
          select.value = chosen[select.name];
      });
      var twinned =
        focused && focused.tagName === "BUTTON" && document.activeElement !== focused ? twin(focused) : null;
      if (twinned) twinned.focus({ preventScroll: true });
      document.dispatchEvent(new CustomEvent("val:refreshed"));
      return true;
    }

    function ask() {
      clearTimeout(timer);
      if (asking || document.visibilityState !== "visible") return;
      if (sending || pressing() || box.querySelector("select:focus")) return later();
      asking = true;
      fetch(location.href, { credentials: "same-origin", headers: { Accept: "text/html" }, cache: "no-store" })
        .then(function (answer) {
          return answer.text();
        })
        .then(function (text) {
          if (!sending && !pressing()) put(text);
        })
        .catch(function () {})
        .then(function () {
          asking = false;
          if (again) {
            again = false;
            ask();
          } else later();
        });
    }

    box.addEventListener("pointerdown", function () {
      pressed = Date.now();
    });
    ["pointerup", "pointercancel"].forEach(function (name) {
      document.addEventListener(name, function () {
        pressed = 0;
      });
    });

    document.addEventListener("submit", function (event) {
      var form = event.target;
      if (!form.matches || !form.matches(".live-act") || !box.contains(form)) return;
      event.preventDefault();
      if (sending) return;
      sending = true;
      var data = new FormData(form);
      var button = event.submitter;
      if (button && button.name) data.append(button.name, button.value);
      form.querySelectorAll("button").forEach(function (each) {
        each.disabled = true;
      });
      form.setAttribute("aria-busy", "true");
      fetch(form.action, { method: "POST", body: data, credentials: "same-origin" })
        .then(function (answer) {
          return answer.text().then(function (text) {
            if (!put(text)) throw new Error("no page"); // 断られた、Riot が混んでいるのも /live のページ
          });
        })
        .catch(function () {
          location.reload();
        })
        .then(function () {
          sending = false;
          later();
        });
    });

    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") ask();
    });
    warm((box.getAttribute("data-warm") || "").split(" "));
    later();
    pushed(box.getAttribute("data-push"), box.getAttribute("data-push-version"), function () {
      if (asking) again = true;
      else ask();
    });
  }

  // PC アプリの自動更新（update.py）: ボタンは裏で送り、お知らせに進み具合を出す。進んでいる間は毎秒聞き、
  // アプリが閉じて新しいビルドとして開くまで。スクリプト無しではボタンがフォームを送り、設定ページで伝える。
  // 試合中に止まったら「それでも更新する」: 誤って押さないよう、1 回目は文を出してボタンを「はい」に変えるだけ。
  function updating() {
    var box = document.querySelector("[data-update]");
    if (!box || !window.fetch) return;
    var form = box.querySelector("form");
    var button = form ? form.querySelector("button") : null;
    var said = box.querySelector("[data-update-said]");
    var force = form ? form.querySelector(".update-force") : null;
    var label = force ? force.textContent : "";
    var armed = false;
    var timer = null;
    var disarm = null;
    function arm(on) {
      armed = on;
      clearTimeout(disarm);
      if (!force) return;
      force.textContent = on ? force.getAttribute("data-yes") : label;
      if (on) {
        if (said) {
          said.textContent = force.getAttribute("data-confirm");
          said.hidden = false;
          said.classList.remove("failed");
        }
        disarm = setTimeout(function () {
          arm(false);
        }, 10000);
      }
    }
    function show(found) {
      if (!found) return;
      arm(false);
      if (said) {
        said.textContent = found.words || "";
        said.hidden = !found.words;
        said.classList.toggle("failed", !!found.failed);
      }
      if (button) {
        button.disabled = !!found.busy;
        if (found.button) button.textContent = found.button;
      }
      if (force) force.hidden = !found.force || !!found.busy;
      clearTimeout(timer);
      if (found.busy) timer = setTimeout(ask, 1000);
    }
    function read(answer) {
      return answer.ok ? answer.json() : null;
    }
    function ask() {
      fetch(box.getAttribute("data-update"), {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
        cache: "no-store",
      })
        .then(read)
        .then(show)
        .catch(function () {
          // アプリが閉じて新しいビルドとして開くところ: もう聞くことは無い
        });
    }
    if (form)
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var forced = !!force && event.submitter === force;
        if (forced && !armed) {
          arm(true);
          return;
        }
        arm(false);
        if (button) button.disabled = true;
        if (force) force.hidden = true;
        var body = new FormData(form);
        if (forced) body.set("force", "1");
        fetch(form.action, {
          method: "POST",
          body: body,
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        })
          .then(read)
          .then(function (found) {
            if (found) show(found);
            else location.reload(); // 断られた（フォームのトークンが古い）: 今のページのまま
          })
          .catch(function () {
            if (button) button.disabled = false;
            if (force && forced) force.hidden = false;
          });
      });
    if (box.hasAttribute("data-busy")) ask();
  }

  // 持ち主のコレクションはタブのアイテムを全部一度に出す: 入力に合わせて名前を絞る。
  function finder() {
    var input = document.getElementById("find");
    if (!input) return;
    input.parentNode.hidden = false;
    function narrow() {
      var words = input.value.trim().toLowerCase();
      document.querySelectorAll("[data-name]").forEach(function (item) {
        item.hidden = words !== "" && item.getAttribute("data-name").indexOf(words) < 0;
      });
      document.querySelectorAll("[data-group]").forEach(function (group) {
        // 絞るものの無いグループ（空なら自分でそう言う）は残す
        group.hidden = words !== "" && !group.querySelector("[data-name]:not([hidden])");
      });
    }
    input.addEventListener("input", narrow);
    // 裏で読み直した一覧（PC アプリのフレンド）も絞ったまま
    document.addEventListener("val:refreshed", function () {
      if (input.value.trim()) narrow();
    });
  }

  // コレクションからの装備ではページを動かさない: フォームは裏で送り、一覧を答えのもの（同じページで、
  // 新しい見た目に印）で置き換える。スクリプト無しではページを読み直し、同じ武器に戻る。
  function wearInPlace() {
    if (!window.fetch || !window.DOMParser || !document.querySelector(".equip-form")) return;
    var busy = false;
    // 装備後の説明: 読めるだけの長さ（断られたときは長め。タップで閉じる）、再読み込みではもう出さない
    function fade(said) {
      if (!said) return;
      setTimeout(
        function () {
          said.remove();
        },
        said.classList.contains("ok") ? Math.max(4000, said.textContent.length * 100) : 15000,
      );
      said.addEventListener("click", function () {
        said.remove();
      });
      var address = new URL(location.href);
      address.searchParams.delete("equip");
      address.searchParams.delete("riot");
      history.replaceState(null, "", address.pathname + address.search + address.hash);
    }
    fade(document.querySelector(".equip-said"));
    document.addEventListener("submit", function (event) {
      var form = event.target;
      var button = event.submitter;
      if (!form.matches || !form.matches(".equip-form") || !button || !button.name) return;
      event.preventDefault();
      if (busy) return;
      busy = true;
      var data = new FormData(form);
      data.append(button.name, button.value);
      button.disabled = true;
      fetch(form.action, { method: "POST", body: data, credentials: "same-origin" })
        .then(function (answer) {
          return answer.text().then(function (text) {
            var now = document.getElementById("owned");
            var fresh = new DOMParser().parseFromString(text, "text/html").getElementById("owned");
            if (!answer.ok || !now || !fresh) throw new Error("no list");
            var left = window.scrollX;
            var top = window.scrollY;
            now.replaceWith(fresh);
            window.scrollTo(left, top);
            var address = new URL(answer.url);
            history.replaceState(null, "", address.pathname + address.search + location.hash);
            var find = document.getElementById("find");
            if (find && find.value) find.dispatchEvent(new Event("input"));
            fade(fresh.querySelector(".equip-said"));
          });
        })
        .catch(function () {
          location.reload();
        })
        .then(function () {
          busy = false;
        });
    });
  }

  // 全ページでの持ち主のゲーム: ヘッダーのライブタブに状態を出し（点: メニュー、マッチング中、エージェント選択、試合）
  // 、エージェント選択が始まったらピックへの道を示す説明を出す。/live 自体は数秒ごとに読み直す（refresh）ので、
  // そこではページが状態を出し、何も聞かない。
  function liveWatch() {
    var tab = document.querySelector("[data-live-state]");
    if (!tab) return;
    // ページの言語の文（base.html）: エージェント選択が始まった、ライブでピック、閉じる、ライブ（{state}）
    var said = (tab.getAttribute("data-live-said") || "").split("|");
    var SAID = {
      began: said[0] || "エージェント選択が始まりました",
      pick: said[1] || "ライブで選ぶ",
      close: said[2] || "閉じる",
      label: said[3] || "ライブ（{state}）",
      found: said[4] || "試合が見つかりました",
    };
    var FOUND = 60000; // 試合成立のときに説明を閉じたら、その試合のエージェント選択でも閉じたまま
    var STOP = { nologin: true, signedout: true, badpaste: true };
    var TOLD = "val.live.told";
    var SWITCHED = "val.live.switched";
    var SWITCH_KEEP = 150000; // 試合成立後のエージェント選択（85 秒）: その間はもう切り替えない
    var page = document.querySelector("[data-live-phase]");
    var timer = null;
    var asking = false;
    var again = false;

    function told(match) {
      try {
        if (match) sessionStorage.setItem(TOLD, match);
        return sessionStorage.getItem(TOLD) || "";
      } catch (e) {
        return "";
      }
    }

    // PC アプリ（設定でオフにしていなければ）: 試合が成立したらウィンドウが自分でライブに行く。
    // 1 試合 1 回（エージェント選択の間に持ち主がほかのページに戻ってもよい）。ウィンドウは前面に出さない。
    function switchToLive(state) {
      if (!document.body.classList.contains("app") || page) return false;
      if (state.phase !== "found" && state.phase !== "pregame") return false;
      if (pref("val.live.switch") === "off") return false;
      var key = state.match || "found";
      var was;
      try {
        was = JSON.parse(sessionStorage.getItem(SWITCHED) || "{}") || {};
      } catch (e) {
        was = {};
      }
      var recent = was.key === "found" && Date.now() - Number(was.at || 0) < SWITCH_KEEP;
      var keep = function (value) {
        try {
          sessionStorage.setItem(SWITCHED, JSON.stringify({ key: value, at: Date.now() }));
        } catch (e) {
          /* not kept: switched once more at most */
        }
      };
      if (was.key === key || recent) {
        if (recent && state.match) keep(state.match);
        return false;
      }
      keep(key);
      location.assign(tab.getAttribute("href"));
      return true;
    }

    // 試合成立の瞬間（ゲームの 5 秒カウント）からエージェント選択の間の説明
    function note(state) {
      if (switchToLive(state)) return;
      var box = document.getElementById("live-alert");
      var was = told();
      var closed = was.indexOf("found@") === 0 && Date.now() - Number(was.slice(6)) < FOUND;
      if (closed && state.match) told(state.match); // 試合成立のときに閉じた: このエージェント選択のもの
      if (
        (state.phase !== "found" && state.phase !== "pregame") ||
        page ||
        closed ||
        (state.match && was === state.match)
      ) {
        if (box) box.remove();
        return;
      }
      var wide = /^(ja|zh)/.test(document.documentElement.lang); // 日本語と中国語は全角の括弧
      var words = (state.phase === "found" ? SAID.found : SAID.began) + "|";
      if (state.map) words += wide ? "（" + state.map + "）" : " (" + state.map + ")";
      if (box) {
        if (box.getAttribute("data-words") !== words) {
          box.setAttribute("data-words", words);
          box.querySelector("strong").textContent = words.split("|")[0];
          box.querySelector("span").textContent = words.split("|")[1];
        }
        return;
      }
      box = document.createElement("div");
      box.id = "live-alert";
      box.className = "live-alert";
      box.setAttribute("role", "status");
      box.setAttribute("data-words", words);
      var line = document.createElement("p");
      var strong = document.createElement("strong");
      strong.textContent = words.split("|")[0];
      line.appendChild(strong);
      var where = document.createElement("span");
      where.textContent = words.split("|")[1];
      line.appendChild(where);
      var go = document.createElement("a");
      go.className = "button";
      go.href = tab.getAttribute("href");
      go.textContent = SAID.pick;
      var close = document.createElement("button");
      close.type = "button";
      close.className = "quiet";
      close.textContent = SAID.close;
      close.addEventListener("click", function () {
        var now = current;
        told(now.match || (now.phase === "found" ? "found@" + Date.now() : "seen"));
        box.remove();
      });
      box.appendChild(line);
      box.appendChild(go);
      box.appendChild(close);
      document.body.appendChild(box);
    }

    var current = {};

    function show(state) {
      current = state;
      tab.setAttribute("data-phase", state.phase || "off");
      tab.setAttribute("aria-label", state.words ? SAID.label.replace("{state}", state.words) : tab.textContent.trim());
      tab.title = state.words || "";
      // トップページの自分の枠もそう言う
      document.querySelectorAll("[data-live-text]").forEach(function (words) {
        if (state.words) words.textContent = state.words;
      });
      document.dispatchEvent(new CustomEvent("val:live", { detail: state })); // PC アプリのホーム（appHome）
      note(state);
    }

    function ask() {
      clearTimeout(timer);
      if (asking || document.visibilityState !== "visible") return;
      asking = true;
      fetch(tab.getAttribute("data-live-state"), {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      })
        .then(function (answer) {
          return answer.ok ? answer.json() : null;
        })
        .then(function (state) {
          asking = false;
          if (again) {
            again = false;
            return ask();
          }
          if (state) show(state);
          if (state && STOP[state.problem]) return;
          if (state) warm(state.icons);
          // その時に必要だとサーバーが言う頻度（試合が見つかったら毎秒）。無ければゲームが開いている間はこまめに、
          // 閉じていればたまに
          var every = state && Number(state.every) > 0 ? Number(state.every) * 1000 : 0;
          timer = setTimeout(ask, every || (state && state.phase ? 8000 : 30000));
        })
        .catch(function () {
          asking = false;
          timer = setTimeout(ask, 30000);
        });
    }

    if (page) {
      var here = function () {
        show({ phase: page.getAttribute("data-live-phase"), words: page.getAttribute("data-live-words") });
      };
      here();
      document.addEventListener("val:refreshed", here); // ページの新しい部分（refresh）
      return;
    }
    ask();
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") ask();
    });
    pushed(tab.getAttribute("data-live-push"), tab.getAttribute("data-push-version"), function () {
      if (asking) again = true;
      else ask();
    });
  }

  // このブラウザーに保存した選択（PC アプリの設定）: その値、選んだことが無ければ ""。
  function pref(key) {
    try {
      return localStorage.getItem(key) || "";
    } catch (e) {
      return "";
    }
  }
  // data-pref の付いた設定のチェックボックス: "off" にしていなければチェック、変えたら保存。
  function prefs() {
    document.querySelectorAll("input[data-pref]").forEach(function (box) {
      var key = box.getAttribute("data-pref");
      box.checked = pref(key) !== "off";
      box.addEventListener("change", function () {
        try {
          if (box.checked) localStorage.removeItem(key);
          else localStorage.setItem(key, "off");
        } catch (e) {
          /* not kept */
        }
      });
    });
  }

  // PC アプリ（body.app、desktop.py）: ウィンドウにはブラウザーのバーが無く、ブラウザーのキーも効かず、
  // 中で開いたほかのサイトのページからは戻る手段が無い。戻る・進む・再読み込みをボタンとキー（Alt+←、Alt+→、F5、
  // Ctrl+R）にし、ほかのサイトのリンクは既定のブラウザーで開く（新しいウィンドウのアドレスもそちらへ）。
  function desktopApp() {
    if (!document.body.classList.contains("app")) return;
    document.querySelectorAll("[data-go]").forEach(function (button) {
      var go = button.getAttribute("data-go");
      if (go === "back" && history.length < 2) button.disabled = true;
      button.addEventListener("click", function () {
        if (go === "back") history.back();
        else if (go === "forward") history.forward();
        else location.reload();
      });
    });
    // Ctrl+1〜: ヘッダーのタブの順、Ctrl+,: 設定（Windows のアプリと同じ）
    var tabs = document.querySelectorAll(".tabs > a[href]");
    var settings = document.querySelector("a.app-settings:not([data-own])"); // Hangar では Ctrl+, はアプリの設定
    document.addEventListener("keydown", function (e) {
      var ctrl = (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey;
      var number = ctrl && /^[1-9]$/.test(e.key) ? tabs[Number(e.key) - 1] : null;
      if (e.altKey && e.key === "ArrowLeft") history.back();
      else if (e.altKey && e.key === "ArrowRight") history.forward();
      else if (e.key === "F5" || (ctrl && (e.key === "r" || e.key === "R"))) location.reload();
      else if (number) location.assign(number.href);
      else if (ctrl && e.key === "," && settings) location.assign(settings.href);
      else return;
      e.preventDefault();
    });
    savePrefs();
    document.addEventListener(
      "click",
      function (e) {
        var link = e.target.closest ? e.target.closest("a[href]") : null;
        if (!link || link.hasAttribute("download")) return;
        var address;
        try {
          address = new URL(link.href, location.href);
        } catch (err) {
          return;
        }
        if (address.origin === location.origin || !/^https?:$/.test(address.protocol)) return;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
      },
      true,
    );
  }

  // 設定の「PC アプリ」: チェックを変えたらその場で保存（アプリの設定はふつう押した瞬間に効く。「保存」を押し忘れて
  // 通知が来ないことが無いように）。答えのページの「保存しました」かエラーをボタンの横に出す。保存ボタンは隠す。
  function savePrefs() {
    var form = document.querySelector("form.app-prefs");
    if (!form || !window.fetch || !window.FormData || !window.DOMParser) return;
    var save = form.querySelector('button[name="do"][value="app"]');
    var said = document.createElement("span");
    said.className = "prefs-said";
    said.setAttribute("role", "status");
    if (save) {
      save.hidden = true;
      save.parentNode.appendChild(said);
    } else form.appendChild(said);
    var sending = null;
    form.addEventListener("change", function (e) {
      if (!e.target.matches || !e.target.matches('input[type="checkbox"][name]')) return;
      var body = new FormData(form);
      body.set("do", "app");
      said.textContent = "";
      var mine = (sending = fetch(location.pathname, { method: "POST", body: body, credentials: "same-origin" })
        .then(function (answer) {
          return answer.text();
        })
        .then(function (text) {
          if (mine !== sending) return;
          var page = new DOMParser().parseFromString(text, "text/html");
          var told = page.querySelector('.problem[role="alert"], .done[role="status"]');
          said.textContent = told ? told.textContent.trim() : "";
          said.classList.toggle("no", Boolean(told && told.classList.contains("problem")));
          // 断られた（スタートアップに登録できない）: チェックをページの答えに戻す
          var back = page.querySelector('form.app-prefs input[name="' + e.target.name + '"]');
          if (back) e.target.checked = back.checked;
        })
        .catch(function () {
          if (mine === sending) location.reload();
        }));
    });
  }

  // 移動中のページ: 待ちが感じられるくらい長くなったら上に細いバー（html.leaving、app.css）。
  // PC アプリのウィンドウには回るブラウザーのタブが無く、バーが無いと遅いページは押しても何も起きなかったように見える。
  // サイトのほかのページへ行くリンクとフォーム、アプリ自身の戻る・進む・再読み込みが対象。
  // ほかで開くものや保存するものは対象外。このページがまた表示されたら（戻る）バーは消え、
  // LEFT_ALONE ms 後にも自分で消える（保存するファイルだった答えはページをそのままにする）。
  var LEAVING = 150;
  var LEFT_ALONE = 12000;
  function leaving() {
    var root = document.documentElement;
    var timers = [];
    function stop() {
      timers.forEach(clearTimeout);
      timers = [];
      root.classList.remove("leaving");
    }
    function start() {
      stop();
      timers.push(
        setTimeout(function () {
          root.classList.add("leaving");
        }, LEAVING),
        setTimeout(stop, LEFT_ALONE),
      );
    }
    document.addEventListener("click", function (e) {
      if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
      var target = e.target.closest ? e.target.closest("a[href], [data-go]") : null;
      if (!target) return;
      if (target.hasAttribute("data-go")) {
        if (!target.disabled) start();
        return;
      }
      if (target.target === "_blank" || target.hasAttribute("download")) return;
      var address;
      try {
        address = new URL(target.href, location.href);
      } catch (err) {
        return;
      }
      if (address.origin !== location.origin) return;
      if (address.pathname === location.pathname && address.search === location.search) return; // このページの中の場所
      // ページ自身のハンドラーの後: そこが自分で（その場で）答えるリンクはどこにも行かない
      setTimeout(function () {
        if (!e.defaultPrevented) start();
      }, 0);
    });
    document.addEventListener("submit", function (e) {
      if (e.target.target === "_blank") return;
      setTimeout(function () {
        if (!e.defaultPrevented) start();
      }, 0);
    });
    addEventListener("pageshow", stop);
  }

  // スマホ: 画面のキーボードが出ている間は、下のタブバーがその上に乗らないように隠す。入力欄にカーソルがあるだけでは
  // 隠さない: PC の細いウィンドウや、キーボードを閉じたスマホで、タブ（サイト一覧やホームへの道）が消えてしまう。
  function typing() {
    var seen = window.visualViewport;
    var whole = 0;
    var wide = 0;
    function look() {
      if (innerWidth !== wide) whole = 0; // 向きを変えた
      wide = innerWidth;
      whole = Math.max(whole, innerHeight, seen.height);
      var at = document.activeElement;
      var up = at && at.matches("input, textarea") && whole - seen.height > 120 && seen.scale < 1.01;
      document.body.classList.toggle("typing", Boolean(up));
    }
    if (seen && matchMedia("(pointer: coarse)").matches) {
      look();
      seen.addEventListener("resize", look);
      document.addEventListener("focusin", look);
      document.addEventListener("focusout", function () {
        document.body.classList.remove("typing");
      });
    }
    // "/" でページの検索ボックスへ（GitHub や YouTube と同じ）。もう入力中なら何もしない。
    // 検索ボックスの無いページからは検索ページのものへ。PC アプリの Ctrl+K はコマンドパレット（palette）。
    document.addEventListener("keydown", function (e) {
      var slash = e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey;
      if (!slash || e.target.closest("input, textarea, select")) return;
      var box = document.querySelector("form.search input:not([type=hidden])");
      var brand = document.querySelector("a.brand");
      if (!box && !brand) return;
      e.preventDefault();
      if (box) {
        box.focus();
        box.select();
      } else {
        location.href = brand.href.split("#")[0] + "#q";
      }
    });
    var asked = location.hash === "#q" && document.getElementById("q");
    if (asked) asked.focus();
  }

  // ページの中へのリンク（戦績の「本垢 91%」→ #smurf など）の先がたたんだ <details> なら開く。
  // 戦績の部分はあとから差し込まれるので、押したときに探す。
  function openTarget(hash) {
    var id = (hash || "").slice(1);
    if (!id) return;
    var box = document.getElementById(decodeURIComponent(id));
    if (box && box.tagName === "DETAILS") box.open = true;
  }
  // 分析ページの目標（このブラウザーにだけ、プレイヤーごとに保存）: 数値と目標、いまの値からの進み具合。
  var GOALS = "val.goals";
  var GOAL_MAX = 8;
  function goals() {
    var box = document.getElementById("goals");
    var form = document.getElementById("goal-form");
    var list = document.getElementById("goal-list");
    if (!box || !form || !list) return;
    var data;
    try {
      data = JSON.parse(box.getAttribute("data-goals") || "{}");
    } catch (e) {
      return;
    }
    var names = {};
    Array.prototype.forEach.call(form.elements.stat.options, function (option) {
      names[option.value] = option.textContent;
    });
    function saved() {
      try {
        var all = JSON.parse(localStorage.getItem(GOALS) || "{}");
        return all && typeof all === "object" && !Array.isArray(all) ? all : {};
      } catch (e) {
        return {};
      }
    }
    function mine() {
      var found = saved()[data.player];
      return Array.isArray(found)
        ? found.filter(function (goal) {
            return goal && names[goal.stat] && typeof goal.target === "number" && isFinite(goal.target);
          })
        : [];
    }
    function keep(listed) {
      var all = saved();
      if (listed.length) all[data.player] = listed.slice(0, GOAL_MAX);
      else delete all[data.player];
      try {
        localStorage.setItem(GOALS, JSON.stringify(all));
      } catch (e) {
        // 保存できない（プライベートブラウズなど）: 画面にだけ残る
      }
    }
    function draw() {
      list.textContent = "";
      mine().forEach(function (goal, number) {
        var now = data.now[goal.stat];
        var item = document.createElement("li");
        var label = document.createElement("strong");
        label.textContent = names[goal.stat] + " " + goal.target;
        item.appendChild(label);
        var meter = document.createElement("meter");
        meter.min = 0;
        meter.max = goal.target || 1;
        meter.value = typeof now === "number" ? Math.min(now, goal.target) : 0;
        item.appendChild(meter);
        var said = document.createElement("small");
        said.textContent = typeof now === "number" ? String(now) + " / " + goal.target : "–";
        item.appendChild(said);
        if (typeof now === "number" && now >= goal.target) {
          var done = document.createElement("span");
          done.className = "done";
          done.textContent = box.getAttribute("data-done");
          item.appendChild(done);
        }
        var remove = document.createElement("button");
        remove.type = "button";
        remove.className = "button quiet";
        remove.textContent = box.getAttribute("data-remove");
        remove.addEventListener("click", function () {
          var listed = mine();
          listed.splice(number, 1);
          keep(listed);
          draw();
        });
        item.appendChild(remove);
        list.appendChild(item);
      });
    }
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var target = parseFloat(form.elements.target.value);
      if (!isFinite(target) || target < 0) return;
      var listed = mine().filter(function (goal) {
        return goal.stat !== form.elements.stat.value;
      });
      listed.unshift({ stat: form.elements.stat.value, target: target });
      keep(listed);
      form.elements.target.value = "";
      draw();
    });
    box.hidden = false;
    draw();
  }
  // 入力の保存（感度変換など）: ページのフォームの値に名前を付けて、このブラウザーに保存し、押すとその値で開く。
  var PRESETS = "val.presets";
  var PRESET_MAX = 10;
  function presets() {
    var box = document.getElementById("presets");
    if (!box) return;
    var form = document.querySelector(box.getAttribute("data-form") || "");
    var own = box.querySelector(".preset-form");
    var list = box.querySelector(".preset-list");
    if (!form || !own || !list) return;
    var kind = box.getAttribute("data-kind");
    var fields = (box.getAttribute("data-fields") || "").split(" ");
    function all() {
      try {
        var found = JSON.parse(localStorage.getItem(PRESETS) || "{}");
        return found && typeof found === "object" && !Array.isArray(found) ? found : {};
      } catch (e) {
        return {};
      }
    }
    function mine() {
      var found = all()[kind];
      return Array.isArray(found)
        ? found.filter(function (item) {
            return item && typeof item.name === "string" && item.values && typeof item.values === "object";
          })
        : [];
    }
    function keep(listed) {
      var saved = all();
      saved[kind] = listed.slice(0, PRESET_MAX);
      try {
        localStorage.setItem(PRESETS, JSON.stringify(saved));
      } catch (e) {
        // 保存できない: 何もしない
      }
    }
    function draw() {
      list.textContent = "";
      mine().forEach(function (item, number) {
        var row = document.createElement("li");
        var open = document.createElement("a");
        var query = new URLSearchParams();
        fields.forEach(function (field) {
          if (typeof item.values[field] === "string" && item.values[field]) query.set(field, item.values[field]);
        });
        open.href = form.getAttribute("action") + "?" + query.toString();
        open.textContent = item.name;
        row.appendChild(open);
        var remove = document.createElement("button");
        remove.type = "button";
        remove.className = "button quiet";
        remove.textContent = box.getAttribute("data-remove");
        remove.addEventListener("click", function () {
          var listed = mine();
          listed.splice(number, 1);
          keep(listed);
          draw();
        });
        row.appendChild(remove);
        list.appendChild(row);
      });
    }
    own.addEventListener("submit", function (e) {
      e.preventDefault();
      var values = {};
      fields.forEach(function (field) {
        if (form.elements[field]) values[field] = String(form.elements[field].value).slice(0, 40);
      });
      var name = own.elements.name.value.trim().slice(0, 30);
      if (!name) return;
      var listed = mine().filter(function (item) {
        return item.name !== name;
      });
      listed.unshift({ name: name, values: values });
      keep(listed);
      own.elements.name.value = "";
      draw();
    });
    draw();
  }
  function targets() {
    document.addEventListener("click", function (e) {
      var link = e.target.closest && e.target.closest('a[href^="#"]');
      if (link) openTarget(link.getAttribute("href"));
    });
    addEventListener("hashchange", function () {
      openTarget(location.hash);
    });
    openTarget(location.hash);
  }

  // PC アプリのホーム（app_home.html）: ゲームとフレンドの今（/home/part）を描いたあとに読み、見えている間は
  // ゲームの状態が変わったとき（ヘッダーのライブタブが聞いたもの: val:live）と HOME_EVERY ごとに読み直す。
  // 変わったところだけ差し込む（morph）: 絵は取り直さない。隠れているか最小化されたウィンドウは何も聞かない。
  var HOME_EVERY = 30000;
  function appHome() {
    var box = document.querySelector("[data-home]");
    if (!box || !window.fetch) return;
    var address = box.getAttribute("data-home");
    var timer = null;
    var asking = false;
    var phase = null;
    function ask() {
      clearTimeout(timer);
      if (asking || document.visibilityState !== "visible") return;
      asking = true;
      fetch(address, { headers: { Accept: "text/html" }, credentials: "same-origin", cache: "no-store" })
        .then(function (answer) {
          if (!answer.ok) throw new Error(String(answer.status));
          return answer.text();
        })
        .then(function (html) {
          var fresh = document.createElement("template");
          fresh.innerHTML = html; // こちらのサーバーの部分。テンプレートでエスケープ済み
          if (box.hasAttribute("aria-busy")) {
            box.replaceChildren(fresh.content);
            box.removeAttribute("aria-busy");
          } else morph(box, fresh.content);
          times();
        })
        .catch(function () {
          box.removeAttribute("aria-busy");
        })
        .then(function () {
          asking = false;
          timer = setTimeout(ask, HOME_EVERY);
        });
    }
    document.addEventListener("val:live", function (e) {
      var now = e.detail.phase || "";
      if (phase !== null && now !== phase) ask();
      phase = now;
    });
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") ask();
    });
    ask();
  }

  // PC アプリのコマンドパレット（Ctrl+K）: ページ（base.html の <template id="palette">）、このアプリで保存した
  // お気に入りと最近見たプレイヤー、打った Riot ID の検索、いくつかの操作を 1 つの欄から。
  // ↑↓ で選び Enter で開く、Esc か外を押して閉じる。初めて開くまで何も作らない。
  var PALETTE_MAX = 40;
  function palette() {
    var source = document.getElementById("palette");
    if (!source || !window.HTMLDialogElement) return;
    var words = (source.getAttribute("data-words") || "").split("|");
    var heads = { page: words[3], person: words[4], act: words[5], game: words[7] };
    var dialog = null;
    var input = null;
    var list = null;
    var pages = [];
    var shown = [];
    var active = 0;
    var game = []; // エージェント・マップ・武器・スキンなど、打った言葉に合うもの（サーバーの find.py）
    var gameFor = "";
    var preparing = false; // 初めて開いた直後: 名前の一覧がまだできていない
    var gameTimer = null;

    function folded(text) {
      return text.toLocaleLowerCase().normalize("NFKC").replace(/\s+/g, "");
    }

    // kind: page・person・search・game（href へ移動）、act（操作の名前）
    function entry(kind, target, label, more) {
      return { kind: kind, target: target, label: label, more: more, key: folded(label + more) };
    }

    function people() {
      var seen = {};
      var base = source.getAttribute("data-base");
      return read(FAVORITES)
        .concat(read(RECENT))
        .filter(function (p) {
          var id = (p.name + "#" + p.tag).toLowerCase();
          if (seen[id]) return false;
          seen[id] = true;
          return true;
        })
        .map(function (p) {
          var href = base + encodeURIComponent(p.name) + "/" + encodeURIComponent(p.tag);
          return entry("person", href, p.name, "#" + p.tag);
        });
    }

    function draw() {
      var asked = folded(input.value);
      var typed = input.value.trim();
      shown = people()
        .concat(pages)
        .filter(function (item) {
          return !asked || item.key.indexOf(asked) !== -1;
        })
        .concat(gameFor === typed ? game : [])
        .slice(0, PALETTE_MAX);
      if (/[#＃]./.test(typed)) {
        var href = source.getAttribute("data-search") + "?q=" + encodeURIComponent(typed);
        shown.unshift(entry("search", href, (words[2] || "{id}").replace("{id}", typed), ""));
      }
      var waiting = asksGame(typed);
      if (!shown.length && waiting && !preparing) return; // 答えを待つ間は前の一覧のまま（「見つかりません」を一瞬出さない）
      var rows = [];
      var last = "";
      shown.forEach(function (item, index) {
        if (heads[item.kind] && item.kind !== last) {
          var head = document.createElement("li");
          head.className = "palette-head";
          head.setAttribute("role", "presentation");
          head.textContent = heads[item.kind];
          rows.push(head);
        }
        last = item.kind;
        var row = document.createElement("li");
        row.id = "palette-" + index;
        row.setAttribute("role", "option");
        row.setAttribute("data-i", String(index));
        var label = document.createElement("b");
        label.textContent = item.label;
        row.appendChild(label);
        if (item.more) {
          var more = document.createElement("small");
          more.textContent = item.more;
          row.appendChild(more);
        }
        rows.push(row);
      });
      if (!shown.length) {
        var none = document.createElement("li");
        none.className = "palette-none";
        none.setAttribute("role", "presentation");
        none.textContent = (waiting ? words[8] : words[1]) || "";
        rows.push(none);
      }
      list.replaceChildren.apply(list, rows);
      mark();
    }

    function asksGame(typed) {
      return typed.length > 1 && typed !== gameFor && !/[#＃]/.test(typed);
    }

    // 打つ手が止まったらゲームの名前も聞く。ページの名前（pages）と同じものは出さない
    function askGame() {
      clearTimeout(gameTimer);
      var typed = input.value.trim();
      if (!asksGame(typed)) return;
      function ask() {
        fetch(source.getAttribute("data-find") + "?q=" + encodeURIComponent(typed), { credentials: "same-origin" })
          .then(function (answer) {
            return answer.ok ? answer.json() : {};
          })
          .catch(function () {
            return {};
          })
          .then(function (said) {
            if (input.value.trim() !== typed) return;
            var known = pages.map(address);
            game = (said.found || [])
              .map(function (item) {
                return entry("game", item[1], item[0], item[2]);
              })
              .filter(function (item) {
                return known.indexOf(address(item)) === -1;
              });
            preparing = said.ready === false;
            if (preparing) gameTimer = setTimeout(ask, 1000);
            else gameFor = typed;
            draw();
          });
      }
      gameTimer = setTimeout(ask, 120);
    }

    function address(item) {
      return new URL(item.target, location.href).href;
    }

    function mark() {
      var was = list.querySelector("[aria-selected]");
      if (was) was.removeAttribute("aria-selected");
      var row = document.getElementById("palette-" + active);
      if (!row) return input.removeAttribute("aria-activedescendant");
      row.setAttribute("aria-selected", "true");
      input.setAttribute("aria-activedescendant", row.id);
      row.scrollIntoView({ block: "nearest" });
    }

    function go(item) {
      dialog.close();
      if (item.kind !== "act") return location.assign(item.target);
      if (item.target === "reload") location.reload();
      else if (item.target === "theme") {
        var theme = document.querySelector("button.theme");
        if (theme) theme.click();
      }
    }

    function build() {
      source.content.querySelectorAll("a, button").forEach(function (element) {
        var label = element.querySelector("b").textContent;
        var more = element.querySelector("small").textContent;
        var kind = element.tagName === "A" ? "page" : "act";
        pages.push(entry(kind, kind === "page" ? element.href : element.getAttribute("data-act"), label, more));
      });
      dialog = document.createElement("dialog");
      dialog.className = "palette";
      dialog.setAttribute("aria-label", words[0] || "");
      input = document.createElement("input");
      input.type = "text";
      input.placeholder = words[0] || "";
      input.autocomplete = "off";
      input.spellcheck = false;
      input.setAttribute("role", "combobox");
      input.setAttribute("aria-controls", "palette-list");
      input.setAttribute("aria-expanded", "true");
      list = document.createElement("ul");
      list.id = "palette-list";
      list.setAttribute("role", "listbox");
      var hint = document.createElement("p");
      hint.className = "palette-hint";
      hint.textContent = words[6] || "";
      dialog.append(input, list, hint);
      document.body.appendChild(dialog);
      input.addEventListener("input", function () {
        active = 0;
        draw();
        askGame();
      });
      input.addEventListener("keydown", function (e) {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          if (shown.length) active = (active + (e.key === "ArrowDown" ? 1 : shown.length - 1)) % shown.length;
          mark();
        } else if (e.key === "Enter") {
          if (shown[active]) go(shown[active]);
        } else return;
        e.preventDefault();
      });
      list.addEventListener("click", function (e) {
        var row = e.target.closest("li[data-i]");
        if (row) go(shown[Number(row.getAttribute("data-i"))]);
      });
      list.addEventListener("mousemove", function (e) {
        var row = e.target.closest("li[data-i]");
        if (!row || Number(row.getAttribute("data-i")) === active) return;
        active = Number(row.getAttribute("data-i"));
        mark();
      });
      dialog.addEventListener("click", function (e) {
        if (e.target === dialog) dialog.close(); // 外（背景）を押した
      });
    }

    function open() {
      if (!dialog) {
        build();
        fetch(source.getAttribute("data-find"), { credentials: "same-origin" }).catch(function () {}); // 作り始める
      }
      if (dialog.open) return dialog.close();
      input.value = "";
      active = 0;
      draw();
      dialog.showModal();
      input.focus();
    }

    document.addEventListener("keydown", function (e) {
      if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || (e.key !== "k" && e.key !== "K")) return;
      e.preventDefault();
      open();
    });
    document.querySelectorAll("[data-palette]").forEach(function (button) {
      button.addEventListener("click", open);
    });
  }

  // PC アプリ: インターネットが切れたら上に 1 行（ページは前のまま）。戻ったら消して読み直す。
  function offline() {
    var bar = document.querySelector(".app-offline");
    if (!bar) return;
    function show() {
      bar.hidden = navigator.onLine !== false;
    }
    addEventListener("offline", show);
    addEventListener("online", function () {
      bar.hidden = true;
      location.reload();
    });
    show();
  }

  // PC アプリ: スクロールに結び付けた動き（app.css）を、画面に入ったときに一度だけ再生するものに替える。
  // ウィンドウはグラフィックカードを使わず、スクロールの間ずっと描き直すと CPU を使う（app.css の body.app.reveal）。
  // 見ているのは要素が画面に入ったかどうかだけで、入ったら見るのをやめる。
  var REVEAL = [
    ".me-links li",
    'main[data-page="tools"] .tool-grid li',
    ':is(main[data-page="tools"], main[data-page="help_page"], main[data-page="agents"], main[data-page="maps"], ' +
      'main[data-page="weapons"], main[data-page="changes_page"]) > section:not(.hero) > h2',
    ".note-line",
  ].join(",");
  function reveal() {
    var body = document.body;
    if (!body.classList.contains("app") || !window.IntersectionObserver || !window.matchMedia) return;
    if (!matchMedia("(prefers-reduced-motion: no-preference)").matches) return;
    var parts = document.querySelectorAll(REVEAL);
    if (!parts.length) return;
    var seen = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) return;
          entry.target.classList.add("shown");
          seen.unobserve(entry.target);
        });
      },
      { rootMargin: "0px 0px -6% 0px" },
    );
    parts.forEach(function (part) {
      seen.observe(part);
    });
    body.classList.add("reveal");
  }

  document.addEventListener("DOMContentLoaded", function () {
    desktopApp();
    palette();
    offline();
    appHome();
    reveal();
    leaving();
    prefs();
    part();
    chosen();
    sideways();
    acts();
    autoSubmit();
    profile();
    lists();
    syncPeople(false);
    times();
    days();
    share();
    rounds();
    listed();
    near();
    finder();
    wearInPlace();
    typing();
    parts();
    copies();
    countdowns();
    zone();
    teams();
    logos();
    night();
    refresh();
    updating();
    readAgain();
    toTop();
    liveWatch();
    mapPick();
    statCard();
    crosshairs();
    glue();
    targets();
    goals();
    presets();
  });
  addEventListener("storage", function (e) {
    if (e.key === FAVORITES || e.key === RECENT || e.key === null) lists();
  });
  addEventListener("resize", sideways);
  // ブラウザーの戻るで帰ってきたらページは前のまま出る: その後一覧が変わっているかもしれない。
  addEventListener("pageshow", function (e) {
    if (e.persisted) lists();
  });
})();
