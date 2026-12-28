(function () {
  var CFG = __CFG__;
  var out = document.getElementById("answer-text");
  var note = document.getElementById("copy-note");
  var prog = document.getElementById("prog-text");
  var dots = document.querySelectorAll("#dots a");
  function val(id) { var el = document.getElementById(id); return el ? el.value.trim() : ""; }
  function build() {
    var lines = ["【「" + CFG.name + "」への返信】"];
    var done = 0;
    CFG.heavy.forEach(function (it, i) {
      var el = document.querySelector('input[name="' + it.id + '"]:checked');
      if (el) { done += 1; }
      document.getElementById(it.id).classList.toggle("answered", !!el);
      if (dots[i]) { dots[i].classList.toggle("on", !!el); }
      var line = (i + 1) + ". " + it.short + ": " + (el ? el.value + "（" + el.dataset.label + "）" : "未選択");
      var c = val(it.id + "-note");
      if (c) { line += "\n   コメント: " + c; }
      lines.push(line);
    });
    if (CFG.light.length) {
      var changed = [];
      CFG.light.forEach(function (k) {
        if (document.getElementById("l" + k + "-chg").checked) {
          var how = val("l" + k + "-how");
          changed.push(k + " を変える" + (how ? "（" + how + "）" : ""));
        }
      });
      lines.push("__LIGHT__: " + (changed.length ? changed.join("、") + "、残りはこのまま" : "すべてこのまま"));
    }
    var all = val("all-note");
    if (all) { lines.push("全体へのコメント: " + all); }
    var n = CFG.heavy.length;
    prog.textContent = n === 0 ? "__LIGHT__だけです" : (done === n ? "__HEAVY__ " + n + " 件をすべて選びました" : "__HEAVY__ " + n + " 件中 " + done + " 件 選択済み");
    return lines.join("\n");
  }
  function refresh() { out.textContent = build(); note.textContent = ""; }
  document.addEventListener("change", refresh);
  document.addEventListener("input", refresh);
  document.getElementById("copy-btn").addEventListener("click", function () {
    var text = out.textContent;
    var fail = function () { note.textContent = "コピーできませんでした。「返信する文」の欄を選んで写してください。"; };
    try {
      navigator.clipboard.writeText(text).then(function () { note.textContent = "コピーしました。Claude Code に貼ってください。"; }, fail);
    } catch (e) { fail(); }
  });
  refresh();
})();
