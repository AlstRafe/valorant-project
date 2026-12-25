// このブラウザーに保存したプレイヤー（お気に入りと最近見た人、ランクつき）を読み、トップページの一覧に出す。
// どのページでも app.js の前に読み込む。トップページだけは一覧のすぐ下（_people.html）: 最初に描かれる前に入る。
// app.js（defer）から入れていたときは、前に来た人のページが、描かれたあとで下へ動いていた。
(function () {
  "use strict";

  var FAVORITES = "val.favorites";
  var RECENT = "val.recent";

  function read(key) {
    try {
      var value = JSON.parse(localStorage.getItem(key) || "[]");
      return Array.isArray(value)
        ? value.filter(function (p) {
            return p && typeof p.name === "string" && typeof p.tag === "string";
          })
        : [];
    } catch (e) {
      return [];
    }
  }

  // ランクの絵はこちらのもの（/val/media/...）だけ: 保存の中のほかのものは出さない。
  function ownPicture(address) {
    return typeof address === "string" && address.charAt(0) === "/" && address.charAt(1) !== "/" ? address : "";
  }

  function same(a, b) {
    return a.name.toLowerCase() === b.name.toLowerCase() && a.tag.toLowerCase() === b.tag.toLowerCase();
  }

  // <template> から作る（テキストだけ: 名前を HTML として読まない）。出ているものと同じなら触らない。
  function fill(list, people) {
    var shown = JSON.stringify(
      people.map(function (p) {
        return [p.name, p.tag, p.rank, p.icon];
      }),
    );
    if (list.shown === shown) return;
    list.shown = shown;
    list.textContent = "";
    if (!people.length) {
      var empty = document.createElement("li");
      empty.className = "empty";
      empty.textContent = list.getAttribute("data-empty");
      list.appendChild(empty);
      return;
    }
    var template = document.getElementById("person");
    people.forEach(function (p) {
      var item = template.content.firstElementChild.cloneNode(true);
      var link = item.querySelector("a");
      link.href = list.getAttribute("data-base") + encodeURIComponent(p.name) + "/" + encodeURIComponent(p.tag);
      item.querySelector(".pname").textContent = p.name;
      item.querySelector(".ptag").textContent = "#" + p.tag;
      var picture = item.querySelector(".prank");
      if (picture && ownPicture(p.icon)) {
        picture.src = p.icon;
        picture.alt = typeof p.rank === "string" ? p.rank : "";
        picture.title = picture.alt;
        picture.hidden = false;
      }
      list.appendChild(item);
    });
  }

  // このブラウザーに保存した全員を 1 回ずつ: お気に入りが先。
  function kept() {
    var found = [];
    read(FAVORITES)
      .concat(read(RECENT))
      .forEach(function (p) {
        if (
          !found.some(function (q) {
            return same(p, q);
          })
        )
          found.push(p);
      });
    return found;
  }

  // 検索ボックスはここに保存したプレイヤーを "Name#TAG" で候補に出し（名前を入れるとタグが出る）、
  // タグ無しで名前だけの検索では、その名前の保存したプレイヤーを出す（タグを忘れたときのため）。
  function known() {
    var choices = document.getElementById("known");
    if (choices) {
      choices.textContent = "";
      kept().forEach(function (p) {
        var option = document.createElement("option");
        option.value = p.name + "#" + p.tag;
        choices.appendChild(option);
      });
    }
    var list = document.getElementById("same-name");
    if (!list) return;
    var name = (list.getAttribute("data-name") || "").toLowerCase();
    var people = kept().filter(function (p) {
      return p.name.toLowerCase() === name;
    });
    if (!people.length) return;
    fill(list, people);
    list.parentNode.hidden = false;
  }

  function lists() {
    ["favorites", "recent"].forEach(function (id) {
      var list = document.getElementById(id);
      if (list) fill(list, read(id === "favorites" ? FAVORITES : RECENT));
    });
    known();
  }

  window.VT = { FAVORITES: FAVORITES, RECENT: RECENT, read: read, same: same, ownPicture: ownPicture, lists: lists };
  lists();
})();
