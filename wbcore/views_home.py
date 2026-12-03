"""首页卡片、日历、KPI 等页面片段。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math
from datetime import date, datetime, timedelta, timezone
from webui import (HOME_JS, CAL_JS, AG_JS, HOME_LAZY_JS, HOME_LAZY_CSS)  # noqa: E402  前端常量


def fmt_money(v, unit="元"):
    try:
        v = float(v or 0)
    except Exception:
        return "—"
    if abs(v) >= 10000:
        return f"{v / 10000:,.1f} 万{unit}"
    return f"{v:,.0f} {unit}"


def fmt_ton(kg):
    try:
        return f"{float(kg or 0) / 1000:,.1f} 吨"
    except Exception:
        return "—"


def fmt_price(v):
    return "—" if v is None else f"{v:,.0f}"


def age_text(at):
    if not at:
        return "未取到"
    s = int(time.time() - at)
    if s < 90:
        return "刚刚"
    if s < 3600:
        return f"{s // 60} 分钟前"
    return f"{s // 3600} 小时前"


def card_links():
    rows = "".join(f'<a class="ql" href="{esc_attr(u)}" target="_blank" rel="noopener"><b>{esc(n)} ↗</b><span>{esc(s)}</span></a>'
                   for n, u, s in QUICK_LINKS) or '<div class="meta">还没有快捷入口：去 <a href="/?mode=settings">系统设置 → 外部链接</a> 里加</div>'
    return ('<div class="widget wb-glass home-card" draggable="true" data-card="links">'
            '<div class="widget-h"><h2>' + icon("link") + '快捷入口</h2></div>'
            f'<div class="widget-b">{rows}</div></div>')


def card_weather_lazy():
    """首页用（2026-11-29）：卡片外壳照旧（拖动排序、瀑布流不变），内容占位，页面出来后由 HOME_LAZY_JS 取 /api/home/cards?ids=weather。"""
    return ('<div class="widget wb-glass home-card" draggable="true" data-card="weather">'
            f'<div class="widget-h"><h2>{icon("cloud")}天气</h2><span class="more">{esc(city_name())}</span></div>'
            '<div class="widget-b" data-lz="weather" data-lz-mode="inner">' + _skeleton(2) + '</div></div>')


def weather_body(w):
    if w and w.get("days"):
        today = date.today()
        cells = ""
        for i, d in enumerate(w["days"]):
            dt = date.fromisoformat(d["date"]) if d.get("date") else today
            nm = "今天" if i == 0 else ("明天" if i == 1 else "周" + "一二三四五六日"[dt.weekday()])
            cells += (f'<div class="wx-day"><div class="wd-nm">{nm}</div><div class="wd-ic">{WX_ICON.get(d["code"], "☀️")}</div>'
                      f'<div class="wd-t"><b>{d["max"]}°</b><span>{d["min"]}°</span></div></div>')
        body = (f'<div class="wx-now"><span class="wx-temp">{w["temp"]}°</span><span class="wx-cond">{WX_ICON.get(w.get("code", 0), "☀️")} {esc(w["cond"])}'
                f'<br><small>{w["days"][0]["min"]}°~{w["days"][0]["max"]}° · 湿度 {w["hum"]}% · 风 {w["wind"]} km/h</small></span></div>'
                f'<div class="wx-week">{cells}</div>')
    elif w:
        body = f'<div class="wx-now"><span class="wx-temp">{w["temp"]}°</span><span class="wx-cond">{esc(w["cond"])}</span></div>'
    else:
        body = '<div class="wx-now"><span class="wx-temp">—°</span><span class="wx-cond">未获取到<br><a href="/?wx=1">点此重试</a></span></div>'
    return body


def _cd_num(days):
    if days < 0:
        return f'已过 {-days}<small> 天</small>'
    if days == 0:
        return '就是今天'
    return f'{days}<small> 天</small>'


def card_countdown(today):
    try:
        cfg = countdown_load()
        rows_ = countdown_rows(today, cfg)
    except Exception:   # 读配置出错也要把节日显示出来
        cfg = {"hidden": [], "items": [], "saved": False}
        rows_ = [(nm, dt, n, True) for nm, dt, n in next_festivals(today)]
    rows = "".join(f'<div class="cd-row{"" if bi else " custom"}"><span class="cd-nm">{esc(nm)}</span><span class="cd-num">{_cd_num(days)}</span></div>'
                   for nm, dt, days, bi in rows_)
    if not rows:
        rows = '<div class="cd-empty">没有倒计时，点这里添加</div>'
    boot = {"today": today.isoformat(), "hidden": cfg.get("hidden") or [], "items": cfg.get("items") or [],
            "saved": bool(cfg.get("saved")),
            "builtin": [{"name": nm, "date": dt.isoformat(), "days": n} for nm, dt, n in next_festivals(today)]}
    js = json.dumps(boot, ensure_ascii=False).replace("</", "<\\/")
    return ('<div class="widget wb-glass home-card cd-card" draggable="true" data-card="countdown" id="cdCard" title="点我设置倒计时">'
            '<div class="widget-h"><h2>' + icon("timer") + '倒计时</h2><span class="cd-set-hint">设置</span></div>'
            f'<div class="widget-b"><div class="cd-rows" id="cdRows">{rows}</div></div>'
            f'<script type="application/json" id="cdBoot">{js}</script></div>')


CD_MODAL = ('<div class="cd-modal" id="cdModal"><div class="cd-modal-box wb-glass"><h3>倒计时设置</h3>'
            '<div class="sub">节日和自己加的都能删，所有设备同步。</div>'
            '<div class="cd-sec" id="cdBiSec">节日</div><div class="cd-list" id="cdBuiltin"></div>'
            '<div class="cd-sec">自己加的</div><div class="cd-list" id="cdList"></div>'
            '<div class="cd-add"><input id="cdName" type="text" placeholder="名称，比如 某客户交货" maxlength="20">'
            '<input id="cdDate" type="date"><button id="cdAddBtn" type="button">＋ 添加</button></div>'
            '<div class="cd-msg" id="cdMsg"></div>'
            '<button class="cd-close" id="cdCloseBtn" type="button">完成</button></div></div>')


def card_notes():
    return ('<div class="widget wb-glass s4">'
            '<div class="widget-h"><h2>' + icon("note") + '便签</h2><a class="more" href="' + ("/?mode=notes&cat=work" if ext.enabled("notes") else "/?mode=records") + '">' + ("工作记录" if ext.enabled("notes") else "工作档案") + ' →</a></div>'
            '<div class="widget-b"><div class="notes-add">'
            '<input id="notesInput" type="text" placeholder="写一句，回车保存" maxlength="200">'
            '<button class="btn" id="notesAddBtn" type="button">添加</button></div>'
            '<div class="notes-status" id="notesStatus"></div>'
            '<div class="notes-list" id="notesList"><div class="meta">加载中…</div></div></div></div>')


def work_records_html():
    return ('<div class="wr-page">'
            '<div class="wr-heading"><div><h2>工作记录档案</h2><p>记录客户与项目进展，按日期、客户/项目、分类筛选或搜索全文。</p></div>'
            '<button class="btn" id="wrAddBtn" type="button">＋ 新增记录</button></div>'
            '<div class="wr-summary" id="wrSummary">正在读取工作记录…</div>'
            '<details class="widget wb-glass wr-editor" id="wrEditor"><summary id="wrFormSummary">＋ 新增一条工作记录</summary>'
            '<form id="wrForm" class="wr-form"><input id="wrId" type="hidden">'
            '<div class="wr-form-grid">'
            f'<label>工作日期<input id="wrDate" type="date" value="{bj_today()}" required></label>'
            '<label>客户 / 项目<input id="wrCustomer" type="text" maxlength="120" placeholder="客户名称或项目名称"></label>'
            '<label>分类<input id="wrCategory" type="text" list="wrCategoryOptions" maxlength="40" placeholder="例如：客户跟进" required>'
            '<datalist id="wrCategoryOptions">' + "".join(f'<option value="{esc_attr(category)}">' for category in WORK_RECORD_CATEGORIES) + '</datalist></label>'
            '<label>提醒日期（可选）<input id="wrReminder" type="date"></label>'
            '<label class="wr-wide">工作内容<textarea id="wrContent" maxlength="8000" rows="3" required placeholder="今天做了什么？"></textarea></label>'
            '<label class="wr-wide">工作结果<textarea id="wrResult" maxlength="3000" rows="2" placeholder="沟通结果、报价情况或已完成事项"></textarea></label>'
            '<label class="wr-wide">下一步<textarea id="wrNext" maxlength="3000" rows="2" placeholder="下一步要做什么？"></textarea></label>'
            '</div><div class="wr-form-actions"><button class="btn" id="wrSaveBtn" type="submit">保存记录</button>'
            '<button class="wr-secondary" id="wrCancelBtn" type="button">取消</button><span id="wrFormStatus" role="status"></span></div></form></details>'
            '<section class="widget wb-glass wr-filter-panel"><div class="widget-h"><h2>筛选与搜索</h2><button class="wr-text-btn" id="wrResetBtn" type="button">清除筛选</button></div>'
            '<div class="widget-b"><div class="wr-filter-grid">'
            '<label class="wr-date-range">工作日期从<input id="wrFrom" type="date"></label><label class="wr-date-range">到<input id="wrTo" type="date"></label>'
            '<label>客户 / 项目<select id="wrCustomerFilter"><option value="">全部</option></select></label>'
            '<label>分类<select id="wrCategoryFilter"><option value="">全部</option></select></label>'
            '<label>提醒日期<select id="wrDueFilter"><option value="">不限</option><option value="has">有提醒</option>'
            '<option value="overdue">已逾期</option><option value="soon">未来 7 天</option></select></label>'
            '<label class="wr-search">全文搜索<input id="wrQuery" type="search" maxlength="120" placeholder="搜索客户、内容、结果、下一步等"></label>'
            '</div></div></section>'
            '<div class="wr-list" id="wrList"><div class="empty wb-glass">正在读取…</div></div>'
            '<button class="wr-more" id="wrMoreBtn" type="button" hidden>加载更多</button>'
            '</div><script src="/static/work-records.js?v=20261130wr3" defer></script>')


def card_status():
    return ('<div class="widget wb-glass home-card" draggable="true" data-card="status" id="sys">'
            '<div class="widget-h"><h2>' + icon("server") + '插件与系统状态</h2><a class="more" href="/?mode=plugins">插件 →</a></div>'
            '<div class="widget-b"><div class="status-list" id="statusList"><div class="meta">加载中…</div></div></div></div>')


_CAL_DAY_MEMO = {}   # date -> 信息（纯函数，结果只跟日期有关；2026-11-29 提速）


def cal_day_info(dd):
    """按日期记住 _cal_day_info 的结果，每次给一份拷贝（调用方改了也不影响缓存）。"""
    hit = _CAL_DAY_MEMO.get(dd)
    if hit is None:
        hit = _cal_day_info(dd)
        if len(_CAL_DAY_MEMO) > 2000:
            _CAL_DAY_MEMO.clear()
        _CAL_DAY_MEMO[dd] = hit
    return dict((k, list(v) if isinstance(v, list) else v) for k, v in hit.items())


def _cal_day_info(dd):
    """某一天的万年历信息：格子小字 + 黄历（干支、宜忌、冲煞、财神、值神、彭祖）。黄历用同目录的 lunar_python（6tail，MIT）。"""
    hol, term = holiday_name(dd), solar_term_on(dd)
    if hol:
        sub, sc = hol, "hol"
    elif term:
        sub, sc = term, "term"
    else:
        sub, sc = lunar_day_str(dd), ""
    info = {"d": dd.day, "sub": sub, "sc": sc}
    try:
        from lunar_python import Solar
        l = Solar.fromYmd(dd.year, dd.month, dd.day).getLunar()
        info.update({
            "lunar": l.getMonthInChinese() + "月" + l.getDayInChinese(),
            "gz": "%s年 %s月 %s日" % (l.getYearInGanZhi(), l.getMonthInGanZhi(), l.getDayInGanZhi()),
            "sx": l.getYearShengXiao(),
            "yi": l.getDayYi(), "ji": l.getDayJi(),
            "cs": "冲%s 煞%s" % (l.getDayChongDesc(), l.getDaySha()),
            "cai": "财神" + l.getDayPositionCaiDesc(),
            "zx": l.getZhiXing(),
            "ts": "%s（%s）" % (l.getDayTianShen(), l.getDayTianShenLuck()),
            "pz": l.getPengZuGan() + " " + l.getPengZuZhi(),
            "week": "星期" + "一二三四五六日"[dd.weekday()],
        })
    except Exception:
        pass
    return info


def cal_month(y, m):
    """万年历一个月：lead=1号前空几格（周日开头），days=每天信息。"""
    lead = (date(y, m, 1).weekday() + 1) % 7
    return {"y": y, "m": m, "lead": lead,
            "days": [cal_day_info(date(y, m, d)) for d in range(1, calendar.monthrange(y, m)[1] + 1)]}


def card_calendar(today):
    data = cal_month(today.year, today.month)
    cells = ['<td class="empty"></td>'] * data["lead"]
    for it in data["days"]:
        cls = ("today " if it["d"] == today.day else "") + "cal-pick"
        cells.append(f'<td class="{cls}" data-d="{it["d"]}"><div class="cal-day">{it["d"]}</div><div class="cal-sub {it["sc"]}">{esc(it["sub"])}</div></td>')
    while len(cells) % 7:
        cells.append('<td class="empty"></td>')
    rows = "".join("<tr>" + "".join(cells[i:i + 7]) + "</tr>" for i in range(0, len(cells), 7))
    table = ('<table class="cal" id="calTable"><tr><th>日</th><th>一</th><th>二</th><th>三</th><th>四</th><th>五</th><th>六</th></tr>'
             + rows + '</table>')
    nav = ('<span class="cal-nav"><button type="button" data-cal="-1" title="上个月">‹</button>'
           '<button type="button" data-cal="0" title="回到今天">今</button>'
           '<button type="button" data-cal="1" title="下个月">›</button></span>')
    payload = json.dumps({"today": today.isoformat(), "month": data}, ensure_ascii=False).replace("</", "<\\/")
    return ('<div class="widget wb-glass home-card" draggable="true" data-card="calendar">'
            f'<div class="widget-h"><h2>{icon("cal")}<span id="calTitle">{today.year}年{today.month}月</span></h2>{nav}</div>'
            f'<div class="widget-b">{table}<div class="cal-hub-legend" id="calHubLegend" hidden></div><div class="alm" id="calAlm"></div>'
            '<dialog class="cal-todo-dialog cal-day-todo-dialog wb-solid" id="calDayTodoDialog" aria-labelledby="calTodoHeading">'
            '<div class="cal-todo-dialog-head"><div><h3 id="calTodoHeading">当天待办</h3>'
            '<div class="cal-todo-date" id="calTodoDate"></div></div>'
            '<button type="button" class="cal-todo-dialog-close" id="calDayTodoClose" aria-label="关闭当天待办">×</button></div>'
            '<div class="cal-hub-list" id="calHubList" hidden></div>'
            '<div class="cal-todo-list" id="calTodoList"><div class="meta">正在读取待办…</div></div>'
            '<div class="cal-todo-feedback" id="calDayTodoFeedback" role="status" aria-live="polite"></div>'
            '<div class="cal-day-todo-actions"><button type="button" class="cal-todo-add" id="calDayTodoAdd">＋ 新待办</button></div></dialog>'
            '<dialog class="cal-todo-dialog wb-solid" id="calTodoDialog" aria-labelledby="calTodoDialogTitle">'
            '<div class="cal-todo-dialog-head"><h3 id="calTodoDialogTitle">新建日历待办</h3>'
            '<button type="button" class="cal-todo-dialog-close" id="calTodoClose" aria-label="关闭待办窗口">×</button></div>'
            '<form class="cal-todo-form" id="calTodoForm" hidden><input id="calTodoId" type="hidden">'
            '<label>待办内容<input id="calTodoTitle" type="text" maxlength="300" required placeholder="例如：跟进客户报价"></label>'
            '<div class="cal-todo-fields"><label>到期日期（可选）<input id="calTodoDueDate" type="date"></label>'
            '<label>到期时间（北京时间，可选）<input id="calTodoDueTime" type="time"></label></div>'
            '<label>提醒时间（北京时间，可选）<input id="calTodoReminder" type="datetime-local"></label>'
            '<label>优先级<select id="calTodoPriority"><option value="low">低</option><option value="normal" selected>普通</option><option value="high">高</option></select></label>'
            '<div class="cal-todo-time-note">日期和提醒均按北京时间解释</div>'
            '<div class="cal-todo-actions"><button type="submit" class="btn" id="calTodoSave">保存待办</button>'
            '<button type="button" class="cal-todo-analyze" id="calTodoAnalyze">AI 分析</button>'
            '<button type="button" class="cal-todo-cancel" id="calTodoCancel">取消</button>'
            '<span id="calTodoStatus" role="status"></span></div></form>'
            '<section class="cal-todo-analysis" id="calTodoAnalysis" hidden aria-live="polite"></section></dialog>'
            '</div></div>'
            f'<script>window.__CAL={payload};</script>' + ext_assets("cal", CAL_JS)
            + '<script src="/static/calendar-todos.js?v=20261202ct13"></script>'
            + '<script src="/static/calendar-hub.js?v=20261202ch4"></script>')


def home_slot(name, vis=None):
    """首页某个位置上、已启用的插件包放的卡片（kpi：日历区下面一整行；main1 / main2：左侧两张大卡，右侧是 Agent / 便签）。
    vis：首页布局里显示的卡片 id（2026-11-30）；省略 = 现读设置。隐藏的卡片不渲染。"""
    vis = _layout.visible_ids() if vis is None else vis
    return "".join(ext.safe_render(it["render"]) for it in ext.items("home")
                   if it["slot"] == name and it.get("cid") in vis)


def _skeleton(n=3):
    return '<div class="lz-sk" aria-hidden="true">' + '<i></i>' * n + '</div><span class="lz-msg meta">加载中…</span>'


def has_slot(name, vis=None):
    vis = _layout.visible_ids() if vis is None else vis
    return any(it["slot"] == name and it.get("cid") in vis for it in ext.items("home"))


# 首页懒加载（2026-11-29）：外部数据卡片（插件包放的 kpi / main1 / main2、天气）首屏只出占位，
# 页面出来后 HOME_LAZY_JS 按进入视口分批取 GET /api/home/cards?ids=…，内容和顺序跟原来一样。
# 2026-11-30：包用 r.home("card", data=…) 登记的小卡也走这里，id 是它的卡片 id（"pack:<包>:<key>"）。
LAZY_IDS = ("kpi", "main1", "main2", "weather")
CARD_DATA_TIMEOUT = 3.0   # 一张小卡取数最多等几秒（并行取，慢的那张单独显示「暂不可用」）
_LAZY_PH = {   # 占位的外层（outer 模式：取回来的 HTML 整个替换占位）
    "kpi": '<div class="g12 lz-ph lz-kpi" data-lz="kpi">',
    "main1": '<div class="widget wb-glass s8 lz-ph lz-main" data-lz="main1">',
    "main2": '<div class="widget wb-glass s8 lz-ph lz-main" data-lz="main2">',
}


def lazy_slot(name, vis=None):
    if not has_slot(name, vis):
        return ""
    return _LAZY_PH[name] + _skeleton(4 if name == "kpi" else 6) + '</div>'


# ---------------- 标准卡片数据 → HTML（docs/PLUGIN_DEV.md §18；用户插件卡片在浏览器里由 PLH_JS 按同一套画） ----------------
CARD_LIMITS = {"title": 60, "sub": 80, "badge": 8, "value": 16, "unit": 8, "label": 30, "delta": 16, "text": 2000,
               "empty": 40, "note": 60, "action": 8, "msg": 60}
CARD_ITEMS_MAX = 6
CARD_ACTIONS_MAX = 2


def _cut(v, n, one_line=True):
    if v is None:
        return ""
    if isinstance(v, bool):
        v = "是" if v else "否"
    v = v if isinstance(v, str) else str(v)
    if one_line:
        v = " ".join(v.split())
    return v if len(v) <= n else v[:n - 1] + "…"


def _href(u):
    return u if ext.same_origin_url(u) else ""


_MARK_COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")


def card_mark(m):
    """列表条目可选的小徽标（2026-12-02，只增）：{"text": 1–2 个字, "color": "#rrggbb", "title": ≤20 字}，
    画成 badge 左边一个白字小方块（如邮箱的服务商 G / Q）。格式不对就不画。"""
    if not isinstance(m, dict):
        return ""
    t = _cut(m.get("text"), 2)
    c = m.get("color") if isinstance(m.get("color"), str) and _MARK_COLOR.match(m.get("color")) else "#64748b"
    if not t.strip():
        return ""
    ti = _cut(m.get("title"), 20)
    return ('<span class="hc-mk" style="background:' + c + '"' + (' title="' + esc_attr(ti) + '" aria-label="' + esc_attr(ti) + '"' if ti else '')
            + '>' + esc(t) + '</span>')


def card_body(d):
    """包的小卡 data() 返回值 → 卡片内容 HTML。所有文字转义；链接只认同源；字数按 CARD_LIMITS 截断。"""
    if not isinstance(d, dict):
        raise ValueError("卡片数据要是对象")
    if d.get("ok") is False:
        msg = _cut(d.get("msg"), CARD_LIMITS["msg"])
        return '<div class="hc-err meta">暂不可用' + ("：" + esc(msg) if msg else "") + '</div>'
    t = d.get("type") or "list"
    empty = '<div class="hc-empty meta">' + esc(_cut(d.get("empty") or "暂无内容", CARD_LIMITS["empty"])) + '</div>'
    if t == "metric":
        v = _cut(d.get("value"), CARD_LIMITS["value"])
        if not v:
            body = empty
        else:
            u, lb, dl = (_cut(d.get(k), CARD_LIMITS[k]) for k in ("unit", "label", "delta"))
            inner = ('<div class="plh-m">' + esc(v) + ('<small>' + esc(u) + '</small>' if u else '') + '</div>'
                     + ('<div class="plh-ml">' + esc(lb) + (' · ' + esc(dl) if dl else '') + '</div>' if (lb or dl) else ''))
            h = _href(d.get("url"))
            body = '<a class="hc-metric" href="' + esc_attr(h) + '">' + inner + '</a>' if h else '<div class="hc-metric">' + inner + '</div>'
    elif t == "text":
        x = _cut(d.get("text"), CARD_LIMITS["text"], one_line=False)
        body = '<div class="plh-x hc-text">' + esc(x) + '</div>' if x.strip() else empty
    elif t == "list":
        rows = []
        items = d.get("items") if isinstance(d.get("items"), list) else []
        for it in items[:CARD_ITEMS_MAX]:
            if not isinstance(it, dict):
                continue
            ti = _cut(it.get("title"), CARD_LIMITS["title"])
            if not ti:
                continue
            sub, bd = _cut(it.get("sub"), CARD_LIMITS["sub"]), _cut(it.get("badge"), CARD_LIMITS["badge"])
            inner = ('<span class="hc-row"><span class="hc-t">' + esc(ti) + '</span>' + card_mark(it.get("mark"))
                     + ('<span class="hc-b">' + esc(bd) + '</span>' if bd else '') + '</span>'
                     + ('<small class="hc-s">' + esc(sub) + '</small>' if sub else ''))
            h = _href(it.get("url"))
            rows.append('<li>' + ('<a href="' + esc_attr(h) + '">' + inner + '</a>' if h else inner) + '</li>')
        body = '<ul class="plh-l hc-list">' + "".join(rows) + '</ul>' if rows else empty
    else:
        raise ValueError("卡片 type 只能是 list / metric / text")
    foot = ""
    acts = []
    for a in (d.get("actions") if isinstance(d.get("actions"), list) else [])[:CARD_ACTIONS_MAX]:
        if isinstance(a, dict) and _href(a.get("url")) and _cut(a.get("text"), CARD_LIMITS["action"]):
            acts.append('<a class="hc-act" href="' + esc_attr(a["url"]) + '">' + esc(_cut(a.get("text"), CARD_LIMITS["action"])) + '</a>')
    note = _cut(d.get("note"), CARD_LIMITS["note"])
    if acts or note:
        foot = ('<div class="hc-foot">' + "".join(acts)
                + ('<span class="hc-note">' + esc(note) + '</span>' if note else '') + '</div>')
    return body + foot


def card_small(c):
    """包用 r.home("card", …) 登记的小卡：外壳（标题、拖动、更多 →）首屏就出，内容占位，进视口再取。"""
    it = c["item"]
    more = ('<a class="more" href="' + esc_attr(it["url"]) + '">' + esc(it["link"]) + ' →</a>') if it.get("url") else ""
    try:
        ic = icon(it["icon"]) if it.get("icon") else ""
    except KeyError:
        ic = ""
    every = (' data-hc-every="%d"' % it["every"]) if it.get("every") else ""
    live = (' data-live="%s"' % esc_attr(" ".join(it["live"]))) if it.get("live") else ""   # 实时更新：只在这些数据变了时重取（2026-12-02）
    return ('<div class="widget wb-glass home-card hc-card" draggable="true" data-card="' + esc_attr(c["id"]) + '"' + every + live + '>'
            '<div class="widget-h"><h2>' + ic + esc(c["title"]) + '</h2>' + more + '</div>'
            '<div class="widget-b" data-lz="' + esc_attr(c["id"]) + '" data-lz-mode="inner">' + _skeleton(3) + '</div></div>')


def card_agent_actions():
    """内核卡「Agent 最近做了什么」（2026-12-02，wbcore/journal.py）：外壳首屏就出，内容进视口再取（/api/home/cards?ids=agent_actions）；
    点哪一条、点「全部」都在首页打开弹窗（static/agent-actions.js），每条能撤销。"""
    return ('<div class="widget wb-glass home-card hc-card aa-card" draggable="true" data-card="agent_actions" data-hc-every="300" data-live="agent_action">'
            '<div class="widget-h"><h2>' + icon("agent") + 'Agent 最近做了什么</h2>'
            '<a class="more" href="/?aa=all" data-aa-open="all">全部 →</a></div>'
            '<div class="widget-b" data-lz="agent_actions" data-lz-mode="inner">' + _skeleton(3) + '</div></div>')


AA_VER = "20261203aa6"   # 改了 static/agent-actions.js / agent-actions.css 记得改这里（test_agent_actions 断言）
AA_ASSETS = ('<link rel="stylesheet" href="/static/agent-actions.css?v=' + AA_VER + '">'
             '<script src="/static/agent-actions.js?v=' + AA_VER + '" defer></script>')
AA_MODAL = ('<div class="cd-modal aa-modal" id="aaModal" role="dialog" aria-modal="true" aria-labelledby="aaTitle">'
            '<div class="cd-modal-box wb-glass aa-box"><div class="aa-top"><h3 id="aaTitle">Agent 最近做了什么</h3>'
            '<button type="button" class="aa-x" id="aaClose" aria-label="关闭">×</button></div>'
            '<div class="sub">Agent 和联动规则改过的东西都记在这里，7 天内能一键撤销，30 天后自动清掉；你之后又改过的不会被盖掉。</div>'
            '<div class="aa-list" id="aaList" role="list"><div class="meta">加载中…</div></div>'
            '<div class="hl-btns"><button type="button" class="hl-reset aa-more" id="aaMore" hidden>加载更多</button>'
            '<button type="button" class="hl-reset aa-clear" id="aaClear" aria-label="清空全部操作记录">清空</button>'
            '<button type="button" class="cd-close aa-done" id="aaDone">完成</button></div></div></div>')


def _card_data_all(cards):
    """并行取几张小卡的数据，每张最多 CARD_DATA_TIMEOUT 秒：{id: (ok, html, msg)}。"""
    res = {}

    def one(c):
        try:
            d = c["item"]["data"]()
            if isinstance(d, dict) and d.get("ok") is False:
                res[c["id"]] = (False, "", _cut(d.get("msg"), CARD_LIMITS["msg"]))
            else:
                res[c["id"]] = (True, card_body(d), "")
        except Exception as e:
            print("[home] 卡片 %s 出错：%r" % (c["id"], e), flush=True)
            res[c["id"]] = (False, "", "")
    ths = []
    for c in cards:
        t = threading.Thread(target=one, args=(c,), daemon=True)
        t.start()
        ths.append((c, t))
    end = time.time() + CARD_DATA_TIMEOUT
    for c, t in ths:
        t.join(max(0.0, end - time.time()))
        if c["id"] not in res:
            print("[home] 卡片 %s 超时" % c["id"], flush=True)
    return {c["id"]: res.get(c["id"], (False, "", "超时")) for c in cards}


def lazy_cards(ids):
    """/api/home/cards：{id: {ok, html, msg?}}；一张出错只影响那一张。隐藏的卡片、不认识的 id 不返回。"""
    out = {}
    cat = _layout.catalog()
    vis = _layout.visible_ids(cat)
    small = {c["id"]: c for c in cat if c["kind"] == "pack" and c.get("slot") == "card" and c["id"] in vis}
    want = []
    for i in ids:
        if i in out:
            continue
        if i in small:
            if small[i] not in want:
                want.append(small[i])
            continue
        if i == "agent_actions":   # 内核卡（2026-12-02）：隐藏了就不返回
            if i in vis:
                try:
                    out[i] = {"ok": True, "html": card_body(_journal.home_card())}
                except Exception as e:
                    print("[home] 卡片 agent_actions 出错：%r" % (e,), flush=True)
                    out[i] = {"ok": False, "html": ""}
            continue
        if i not in LAZY_IDS:
            continue
        try:
            html = weather_body(peek_weather()) if i == "weather" else home_slot(i, vis)
            out[i] = {"ok": True, "html": html}
        except Exception as e:
            print("[home] 卡片 %s 出错：%r" % (i, e), flush=True)
            out[i] = {"ok": False, "html": ""}
    for cid, (ok, html, msg) in _card_data_all(want).items():
        out[cid] = {"ok": ok, "html": html}
        if msg:
            out[cid]["msg"] = msg
    return out


def _main_rows(eff=None, vis=None):
    """下方大卡片区：按首页布局的顺序把插件包的宽卡片（8 格）和 Agent / 便签（窄，4 格）两两排成一行。
    默认顺序（宽卡片、Agent、宽卡片、便签）；没有宽卡片时 Agent 和便签各占半行（同改动前）；
    一行只剩一张时占满整行（hl-one）。"""
    eff = _layout.effective() if eff is None else eff
    vis = {c["id"]: True for c in eff if c["on"]} if vis is None else vis
    units, seen = [], set()
    for c in eff:
        if c["region"] != "main" or not c["on"]:
            continue
        u = c.get("slot") or c["id"]
        if u in seen:
            continue
        seen.add(u)
        units.append(u)
    rows, cur, w = [], [], 0
    for u in units:
        uw = 8 if u in ("main1", "main2") else 4
        if cur and w + uw <= 12 and len(cur) < 2:
            cur.append(u)
            w += uw
        else:
            if cur:
                rows.append(cur)
            cur, w = [u], uw
    if cur:
        rows.append(cur)

    def html_of(u):
        if u in ("main1", "main2"):
            return lazy_slot(u, vis)
        return card_agents() if u == "agents" else card_notes()
    half = lambda h: h.replace('<div class="widget wb-glass s4">', '<div class="widget wb-glass hs">', 1)
    out = ""
    for row in rows:
        if len(row) == 1:
            out += '<div class="g12 hl-one">' + html_of(row[0]) + '</div>'
        elif all(u not in ("main1", "main2") for u in row):
            out += '<div class="g12">' + "".join(half(html_of(u)) for u in row) + '</div>'
        else:
            out += '<div class="g12">' + "".join(html_of(u) for u in row) + '</div>'
    return out


def plugin_cards(eff=None):
    """已启用用户插件放到首页的卡片：先出空壳，页面脚本（PLH_JS）按 every 秒去调插件的只读能力再画。
    2026-11-30：按首页布局过滤隐藏的、按设置的顺序排。"""
    try:
        eff = _layout.effective() if eff is None else eff
        cards = [c["card"] for c in eff if c["region"] == "plugins" and c["on"]]
    except Exception as ex:
        print("[home] 插件卡片出错：%r" % ex, flush=True)
        return ""
    if not cards:
        return ""
    h = []
    for c in cards:
        meta = json.dumps({"p": c["plugin"], "a": c["action"], "t": c["type"], "e": c["every"], "q": c["params"]},
                          ensure_ascii=False)
        h.append('<div class="widget wb-glass %s pl-home" data-plh="%s"><div class="widget-h"><h2>%s</h2>'
                 '<a class="more" href="/?mode=plugins&amp;view=%s">%s ›</a></div>'
                 '<div class="widget-b"><div class="plh-b meta">加载中…</div><div class="plh-f"></div></div></div>'
                 % ("s12" if c["size"] == "full" else "hs", esc_attr(meta), esc(c["title"]), esc_attr(c["plugin"]), esc(c["name"])))
    return '<div class="g12 plh-row">' + "".join(h) + '</div>' + ext_assets("plh", "<script>" + PLH_JS + "</script>")


HOME_LAYOUT_VER = "20261202hl2"   # 改了 static/home-layout.js / home-layout.css 记得改这里（测试里也断言）
HOME_LAYOUT_ASSETS = ('<link rel="stylesheet" href="/static/home-layout.css?v=' + HOME_LAYOUT_VER + '">'
                      '<script src="/static/home-layout.js?v=' + HOME_LAYOUT_VER + '" defer></script>')
HL_MODAL = ('<div class="cd-modal hl-modal" id="hlModal" role="dialog" aria-modal="true" aria-labelledby="hlTitle">'
            '<div class="cd-modal-box wb-glass hl-box"><div class="hl-top"><h3 id="hlTitle">编辑首页</h3>'
            '<button type="button" class="hl-x" id="hlClose" aria-label="关闭">×</button></div>'
            '<div class="sub">开关决定首页显示哪些卡片，↑ ↓ 调顺序（在各自区域里）。所有设备同步；隐藏不影响插件本身。</div>'
            '<div class="hl-list" id="hlList"><div class="meta">加载中…</div></div>'
            '<div class="cd-msg" id="hlMsg" role="status" aria-live="polite"></div>'
            '<div class="hl-btns"><button type="button" class="hl-reset" id="hlReset">恢复默认</button>'
            '<button type="button" class="cd-close hl-done" id="hlDone">完成</button></div></div></div>')


def home_html():
    today = date.today()
    cat = _layout.catalog()
    try:
        s = _layout.load()
        eff = _layout.effective(cat, s)
        saved = s["order"] is not None
    except Exception as e:   # 读设置出错：按默认首页
        print("[home] 首页布局读取出错，按默认：%r" % (e,), flush=True)
        eff = [dict(c, on=c["default_on"]) for c in cat]
        saved = True
    vis = {c["id"]: True for c in eff if c["on"]}
    core = {"calendar": lambda: card_calendar(today), "countdown": lambda: card_countdown(today),
            "weather": card_weather_lazy, "links": card_links, "status": card_status, "agent_actions": card_agent_actions}
    grid, titles = "", []
    for c in eff:
        if c["region"] != "grid" or not c["on"]:
            continue
        try:
            grid += core[c["id"]]() if c["id"] in core else card_small(c)
        except Exception as e:
            print("[home] 卡片 %s 出错：%r" % (c["id"], e), flush=True)
            continue
        titles.append(c["title"])
    boot = json.dumps({"saved": saved})   # 页面只要知道服务器有没有排过序（没有才搬旧的本地排序）
    head = ('<div class="hl-head"><div class="more-h more-top" id="moreH"><span class="ar">▾</span>'
            '<span class="hl-tt">' + esc(" · ".join(titles) or "顶部卡片区") + '</span>'
            '<small class="hl-drag" style="font-weight:400;color:var(--faint)">（可拖动排序）</small></div>'
            '<button type="button" class="hl-edit" id="hlEdit" title="选择首页显示哪些卡片、调整顺序">编辑首页</button></div>')
    return ('<div class="home-wrap">'
            + head
            + f'<div class="home-grid" id="homeGrid">{grid}</div>'
            + lazy_slot("kpi", vis)
            + plugin_cards(eff)
            + _main_rows(eff, vis)
            + f'{CD_MODAL}{HL_MODAL}{AA_MODAL}<script type="application/json" id="hlBoot">{boot}</script></div>'
            + HOME_LAZY_CSS + HOME_LAYOUT_ASSETS + AA_ASSETS + ext_assets("home", HOME_JS) + ext_assets("ag", AG_JS)
            + ext_assets("lz", HOME_LAZY_JS))


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.plugins import packs as ext
from wbcore.plugins import host as _ph
from webui import PLH_JS
from wbcore.cncal import countdown_load, countdown_rows, holiday_name, lunar_day_str, next_festivals, solar_term_on
from wbcore.config import QUICK_LINKS
from wbcore.remote import peek
from wbcore.util import bj_today, esc, esc_attr
from wbcore.views_assets import ext_assets, icon
from wbcore.views_pages import card_agents
from wbcore.views_shell import peek_weather
from wbcore.weather import CITY_NAME, WX_ICON, city_name
from wbcore import homelayout as _layout
from wbcore import journal as _journal
from wbcore.work_records import WORK_RECORD_CATEGORIES
