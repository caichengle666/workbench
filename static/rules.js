/* 插件页「联动」（2026-11-28，插件互通第二期）。ES5，依赖 WBC（static/wb-common.js），弹窗用 cd-modal + WBPop。
   GET /api/rules            规则 + 统计、事件（含 schema / 示例）、可用动作（能力 + schema）、Agent 列表、模板、上限
   POST /api/rules           {op: create|update|delete|enable|disable, id?, rule?}
   POST /api/rules/test      {rule, payload} 试运行（不执行、不计数）
   GET /api/rules/runs       最近执行记录、死信 */
(function () {
  var esc = WBC.esc;
  var root = null, S = null, runs = null, runTab = "runs", busy = false, pollT = null;
  var ed = null;   // 编辑中的规则 {id?, name, event, conditions, actions, cooldown, hourly_limit, enabled}
  var OPS_ALL = ["==", "!=", ">", ">=", "<", "<=", "contains", "in"];
  var OP_TEXT = { "==": "等于", "!=": "不等于", ">": "大于", ">=": "大于等于", "<": "小于", "<=": "小于等于", "contains": "包含", "in": "属于（逗号分隔）" };

  function evOf(name) { var i, e = S.events || []; for (i = 0; i < e.length; i++) { if (e[i].name === name) { return e[i]; } } return null; }
  function actOf(name) { var i, a = S.actions || []; for (i = 0; i < a.length; i++) { if (a[i].name === name) { return a[i]; } } return null; }
  function evLabel(name) { var e = evOf(name); return e ? (e.label || e.name) : name; }
  function actLabel(name) { var a = actOf(name); return a ? (a.label ? a.label + "（" + a.name + "）" : a.name) : name; }
  function typeOf(spec) { var t = spec && spec.type; return (Object.prototype.toString.call(t) === "[object Array]") ? t[0] : t; }
  function two(n) { return WBC.two(n); }
  function fmtTime(ts) {
    if (!ts) { return "—"; }
    var d = new Date(ts * 1000);
    return two(d.getMonth() + 1) + "-" + two(d.getDate()) + " " + two(d.getHours()) + ":" + two(d.getMinutes());
  }
  function fmtFull(ts) {
    var d = new Date(ts * 1000);
    return fmtTime(ts) + ":" + two(d.getSeconds());
  }
  function opsFor(t) {
    if (t === "integer" || t === "number") { return ["==", "!=", ">", ">=", "<", "<=", "in"]; }
    if (t === "boolean") { return ["==", "!="]; }
    if (t === "array") { return ["contains"]; }
    return ["==", "!=", "contains", "in"];
  }
  function deep(o) { return JSON.parse(JSON.stringify(o)); }

  /* ------------------------------------------------------------ 读取 */
  function load() {
    return WBC.api("GET", "/api/rules", null, { cache: "no-store", strict: true, fail: "联动规则读取失败" })
      .then(function (j) { S = j; render(); }, function (e) {
        root.innerHTML = '<div class="meta">' + esc(e.message) + '</div>';
      });
  }
  function loadRuns() {
    return WBC.api("GET", "/api/rules/runs", null, { cache: "no-store", strict: true, fail: "执行记录读取失败" })
      .then(function (j) { runs = j; renderRuns(); }, function () {});
  }

  /* ------------------------------------------------------------ 列表 */
  function summary(r) {
    var parts = [], i, c;
    for (i = 0; i < r.conditions.length; i++) {
      c = r.conditions[i];
      parts.push(c.field + " " + (OP_TEXT[c.op] || c.op) + " " + (Object.prototype.toString.call(c.value) === "[object Array]" ? c.value.join("、") : String(c.value)));
    }
    var acts = [];
    for (i = 0; i < r.actions.length; i++) { acts.push(actLabel(r.actions[i].capability)); }
    return "当「" + evLabel(r.event) + "」" + (parts.length ? "且 " + parts.join("，") : "") + " → " + acts.join(" + ");
  }

  function ruleRow(r) {
    var st = r.stats || {};
    var badges = "";
    if (r.proposed) { badges += '<span class="rl-badge ag">Agent 提议' + (r.agent_name ? " · " + esc(r.agent_name) : "") + '</span>'; }
    if (r.paused === "hourly_limit") { badges += '<span class="rl-badge warn">已暂停：1 小时内触发超过 ' + r.hourly_limit + ' 次</span>'; }
    if (r.paused === "invalid") { badges += '<span class="rl-badge bad">失效</span>'; }
    var probs = "";
    if (r.paused === "invalid") { probs += '<div class="rl-prob rl-invalid">已失效并暂停：' + esc(r.invalid_reason || "引用的插件下线了") + '。插件重新启用后，检查无误再手动「启用」这条规则。</div>'; }
    if (r.problems && r.problems.length) { probs += '<div class="rl-prob">' + esc(r.problems.join("；")) + '</div>'; }
    var pending = r.proposed && !r.enabled;
    return '<div class="rl-row' + (r.enabled ? "" : " off") + '" data-id="' + esc(r.id) + '">' +
      '<div class="rl-main"><div class="rl-name">' + esc(r.name) + badges + '</div>' +
      '<div class="rl-sum">' + esc(summary(r)) + '</div>' + probs +
      '<div class="rl-stat">上次触发 ' + esc(fmtTime(st.last_fired)) + ' · 触发 ' + (st.fires || 0) + ' 次 · 错误 ' +
      '<span class="' + (st.errors ? "rl-err" : "") + '">' + (st.errors || 0) + '</span>' +
      (st.last_error ? '<span class="rl-lasterr" title="' + esc(st.last_error) + '">（最近：' + esc(st.last_error.slice(0, 40)) + '）</span>' : "") + '</div></div>' +
      '<div class="rl-ops">' +
      (pending ? '<button type="button" class="btn rl-enable" data-a="enable">启用</button>' :
        '<button type="button" class="rl-sw" role="switch" aria-checked="' + (r.enabled ? "true" : "false") + '" aria-label="启用「' + esc(r.name) + '」" data-a="toggle"><i></i></button>') +
      '<button type="button" class="rl-b" data-a="edit">编辑</button><button type="button" class="rl-b rl-del" data-a="delete">删除</button></div></div>';
  }

  function render() {
    var rules = S.rules || [], i, props = [], mine = [];
    for (i = 0; i < rules.length; i++) { (rules[i].proposed && !rules[i].enabled ? props : mine).push(rules[i]); }
    var tpls = "";
    for (i = 0; i < (S.templates || []).length; i++) {
      tpls += '<button type="button" class="rl-tpl" data-tpl="' + i + '" title="' + esc(S.templates[i].desc) + '">' + esc(S.templates[i].title) + '</button>';
    }
    var html = '<section class="widget wb-glass rl-sec"><div class="widget-h"><h2>规则</h2><span class="rl-cnt">' + rules.length + ' / ' + S.limits.rules + '</span>' +
      '<button type="button" class="btn rl-new" data-a="new">新建规则</button></div><div class="rl-body">' +
      '<div class="rl-tpls"><span class="rl-lab">一键模板</span>' + tpls + '</div>';
    if (props.length) {
      html += '<div class="rl-group"><div class="rl-gh">Agent 提议的规则（未启用，确认后点「启用」才生效）</div>';
      for (i = 0; i < props.length; i++) { html += ruleRow(props[i]); }
      html += '</div>';
    }
    html += '<div class="rl-group" id="rlList">';
    if (!mine.length) { html += '<div class="meta rl-empty">还没有规则。点上面的模板，或「新建规则」。</div>'; }
    for (i = 0; i < mine.length; i++) { html += ruleRow(mine[i]); }
    html += '</div><div class="rl-foot">动作通过能力注册表执行；同一事件 id 只处理一次，冷却期内同一对象只触发一次，失败重试 3 次后进「失败」；' +
      '1 小时内触发超过上限会自动暂停并推送通知。服务重启时还没处理的事件不补发。</div></div></section>' +
      '<section class="widget wb-glass rl-sec" id="rlRuns"><div class="widget-h"><h2>执行记录</h2>' +
      '<div class="rl-tabs"><button type="button" data-run="runs" class="' + (runTab === "runs" ? "on" : "") + '">最近</button>' +
      '<button type="button" data-run="dead" class="' + (runTab === "dead" ? "on" : "") + '">失败</button></div>' +
      '<button type="button" class="rl-b" data-a="reload-runs">刷新</button></div><div class="rl-body rl-runs"><div class="meta">加载中…</div></div></section>';
    root.innerHTML = html;
    renderRuns();
  }

  function renderRuns() {
    var box = root && root.querySelector(".rl-runs");
    if (!box) { return; }
    var tabs = root.querySelectorAll("[data-run]"), i;
    for (i = 0; i < tabs.length; i++) { tabs[i].className = tabs[i].getAttribute("data-run") === runTab ? "on" : ""; }
    if (!runs) { box.innerHTML = '<div class="meta">加载中…</div>'; return; }
    var rows = runTab === "dead" ? runs.dead : runs.runs, html = "";
    var ST = { ok: "成功", retry: "重试中", dead: "失败", paused: "已暂停", cancelled: "取消" };
    for (i = 0; i < rows.length && i < 200; i++) {
      var r = rows[i], status = runTab === "dead" ? "dead" : r.status;
      html += '<div class="rl-run"><span class="rl-t">' + esc(fmtFull(r.at)) + '</span>' +
        '<span class="rl-st ' + esc(status) + '">' + esc(ST[status] || status) + '</span>' +
        '<span class="rl-rn">' + esc(r.rule_name || r.rule) + '</span>' +
        '<span class="rl-rc">' + esc(evLabel(r.event)) + (r.capability ? " → " + esc(r.capability) : "") +
        (runTab === "dead" ? "（试了 " + r.attempts + " 次）" : (r.attempt > 1 ? "（第 " + r.attempt + " 次）" : "")) + '</span>' +
        (r.msg ? '<span class="rl-msg">' + esc(r.msg) + '</span>' : "") + '</div>';
    }
    if (!html) { html = '<div class="meta">' + (runTab === "dead" ? "没有失败的动作" : "还没有执行记录") + '</div>'; }
    var c = runs.counters || {};
    html += '<div class="rl-foot">工作线程' + (runs.running ? "运行中" : "未运行") + ' · 排队 ' + runs.queue + ' · 待重试 ' + runs.retrying +
      ' · 累计收到 ' + (c.emitted || 0) + ' 个事件' + (c.dropped_full ? "，队列满丢弃 " + c.dropped_full : "") +
      (c.dropped_depth ? "，链路过深丢弃 " + c.dropped_depth : "") + '</div>';
    box.innerHTML = html;
  }

  /* ------------------------------------------------------------ 操作 */
  function post(body, okText) {
    if (busy) { return Promise.resolve(null); }
    busy = true;
    return WBC.post("/api/rules", body, { strict: true, fail: "保存失败" }).then(function (j) {
      S = j; render(); loadRuns();
      if (okText) { WBC.toast(okText); }
      return j;
    }, function (e) { WBC.toast(e.message, { err: true, ms: 4000 }); throw e; }).then(function (j) { busy = false; return j; }, function (e) { busy = false; throw e; });
  }

  function ruleById(id) { var i, r = S.rules || []; for (i = 0; i < r.length; i++) { if (r[i].id === id) { return r[i]; } } return null; }

  /* ------------------------------------------------------------ 确认弹窗 */
  var modal = null, box = null, opener = null;
  function ensureModal() {
    if (modal) { return; }
    modal = document.createElement("div");
    modal.className = "cd-modal rl-modal";
    modal.innerHTML = '<div class="cd-modal-box wb-solid wb-glass rl-box" role="dialog" aria-modal="true" aria-labelledby="rlTitle"></div>';
    document.body.appendChild(modal);
    box = modal.firstChild;
    modal.addEventListener("mousedown", function (e) { if (e.target === modal) { closeModal(); } });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && modal.classList.contains("open")) { closeModal(); } });
    box.addEventListener("click", onBoxClick);
    box.addEventListener("change", onBoxChange);
  }
  function openModal(html, from) {
    ensureModal();
    box.innerHTML = html;
    opener = from || null;
    if (window.WBPop) { window.WBPop.open(modal, box, from); } else { modal.classList.add("open"); }
    box.scrollTop = 0;
    var f = box.querySelector("input,select,textarea,button");
    if (f) { try { f.focus(); } catch (e) {} }
  }
  function closeModal() {
    if (!modal) { return; }
    if (window.WBPop) { window.WBPop.close(modal, box, opener); } else { modal.classList.remove("open"); }
    ed = null;
    if (opener && opener.focus) { try { opener.focus(); } catch (e) {} }
  }

  function confirmDelete(r, from) {
    openModal('<h3 id="rlTitle">删除规则</h3><div class="sub">删除「' + esc(r.name) + '」？执行记录会保留。</div>' +
      '<div class="rl-acts"><button type="button" class="rl-b" data-m="cancel">取消</button>' +
      '<button type="button" class="btn rl-danger" data-m="do-delete" data-id="' + esc(r.id) + '">删除</button></div>', from);
  }

  /* ------------------------------------------------------------ 编辑弹窗 */
  function blankAction() { var a = S.actions && S.actions[0]; return { capability: a ? a.name : "", args: {} }; }
  function openEditor(rule, from) {
    var evs = S.events || [];
    ed = rule ? deep(rule) : { name: "", event: evs.length ? evs[0].name : "", conditions: [], actions: [blankAction()],
      cooldown: S.limits.cooldown_default, hourly_limit: S.limits.hourly_default, enabled: true };
    if (!rule || rule.id === undefined) { ed.enabled = ed.enabled !== false; }
    ed._fp = rule && rule.id ? ruleFp(rule) : "";   // 打开时的样子：别处改了同一条时比对（实时更新）
    var ev = evOf(ed.event);
    ed._sample = JSON.stringify((ev && ev.sample) || {}, null, 1);
    openModal('<form class="rl-form" novalidate>' + editorHtml() + '</form>', from);
  }

  function editorHtml() {
    var evs = S.events || [], i, ev = evOf(ed.event), html = "";
    html += '<h3 id="rlTitle">' + (ed.id ? "编辑规则" : "新建规则") + '</h3><div class="sub">当[事件]且[条件] → 做[动作]。保存即授权这条规则的动作。</div>';
    html += '<label class="rl-f"><span>名称</span><input name="name" maxlength="' + S.limits.name + '" value="' + esc(ed.name) + '" placeholder="比如：新工作记录交给 Agent"></label>';
    html += '<label class="rl-f"><span>触发事件</span><select name="event" data-k="event">';
    for (i = 0; i < evs.length; i++) {
      html += '<option value="' + esc(evs[i].name) + '"' + (evs[i].name === ed.event ? " selected" : "") + '>' + esc((evs[i].label || evs[i].name) + "（" + evs[i].name + "）" + (evs[i].enabled ? "" : " · 插件未启用")) + '</option>';
    }
    html += '</select></label>' + (ev ? '<div class="rl-hint">' + esc(ev.desc) + '</div>' : "");
    html += '<div class="rl-sub">条件（全部满足才触发，可不填）</div><div class="rl-conds">';
    for (i = 0; i < ed.conditions.length; i++) { html += condHtml(ed.conditions[i], i, ev); }
    html += '</div>' + (ed.conditions.length < S.limits.conditions ? '<button type="button" class="rl-b rl-add" data-e="add-cond">＋ 条件</button>' : "");
    html += '<div class="rl-sub">动作（依次执行，互不影响）</div><div class="rl-actions">';
    for (i = 0; i < ed.actions.length; i++) { html += actionHtml(ed.actions[i], i, ev); }
    html += '</div>' + (ed.actions.length < S.limits.actions ? '<button type="button" class="rl-b rl-add" data-e="add-act">＋ 动作</button>' : "");
    html += '<div class="rl-two"><label class="rl-f"><span>冷却（秒）</span><input name="cooldown" type="number" inputmode="numeric" min="0" max="' + S.limits.cooldown_max + '" value="' + esc(ed.cooldown) + '"></label>' +
      '<label class="rl-f"><span>每小时上限</span><input name="hourly_limit" type="number" inputmode="numeric" min="1" max="' + S.limits.hourly_max + '" value="' + esc(ed.hourly_limit) + '"></label></div>';
    html += '<div class="rl-hint">冷却：同一个对象（比如同一条工作记录、同一封邮件）在这段时间内只触发一次。上限：1 小时内超过就自动暂停这条规则。</div>';
    html += '<label class="rl-chk"><input type="checkbox" name="enabled"' + (ed.enabled ? " checked" : "") + '> 保存后启用</label>';
    html += '<details class="rl-test"' + (ed._testOpen ? " open" : "") + '><summary>试运行（用一条示例数据看看会不会触发、参数长什么样，不真执行）</summary>' +
      '<textarea name="sample" rows="6" spellcheck="false" aria-label="示例 payload（JSON）">' + esc(ed._sample || "{}") + '</textarea>' +
      '<button type="button" class="rl-b" data-e="test">试运行</button><div class="rl-testout" aria-live="polite"></div></details>';
    html += '<div class="rl-errbox" role="alert"></div><div class="rl-acts"><button type="button" class="rl-b" data-m="cancel">取消</button>' +
      '<button type="button" class="btn" data-e="save">保存</button></div>';
    return html;
  }

  function fieldOpts(ev, cur) {
    var html = "", k, sc = (ev && ev.schema) || {};
    for (k in sc) { if (sc.hasOwnProperty(k)) { html += '<option value="' + esc(k) + '"' + (k === cur ? " selected" : "") + '>' + esc(k + (sc[k].desc ? " · " + sc[k].desc : "")) + '</option>'; } }
    return html;
  }

  function condHtml(c, i, ev) {
    var sc = (ev && ev.schema) || {}, keys = [], k;
    for (k in sc) { if (sc.hasOwnProperty(k)) { keys.push(k); } }
    if (!c.field || !sc[c.field]) { c.field = keys[0] || ""; }
    var t = typeOf(sc[c.field]), ops = opsFor(t), j, ops_html = "";
    if (ops.indexOf(c.op) < 0) { c.op = ops[0]; }
    for (j = 0; j < ops.length; j++) { ops_html += '<option value="' + esc(ops[j]) + '"' + (ops[j] === c.op ? " selected" : "") + '>' + esc(ops[j] + " " + OP_TEXT[ops[j]]) + '</option>'; }
    var v = c.value, val;
    if (Object.prototype.toString.call(v) === "[object Array]") { v = v.join(", "); }
    if (t === "boolean" && c.op !== "in") {
      val = '<select data-c="value" data-i="' + i + '" aria-label="值"><option value="true"' + (v === true || v === "true" ? " selected" : "") + '>true 是</option>' +
        '<option value="false"' + (v === false || v === "false" ? " selected" : "") + '>false 否</option></select>';
    } else {
      val = '<input data-c="value" data-i="' + i + '" aria-label="值" value="' + esc(v == null ? "" : v) + '"' +
        ((t === "integer" || t === "number") && c.op !== "in" ? ' type="number" step="any" inputmode="decimal"' : "") + ' maxlength="200">';
    }
    return '<div class="rl-cond"><select data-c="field" data-i="' + i + '" aria-label="字段">' + fieldOpts(ev, c.field) + '</select>' +
      '<select data-c="op" data-i="' + i + '" aria-label="运算符">' + ops_html + '</select>' + val +
      '<button type="button" class="rl-x" data-e="del-cond" data-i="' + i + '" aria-label="删除这条条件">×</button></div>';
  }

  function actionHtml(a, i, ev) {
    var acts = S.actions || [], j, html = '<div class="rl-act" data-i="' + i + '"><div class="rl-acth"><select data-a2="cap" data-i="' + i + '" aria-label="动作">';
    if (!actOf(a.capability)) { html += '<option value="">（请选择）</option>'; }
    for (j = 0; j < acts.length; j++) { html += '<option value="' + esc(acts[j].name) + '"' + (acts[j].name === a.capability ? " selected" : "") + '>' + esc((acts[j].label || "") + " " + acts[j].name) + '</option>'; }
    html += '</select><button type="button" class="rl-x" data-e="del-act" data-i="' + i + '" aria-label="删除这个动作"' + (ed.actions.length <= 1 ? " disabled" : "") + '>×</button></div>';
    var cap = actOf(a.capability);
    if (cap) {
      html += '<div class="rl-hint">' + esc(cap.desc) + '</div>';
      var sc = cap.schema || {}, k;
      for (k in sc) {
        if (!sc.hasOwnProperty(k)) { continue; }
        var spec = sc[k], t = typeOf(spec), v = a.args[k], id = "rlp" + i + "_" + k;
        v = v == null ? "" : v;
        html += '<div class="rl-param"><label for="' + id + '">' + esc(k) + (spec.required ? ' <b class="rl-req">必填</b>' : "") +
          (spec.desc ? '<small>' + esc(spec.desc) + '</small>' : "") + '</label>';
        var choice = cap.choices && cap.choices[k];
        if (choice === "agents") {
          html += '<select id="' + id + '" data-p="' + esc(k) + '" data-i="' + i + '"><option value="">（选 Agent 或群）</option>';
          for (j = 0; j < (S.agents || []).length; j++) {
            html += '<option value="' + esc(S.agents[j].id) + '"' + (S.agents[j].id === v ? " selected" : "") + '>' + esc(S.agents[j].name + "（" + S.agents[j].id + "）") + '</option>';
          }
          html += '</select>';
        } else if (t === "boolean") {
          html += '<select id="' + id + '" data-p="' + esc(k) + '" data-i="' + i + '"><option value="">（不填）</option><option value="true"' + (v === true ? " selected" : "") + '>true</option><option value="false"' + (v === false ? " selected" : "") + '>false</option></select>';
        } else {
          var isLong = t === "string" && (spec.max || 2000) > 500;
          html += isLong ? '<textarea id="' + id + '" data-p="' + esc(k) + '" data-i="' + i + '" rows="2" maxlength="' + S.limits.template + '">' + esc(v) + '</textarea>'
            : '<input id="' + id + '" data-p="' + esc(k) + '" data-i="' + i + '" value="' + esc(v) + '" maxlength="' + S.limits.template + '">';
          if (ev && ev.schema) {
            html += '<select class="rl-ins" data-ins="' + esc(k) + '" data-i="' + i + '" aria-label="插入事件字段"><option value="">插入 {{字段}}</option>' + fieldOpts(ev, "") + '</select>';
          }
        }
        html += '</div>';
      }
    }
    return html + '</div>';
  }

  function readForm() {
    var f = box.querySelector(".rl-form");
    if (!f || !ed) { return; }
    ed.name = f.elements.name.value;
    ed.cooldown = f.elements.cooldown.value;
    ed.hourly_limit = f.elements.hourly_limit.value;
    if (f.elements.enabled) { ed.enabled = f.elements.enabled.checked; }
    ed._sample = f.elements.sample.value;
    var det = f.querySelector(".rl-test");
    ed._testOpen = !!(det && det.open);
    var ev = evOf(ed.event), sc = (ev && ev.schema) || {}, els, i;
    els = f.querySelectorAll("[data-c]");
    for (i = 0; i < els.length; i++) {
      var c = ed.conditions[+els[i].getAttribute("data-i")], key = els[i].getAttribute("data-c");
      if (c) { c[key] = els[i].value; }
    }
    for (i = 0; i < ed.conditions.length; i++) {
      var cd = ed.conditions[i], t = typeOf(sc[cd.field]);
      if (cd.op === "in") { continue; }
      if ((t === "integer" || t === "number") && cd.value !== "" && !isNaN(+cd.value)) { cd.value = +cd.value; }
      if (t === "boolean") { cd.value = cd.value === true || cd.value === "true"; }
    }
    els = f.querySelectorAll("[data-p]");
    for (i = 0; i < els.length; i++) {
      var a = ed.actions[+els[i].getAttribute("data-i")], k = els[i].getAttribute("data-p"), cap = a && actOf(a.capability);
      if (!a || !cap) { continue; }
      var spec = cap.schema[k] || {}, tt = typeOf(spec), v = els[i].value;
      if (v === "") { delete a.args[k]; continue; }
      if ((tt === "integer" || tt === "number") && v.indexOf("{{") < 0 && !isNaN(+v)) { v = +v; }
      if (tt === "boolean" && (v === "true" || v === "false")) { v = v === "true"; }
      a.args[k] = v;
    }
  }

  function redraw() {
    var f = box.querySelector(".rl-form"), top = box.scrollTop;
    f.innerHTML = editorHtml();
    box.scrollTop = top;
  }

  function payloadOut() {
    var out = { name: ed.name, event: ed.event, conditions: [], actions: [], cooldown: ed.cooldown, hourly_limit: ed.hourly_limit, enabled: !!ed.enabled }, i;
    for (i = 0; i < ed.conditions.length; i++) { out.conditions.push({ field: ed.conditions[i].field, op: ed.conditions[i].op, value: ed.conditions[i].value }); }
    for (i = 0; i < ed.actions.length; i++) { out.actions.push({ capability: ed.actions[i].capability, args: ed.actions[i].args }); }
    if (out.cooldown !== "" && !isNaN(+out.cooldown)) { out.cooldown = +out.cooldown; }
    if (out.hourly_limit !== "" && !isNaN(+out.hourly_limit)) { out.hourly_limit = +out.hourly_limit; }
    return out;
  }

  function showErr(msg) { var b = box.querySelector(".rl-errbox"); if (b) { b.textContent = msg || ""; } }

  function save() {
    readForm();
    showErr("");
    var body = ed.id ? { op: "update", id: ed.id, rule: payloadOut() } : { op: "create", rule: payloadOut() };
    var wasId = ed.id;
    WBC.post("/api/rules", body, { strict: true, fail: "保存失败" }).then(function (j) {
      S = j; closeModal(); render(); loadRuns();
      WBC.toast(wasId ? "已保存" : "已新建规则");
    }, function (e) { showErr(e.message); });
  }

  function test() {
    readForm();
    var out = box.querySelector(".rl-testout"), sample;
    try { sample = JSON.parse(ed._sample || "{}"); } catch (e) { out.innerHTML = '<div class="rl-bad">示例不是合法的 JSON</div>'; return; }
    out.innerHTML = '<div class="meta">试运行中…</div>';
    WBC.post("/api/rules/test", { rule: payloadOut(), payload: sample }, { strict: true, fail: "试运行失败" }).then(function (j) {
      var html = '<div class="' + (j.matched ? "rl-good" : "rl-bad") + '">' + (j.matched ? "条件命中，会执行下面的动作" : "条件不满足，不会触发") + '</div>', i;
      for (i = 0; i < j.conditions.length; i++) {
        var c = j.conditions[i];
        html += '<div class="rl-tc">' + (c.ok ? "✓" : "✗") + " " + esc(c.field + " " + c.op + " " + JSON.stringify(c.value)) + '，实际：' + esc(c.actual == null ? "（缺）" : JSON.stringify(c.actual)) + (c.why ? "（" + esc(c.why) + "）" : "") + '</div>';
      }
      for (i = 0; i < j.actions.length; i++) {
        var a = j.actions[i];
        html += '<div class="rl-ta"><b>' + esc(a.capability) + '</b>' + (a.ok ? "" : ' <span class="rl-bad">' + esc(a.msg) + '</span>') + '<pre>' + esc(JSON.stringify(a.args, null, 1)) + '</pre></div>';
      }
      out.innerHTML = html + '<div class="meta">' + esc(j.note) + '</div>';
    }, function (e) { out.innerHTML = '<div class="rl-bad">' + esc(e.message) + '</div>'; });
  }

  function insertAt(el, text) {
    var s = el.selectionStart, e = el.selectionEnd, v = el.value;
    if (typeof s !== "number") { el.value = v + text; return; }
    el.value = v.slice(0, s) + text + v.slice(e);
    el.selectionStart = el.selectionEnd = s + text.length;
  }

  function onBoxClick(ev) {
    var b = ev.target;
    while (b && b !== box && !(b.getAttribute && (b.getAttribute("data-e") || b.getAttribute("data-m")))) { b = b.parentNode; }
    if (!b || b === box) { return; }
    var m = b.getAttribute("data-m"), e = b.getAttribute("data-e");
    if (m === "cancel") { closeModal(); return; }
    if (m === "do-delete") {
      var id = b.getAttribute("data-id");
      closeModal();
      post({ op: "delete", id: id }, "已删除").then(null, function () {});
      return;
    }
    if (!ed) { return; }
    var i = +b.getAttribute("data-i");
    if (e === "save") { save(); return; }
    if (e === "test") { test(); return; }
    readForm();
    if (e === "add-cond") { ed.conditions.push({ field: "", op: "", value: "" }); }
    if (e === "del-cond") { ed.conditions.splice(i, 1); }
    if (e === "add-act") { ed.actions.push(blankAction()); }
    if (e === "del-act" && ed.actions.length > 1) { ed.actions.splice(i, 1); }
    redraw();
  }

  function onBoxChange(ev) {
    var t = ev.target;
    if (!ed || !t.getAttribute) { return; }
    if (t.getAttribute("data-k") === "event") {
      readForm();
      ed.event = t.value;
      ed.conditions = [];
      var e2 = evOf(ed.event);
      ed._sample = JSON.stringify((e2 && e2.sample) || {}, null, 1);
      redraw();
      return;
    }
    if (t.getAttribute("data-a2") === "cap") {
      readForm();
      ed.actions[+t.getAttribute("data-i")] = { capability: t.value, args: {} };
      redraw();
      return;
    }
    if (t.getAttribute("data-c") === "field" || t.getAttribute("data-c") === "op") {
      readForm();
      redraw();
      return;
    }
    if (t.getAttribute("data-ins") && t.value) {
      var target = box.querySelector('[data-p="' + t.getAttribute("data-ins") + '"][data-i="' + t.getAttribute("data-i") + '"]');
      if (target) { insertAt(target, "{{payload." + t.value + "}}"); try { target.focus(); } catch (e) {} }
      t.value = "";
    }
  }

  /* ------------------------------------------------------------ 列表点击 */
  function onClick(ev) {
    var b = ev.target;
    while (b && b !== root && !(b.getAttribute && (b.getAttribute("data-a") || b.getAttribute("data-tpl") || b.getAttribute("data-run")))) { b = b.parentNode; }
    if (!b || b === root) { return; }
    var tpl = b.getAttribute("data-tpl"), run = b.getAttribute("data-run"), a = b.getAttribute("data-a");
    if (tpl !== null) {
      var t = deep(S.templates[+tpl].rule);
      t.enabled = true;
      openEditor(t, b);
      return;
    }
    if (run) { runTab = run; renderRuns(); return; }
    if (a === "new") { openEditor(null, b); return; }
    if (a === "reload-runs") { load().then(loadRuns); return; }
    var row = b; while (row && !(row.getAttribute && row.getAttribute("data-id"))) { row = row.parentNode; }
    var r = row && ruleById(row.getAttribute("data-id"));
    if (!r) { return; }
    if (a === "toggle") { post({ op: r.enabled ? "disable" : "enable", id: r.id }, r.enabled ? "已停用" : "已启用").then(null, function () {}); }
    if (a === "enable") { post({ op: "enable", id: r.id }, "已启用").then(null, function () {}); }
    if (a === "edit") { openEditor(r, b); }
    if (a === "delete") { confirmDelete(r, b); }
  }

  function poll() {
    clearTimeout(pollT);
    pollT = setTimeout(function () {
      if (document.visibilityState !== "hidden" && !(modal && modal.classList.contains("open"))) {
        loadRuns().then(function () {
          return WBC.api("GET", "/api/rules", null, { cache: "no-store", soft: true }).then(function (j) { if (j && j.ok && !busy) { S = j; render(); } });
        }).then(poll, poll);
      } else { poll(); }
    }, 15000);
  }

  /* 实时更新（2026-12-02，WBC.onData）：别处（Agent 提议、另一台设备启停、总线自动暂停、规则执行）改了规则或执行记录，马上重读；
     编辑弹窗开着时列表照样在后面更新，但正在改的那条被别处改过 / 删了，只在弹窗里出提示条，不动你填的内容 */
  function ruleFp(r) { return JSON.stringify([r.name, r.event, r.conditions, r.actions, r.cooldown, r.hourly_limit, r.enabled, r.paused || ""]); }
  function live(changes) {
    var runsOnly = changes.every(function (c) { return c.type === "rule_run"; });
    loadRuns();
    if (runsOnly) { return; }
    var mine = ed && ed.id, was = ed && ed._fp;
    WBC.api("GET", "/api/rules", null, { cache: "no-store", soft: true }).then(function (j) {
      if (!j || !j.ok || busy) { return; }
      S = j; render();
      if (!mine || !ed || ed.id !== mine || !modal || !modal.classList.contains("open")) { return; }
      var now = ruleById(mine);
      if (now && ruleFp(now) === was) { return; }   // 只是统计（触发次数、上次执行）变了
      var who = WBC.byText(changes), by = who ? "被" + who : "在别的页面或设备上", form = box.querySelector(".rl-form");
      if (!form) { return; }
      WBC.staleBar(form, now ? { text: "这条规则刚" + by + "改过（比如启用 / 停用）。你正在改的还没保存。", action: "载入最新",
        onAction: function () { if (ed && ed.id === mine) { openEditor(ruleById(mine), opener); } } }
        : { text: "这条规则刚" + by + "删掉了，保存不上。", action: "关闭", onAction: closeModal });
    });
  }

  function init() {
    root = document.getElementById("rulesApp");
    if (!root || !window.WBC) { return; }
    root.addEventListener("click", onClick);
    load().then(function () { loadRuns(); poll(); });
    if (WBC.onData) { WBC.onData(["rule", "rule_run"], live); }
  }

  if (document.readyState === "loading") { document.addEventListener("DOMContentLoaded", init); } else { init(); }
})();
