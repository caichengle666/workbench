/* 工作台 · 弹窗 3D 弹出动画（全站共用一份：首页倒计时、插件弹窗、聊天页对话框）
 * 打开：从点的那个元素位置由小放大，带一点 rotateX 立体翻转；关闭：缩回去。
 * 纯 ES5，老浏览器没有 Web Animations 时直接显示/隐藏，不报错。
 *
 * WBPop.open(mask, box, from, opts)   mask = 遮罩层，box = 弹窗本体，from = 被点的元素（可空）
 * WBPop.close(mask, box, from, opts)
 * opts 可选：show()/hide()/isOpen() 自定义显隐方式（默认切 mask 的 "open" 类）；
 *           maskIn/maskOut 遮罩的关键帧（默认 opacity 0↔1）。
 */
(function () {
  if (window.WBPop) { return; }

  function cancelAll(el) {
    try { if (el && el.getAnimations) { el.getAnimations().forEach(function (x) { x.cancel(); }); } } catch (e) {}
  }

  /* 从 from 中心到 box 中心的位移 + 缩小；from 不在页面上或没尺寸就原地缩放 */
  function tf(box, from) {
    try {
      if (!from || !from.getBoundingClientRect || (from.isConnected === false)) { return "scale(.4)"; }
      var r = from.getBoundingClientRect(), b = box.getBoundingClientRect();
      if (!r.width && !r.height) { return "scale(.4)"; }
      var dx = r.left + r.width / 2 - (b.left + b.width / 2), dy = r.top + r.height / 2 - (b.top + b.height / 2);
      if (!isFinite(dx) || !isFinite(dy)) { return "scale(.4)"; }
      return "translate(" + dx + "px," + dy + "px) scale(.15)";
    } catch (e) { return "scale(.4)"; }
  }

  function opt(o) {
    o = o || {};
    return {
      show: o.show, hide: o.hide, isOpen: o.isOpen,
      maskIn: o.maskIn || [{ opacity: 0 }, { opacity: 1 }],
      maskOut: o.maskOut || [{ opacity: 1 }, { opacity: 0 }]
    };
  }

  function open(mask, box, from, o) {
    if (!mask) { return; }
    box = box || mask.firstElementChild;
    o = opt(o);
    if (box) { box._wbClosing = false; box._wbFrom = from || null; box._wbGen = (box._wbGen || 0) + 1; }
    if (o.show) { o.show(); } else { mask.classList.add("open"); }
    if (!box || !box.animate) { return; }
    cancelAll(box); cancelAll(mask);
    try {
      box.animate([
        { transform: "perspective(1000px) " + tf(box, from) + " rotateX(28deg)", opacity: 0 },
        { transform: "perspective(1000px) scale(1.03) rotateX(-4deg)", opacity: 1, offset: 0.7 },
        { transform: "none", opacity: 1 }
      ], { duration: 440, easing: "cubic-bezier(.2,.8,.2,1)" });
      mask.animate(o.maskIn, { duration: 260, easing: "ease-out" });
    } catch (e) { cancelAll(box); cancelAll(mask); }
  }

  function close(mask, box, from, o) {
    if (!mask) { return; }
    box = box || mask.firstElementChild;
    o = opt(o);
    var hide = function () {
      if (o.hide) { o.hide(); } else { mask.classList.remove("open"); }
      cancelAll(box); cancelAll(mask);
      if (box) { box._wbClosing = false; }
    };
    var isOpen = o.isOpen ? o.isOpen() : mask.classList.contains("open");
    if (!isOpen) { return; }
    if (!box || !box.animate) { hide(); return; }
    if (box._wbClosing) { return; }          // 正在关，别重复触发
    box._wbClosing = true;
    var gen = box._wbGen = (box._wbGen || 0) + 1;
    var src = from || box._wbFrom || null;
    try {
      cancelAll(box); cancelAll(mask);
      var a = box.animate([
        { transform: "none", opacity: 1 },
        { transform: "perspective(1000px) " + tf(box, src) + " rotateX(20deg)", opacity: 0 }
      ], { duration: 260, easing: "cubic-bezier(.4,0,.6,1)", fill: "forwards" });
      mask.animate(o.maskOut, { duration: 260, fill: "forwards" });
      var done = false, fin = function () { if (!done) { done = true; if (box._wbClosing && box._wbGen === gen) { hide(); } } };
      a.onfinish = fin;
      a.oncancel = function () { if (box._wbGen === gen) { box._wbClosing = false; } };
      setTimeout(fin, 600);                   // 兜底：动画事件没来也一定关掉
    } catch (e) { hide(); }
  }

  window.WBPop = { open: open, close: close, tf: tf };
})();
