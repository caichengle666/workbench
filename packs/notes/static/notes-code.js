/* 随手记：代码块高亮 + 复制按钮、插入的音视频（同时只放一个；曲库歌曲放不了就隐藏）。ES5，无依赖。
 * 编辑预览（notes.js 调 NBCode.enhance / NBCode.media）和公开页（服务端用 nonce 内联同一份）共用，两边看到的一样。
 * 服务端输出的 <pre><code class="lang-x"> 不变；高亮只在浏览器里给文字套 <span class="tk-*">，所有文字先转义。
 * 注意：公开页内联时会把「<」+「/」换成「<\/」（防止提前结束 <script>），所以正则字面量里不要写这两个字符连在一起（字符串里可以）。
 * 自己写的简单高亮：js / py / sql / sh / json / html / css（含常见别名），其余语言只等宽不着色。 */
(function () {
  if (window.NBCode) { return; }
  // 公开页用 nonce 内联本文件、不加载工作台公共库，所以自带一个最小 esc（同样转义 & < > " '）
  function esc(s) { return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/[<]/g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;"); }
  var STR2 = "\"(?:\\\\.|[^\"\\\\\\n])*\"", STR1 = "'(?:\\\\.|[^'\\\\\\n])*'";
  var NUM = "\\b(?:0[xX][0-9a-fA-F]+|\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?)\\b";
  function kw(list, ci) { return { re: "\\b(?:" + list.split(" ").join("|") + ")\\b", ci: ci }; }
  var L = {
    js: [["c", "//[^\\n]*|/\\*[\\s\\S]*?\\*/"], ["s", STR2 + "|" + STR1 + "|`(?:\\\\.|[^`\\\\])*`"], ["n", NUM],
      ["k", kw("var let const function return if else for while do switch case break continue new this class extends import export from default try catch finally throw typeof instanceof in of async await yield null undefined true false").re]],
    py: [["c", "#[^\\n]*"], ["s", "\"\"\"[\\s\\S]*?\"\"\"|'''[\\s\\S]*?'''|" + STR2 + "|" + STR1], ["n", NUM],
      ["k", kw("def class return if elif else for while in not and or is None True False import from as with try except finally raise pass break continue lambda yield global nonlocal async await self").re]],
    sql: [["c", "--[^\\n]*|/\\*[\\s\\S]*?\\*/"], ["s", STR1 + "|" + STR2], ["n", NUM],
      ["k", kw("select from where insert into values update set delete create table index view drop alter join left right inner outer on group by order having limit offset as and or not null is in like between distinct union all case when then else end primary key foreign references default count sum avg min max asc desc").re, "i"]],
    sh: [["c", "(?:^|[ \\t])#[^\\n]*"], ["s", STR2 + "|" + STR1], ["t", "\\$\\{?[A-Za-z_][A-Za-z0-9_]*\\}?"],
      ["k", kw("if then else elif fi for in do done while until case esac function return export local echo cd sudo exit source").re]],
    json: [["t", STR2 + "(?=\\s*:)"], ["s", STR2], ["n", "-?\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?"], ["k", "\\b(?:true|false|null)\\b"]],
    html: [["c", "<!--[\\s\\S]*?-->"], ["k", "<\\/?[A-Za-z][A-Za-z0-9-]*|\\/?>"], ["t", "[A-Za-z_:][A-Za-z0-9_:.-]*(?==)"], ["s", STR2 + "|" + STR1]],
    css: [["c", "/\\*[\\s\\S]*?\\*/"], ["s", STR2 + "|" + STR1], ["k", "@[a-z-]+|!important"], ["t", "[a-z-]+(?=\\s*:[^;{}\\n]*[;}\\n])"],
      ["n", "#[0-9a-fA-F]{3,8}\\b|-?\\d*\\.?\\d+(?:px|em|rem|%|vh|vw|s|ms|deg)?\\b"]]
  };
  var ALIAS = { javascript: "js", jsx: "js", ts: "js", typescript: "js", mjs: "js", node: "js", python: "py", py3: "py",
    bash: "sh", shell: "sh", zsh: "sh", console: "sh", xml: "html", svg: "html", vue: "html", htm: "html", mysql: "sql",
    postgres: "sql", postgresql: "sql", sqlite: "sql", scss: "css", less: "css" };
  var CACHE = {};
  function rx(lang) {
    if (CACHE[lang]) { return CACHE[lang]; }
    var rules = L[lang], ci = false;
    var src = rules.map(function (r) { if (r[2] === "i") { ci = true; } return "(" + r[1] + ")"; }).join("|");
    CACHE[lang] = { re: new RegExp(src, "g" + (ci ? "i" : "")), cls: rules.map(function (r) { return r[0]; }) };
    return CACHE[lang];
  }
  function highlight(text, lang) {
    var c = rx(lang), re = c.re, out = "", last = 0, m;
    re.lastIndex = 0;
    while ((m = re.exec(text))) {
      if (!m[0]) { re.lastIndex++; continue; }
      var k = 1; while (k < m.length && m[k] === undefined) { k++; }
      out += esc(text.slice(last, m.index)) + '<span class="tk-' + c.cls[k - 1] + '">' + esc(m[0]) + "</span>";
      last = m.index + m[0].length;
    }
    return out + esc(text.slice(last));
  }
  function langOf(code) {
    var m = /(?:^|\s)lang-([a-z0-9_+#.-]+)/.exec(code.className || "");
    if (!m) { return ""; }
    return ALIAS[m[1]] || m[1];
  }
  function copyText(t, btn) {
    function done(ok) { btn.textContent = ok ? "已复制" : "复制失败"; setTimeout(function () { btn.textContent = "复制"; }, 1600); }
    function fallback() {
      var ta = document.createElement("textarea");
      ta.value = t; ta.setAttribute("readonly", ""); ta.className = "md-copy-ta";
      ta.style.position = "fixed"; ta.style.top = "-1000px"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      var ok = false; try { ok = document.execCommand("copy"); } catch (e) {}
      document.body.removeChild(ta); done(ok);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(t).then(function () { done(true); }, fallback); }
    else { fallback(); }
  }
  function enhance(root) {
    var codes = (root || document).querySelectorAll("pre > code");
    for (var i = 0; i < codes.length; i++) {
      var code = codes[i], pre = code.parentNode;
      if (pre.getAttribute("data-nb")) { continue; }
      pre.setAttribute("data-nb", "1");
      var raw = code.textContent, lang = langOf(code);
      if (L[lang] && raw.length <= 60000) { code.innerHTML = highlight(raw, lang); }
      var box = document.createElement("div"); box.className = "md-code";
      pre.parentNode.insertBefore(box, pre); box.appendChild(pre);
      var bar = document.createElement("div"); bar.className = "md-code-bar";
      var m = /(?:^|\s)lang-([a-z0-9_+#.-]+)/.exec(code.className || "");
      if (m) { var lab = document.createElement("span"); lab.className = "md-code-lang"; lab.textContent = m[1]; bar.appendChild(lab); }
      var b = document.createElement("button"); b.type = "button"; b.className = "md-copy"; b.textContent = "复制";
      b.setAttribute("aria-label", "复制代码");
      (function (t, btn) { btn.addEventListener("click", function () { copyText(t, btn); }); })(raw, b);
      bar.appendChild(b); box.appendChild(bar);
    }
  }
  function media(root) {
    var els = (root || document).querySelectorAll(".md-media audio, .md-media video");
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      if (el.getAttribute("data-nb")) { continue; }
      el.setAttribute("data-nb", "1");
      el.addEventListener("play", function (e) {   /* 同时只放一个：页面里别的、以及工作台顶层播放器 */
        var all = document.querySelectorAll("audio, video");
        for (var j = 0; j < all.length; j++) { if (all[j] !== e.target && !all[j].paused) { try { all[j].pause(); } catch (x) {} } }
        try { if (window.top && window.top !== window) { var t = window.top.document.querySelectorAll("audio, video"); for (var k = 0; k < t.length; k++) { if (!t[k].paused) { t[k].pause(); } } } } catch (x) {}
      });
      if (el.parentNode && /\bmd-song\b/.test(el.parentNode.className)) {
        el.addEventListener("error", function (e) { var f = e.target.parentNode; if (f && !/\bgone\b/.test(f.className)) { f.className += " gone"; } });
      }
    }
  }
  window.NBCode = { enhance: enhance, media: media, highlight: highlight, langs: ["js", "py", "sql", "sh", "json", "html", "css"] };
})();
