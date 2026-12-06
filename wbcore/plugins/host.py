"""用户插件（plugins/<id>/，插件 API v2）：manifest 校验、启停、设置、ctx、子进程执行、定时、互通登记与下线收尾。

- 插件放在 plugins/<id>/：manifest.json（必须）+ 可选 plugin.py（handle(ctx, name, args) / run(ctx)）。
- 启用状态存 data/plugins_state.json；插件自己的数据在 data/plugins/<id>/（store.json、settings.json、plugin.log），
  和代码分开，停用/删代码都不动数据。
- 互通（第三期）：manifest 的 provides（能力）、emits（事件）、calendar（日程来源）、source（数据源 → 能力 <id>.source）
  在启用时登记进能力注册表 / 事件总线（provider = "plugin:<id>"），停用、删除、升级时自动注销；引用它们的联动规则标「失效」并暂停。
  能力名必须以「<id>.」开头，插件 id 不能是内核 / 第一方包用的领域名，重名直接拒绝启用。
  能力被调用时由注册表转到这里：起子进程跑 handle(ctx, 能力全名, args)，带超时、并发上限。
- plugin.py 不在工作台进程里导入：每次调用起一个独立子进程（wbcore/plugins/child.py，python3 -I，环境变量清空），
  ctx 的每个方法经管道请内核代办（含 ctx.call / ctx.emit：按 plugin:<id> 身份走注册表 / 事件总线，权限和第一方一致）；
  超时整组进程 kill，崩溃/sys.exit/死循环都带不走工作台。约定（个人自用、从宽，见 docs/PLUGIN_DEV.md §0.3）：
  防出错、能停，不防恶意代码；子进程可直接联网、读写自己的数据目录；AST 检查只给提示，语法错误才挡启用。
- packs/ 是随仓受信任的第一方代码，通过 packs.py 挂载，不走这里。
契约见 docs/PLUGIN_DEV.md §1–§10。
"""
import ast
import collections
import copy
import ipaddress
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from wbcore import util as _util

PLUGIN_API_VERSION = 2
ID_RE = re.compile(r"[a-z][a-z0-9_]{1,31}")
ACTION_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")     # 设置项名
PROVIDES_MAX = 30
EMITS_MAX = 20
CAP_TIMEOUT_MAX = 120                  # 和 capabilities.MAX_TIMEOUT 一致
CAP_CONCURRENCY = 4                    # 同一插件同时在跑的能力子进程上限，多了 429
CALLS_PER_RUN = 50                     # 一次 handle/run 里 ctx.call 最多几次
CALL_PER_MIN = 120                     # 同一插件每分钟 ctx.call 上限
EMIT_PER_MIN = 60                      # 同一插件每分钟 ctx.emit 上限
# 内核 / 第一方包用的领域名：用户插件 id 不能用（能力名以 id 开头，免得冒充内核能力）。运行时再查注册表里实际在用的。
RESERVED_IDS = ("core", "calendar", "data", "todos", "todo", "notify", "agent", "agents", "rules", "rule", "events", "event",
                "plugin", "plugins", "pack", "packs", "user", "users", "system", "work_record", "work_records", "countdown",
                "handoff", "capabilities", "capability", "workbench", "wb", "chat", "files", "notes", "mindmap", "mail",
                "settings", "auth", "admin")
CAP_KEYS = ("name", "desc", "mode", "risk", "schema", "agent", "rule_action", "timeout", "label", "ask")
EMIT_KEYS = ("name", "desc", "schema", "sample", "label")
LEGACY_ACTIONS_HINT = (
    "旧的 actions 写法已删除，请改成 provides（能力）："
    "每个操作写成 {\"name\": \"<插件 id>.<动作>\", \"mode\": \"read\" 或 \"write\", \"desc\": \"…\", "
    "\"schema\": {\"参数\": {\"type\": \"string\", \"required\": true}}}，"
    "原来的 write:true → mode \"write\"，risk:\"high\" 照旧，params 的 str/number/int/bool → schema 的 string/number/integer/boolean；"
    "plugin.py 的 handle(ctx, name, args) 收到的 name 是能力全名。例："
    "\"provides\": [{\"name\": \"price_alert.list\", \"mode\": \"read\", \"desc\": \"看目标价\"}, "
    "{\"name\": \"price_alert.set\", \"mode\": \"write\", \"desc\": \"设目标价\", "
    "\"schema\": {\"product\": {\"type\": \"string\", \"required\": true}, \"target\": {\"type\": \"number\", \"required\": true}}}]。"
    "见 docs/PLUGIN_DEV.md §2")
SETTING_TYPES = ("text", "number", "secret")
MANIFEST_MAX = 64 * 1024
STORE_MAX = 1024 * 1024
LOG_MAX = 256 * 1024
RESULT_MAX = 256 * 1024
ACTION_TIMEOUT = 15
RUN_TIMEOUT = 60
FAIL_LIMIT = 5                         # 连续失败这么多次自动停用
NOTIFY_PER_HOUR = 20
HTTP_MAX = 2 * 1024 * 1024
TIMEOUT_MAX = 600                      # manifest 里 timeout 最多放宽到 10 分钟
CODE_MAX = 512 * 1024
CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "child.py")
# 仅做提示：AST 检查可绕过，不是安全边界；命中只在插件页列「提示」，不挡启用。
BANNED_MODULES = ("subprocess", "ctypes", "multiprocessing", "socket", "shutil", "pty", "signal", "importlib", "builtins", "app", "wbcore")
BANNED_CALLS = ("eval", "exec", "compile", "__import__", "open", "breakpoint", "input", "globals", "setattr", "delattr")
BANNED_ATTRS = ("system", "popen", "spawn", "execv", "execve", "execl", "fork", "kill", "remove", "unlink", "rmdir", "removedirs",
                "rename", "replace", "chmod", "chown", "makedirs", "mkdir", "putenv", "environ")
SECRET_FILES = ("auth.json", "sessions.json", "agent_tokens.json", "navidrome.json", "qweather_key")   # 另加各插件包登记的密钥文件名，见 _secret_files()

_lock = threading.RLock()
_REG = {}          # id -> 条目（扫描结果 + 运行状态）
_SEMS = {}         # id -> 能力子进程并发信号量
_RATES = {}        # (id, "call"|"emit") -> deque[time]
_scanned = False
_started = False


# ---------------- 文件 ----------------
def _state_root():
    """自定义插件运行目录的根；BASE 是 config.STATE_DIR 的兼容别名。"""
    return os.path.abspath(BASE)


def _plugins_dir():
    # 用户安装的插件代码必须和启用状态、数据一起留在宿主机状态挂载中。
    # 第一方 packs/ 不在这里；它始终由 wbcore.plugins.packs 从代码目录读取。
    return os.path.join(_state_root(), "plugins")


def _data_root():
    return os.path.join(_state_root(), "data")


def _state_file():
    return os.path.join(_data_root(), "plugins_state.json")


def _pdata(pid, name=""):
    d = os.path.join(_data_root(), "plugins", pid)
    return os.path.join(d, name) if name else d


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception:
        try:   # 坏文件留个备份，不让它把整个功能拖死
            os.replace(path, path + ".bad-%d" % int(time.time()))
        except Exception:
            pass
        return default


def _write_json(path, obj):
    _util.atomic_write_json(path, obj, mode=None, indent=1, makedirs=True)


def _state():
    s = _read_json(_state_file(), {})
    if not isinstance(s, dict):
        s = {}
    if not isinstance(s.get("enabled"), dict):
        s["enabled"] = {}
    return s


CARD_TYPES = ("list", "table", "metric", "text")


def validate_cards(cards, readable):
    """首页卡片：[{title, capability, type, params?, every?, size?}]，capability 只能是本插件的 read 能力（或 <id>.source）。"""
    if not isinstance(cards, list) or len(cards) > 4:
        return ["cards 要是列表（最多 4 张）"]
    errs = []
    for i, c in enumerate(cards):
        w = "cards[%d]" % i
        if not isinstance(c, dict):
            errs.append(w + " 要是对象"); continue
        if "action" in c:
            errs.append(w + ".action 是旧写法：改成 \"capability\": \"<插件 id>.<能力>\"（本插件的 read 能力或 <插件 id>.source）")
        t = c.get("title")
        if not isinstance(t, str) or not t.strip() or len(t) > 20:
            errs.append(w + ".title 要是 1–20 个字")
        if c.get("capability") not in readable:
            errs.append(w + ".capability 要是本插件 provides 里 mode=read 的能力（或 <插件 id>.source）")
        if c.get("type", "list") not in CARD_TYPES:
            errs.append(w + ".type 只能是 " + " / ".join(CARD_TYPES))
        if not isinstance(c.get("params", {}), dict):
            errs.append(w + ".params 要是对象")
        e = c.get("every", 300)
        if isinstance(e, bool) or not isinstance(e, int) or not 30 <= e <= 86400:
            errs.append(w + ".every 要是 30–86400 的整数（秒）")
        if c.get("size", "half") not in ("half", "full"):
            errs.append(w + ".size 只能是 half / full")
        if "id" in c and (not isinstance(c["id"], str) or not re.fullmatch(r"[a-z0-9_]{1,24}", c["id"])):
            errs.append(w + ".id 要是 1–24 个小写字母 / 数字 / 下划线（首页「编辑首页」靠它记开关和顺序，可省）")
    return errs


def _pluginsrc():
    from wbcore.plugins import source as pluginsrc
    return pluginsrc


def forget(pid):
    """插件文件夹已被删除（移到回收站）：从内存登记里去掉，列表里不再显示。"""
    with _lock:
        _REG.pop(pid, None)


def plugin_has_page(pid):
    with _lock:
        e = _REG.get(pid)
        return bool(e and os.path.isfile(os.path.join(e.get("path") or "", "page", "index.html")))


def plugin_status(pid):
    with _lock:
        e = _REG.get(pid)
        return e.get("status") if e else None


def home_cards():
    """已启用插件放到首页的卡片（short = 能力名去掉「<id>.」，前端调 /api/plugins/<id>/<short>）。"""
    out = []
    with _lock:
        for pid in sorted(_REG):
            e = _REG[pid]
            if e.get("status") != "on":
                continue
            m = e.get("manifest") or {}
            used = set()
            for i, c in enumerate(m.get("cards") or []):
                # 首页布局（2026-11-30）用的 id："plugin:<插件 id>:<cards[].id>"，没写 id 用能力名去掉「<id>.」，重了加序号
                cid = c.get("id") or c["capability"][len(pid) + 1:].replace(".", "_")[:24] or "card"
                if cid in used:
                    cid = "%s_%d" % (cid[:20], i + 1)
                used.add(cid)
                out.append({"plugin": pid, "name": str(m.get("name") or pid), "title": c["title"],
                            "action": c["capability"][len(pid) + 1:], "type": c.get("type", "list"),
                            "params": c.get("params") or {}, "every": c.get("every", 300), "size": c.get("size", "half"),
                            "cid": "plugin:%s:%s" % (pid, cid)})
    return out


def _save_state(s):
    _write_json(_state_file(), s)


# ---------------- manifest ----------------
def _taken_prefix(pid):
    """注册表 / 事件总线里，有别的提供方在用「<pid>.」开头的名字吗？返回那个提供方，没有返回 ""。"""
    me = "plugin:" + pid
    try:
        for c in _caps.all_caps(pid + "."):
            if c["provider"] != me:
                return c["provider"]
        for ev in _events.all_events():
            if ev["name"].startswith(pid + ".") and ev["provider"] != me:
                return ev["provider"]
    except Exception:
        pass
    return ""


def _validate_provides(pid, provs, has_source):
    errs, names = [], []
    if not isinstance(provs, list) or len(provs) > PROVIDES_MAX:
        return ["provides 要是列表（最多 %d 个能力）" % PROVIDES_MAX], names
    for i, p in enumerate(provs):
        w = "provides[%d]" % i
        if not isinstance(p, dict):
            errs.append(w + " 要是对象"); continue
        n = p.get("name")
        if not isinstance(n, str) or len(n) > 64 or not _caps.NAME_RE.fullmatch(n):
            errs.append(w + ".name 要是小写、点分 2–4 段的能力名，如 \"%s.list\"" % pid); continue
        w = "能力 %s" % n
        if not n.startswith(pid + "."):
            errs.append(w + "：名字必须以「%s.」开头（插件只能提供自己名下的能力，不能冒充内核或别的插件）" % pid)
        if n in names:
            errs.append(w + " 重复了")
        if has_source and n == pid + ".source":
            errs.append(w + "：写了 source 就自动有这个能力，不能再自己声明")
        names.append(n)
        bad = sorted(set(p) - set(CAP_KEYS))
        if bad:
            errs.append(w + " 有不认识的字段：%s（可用：%s）" % (", ".join(bad), ", ".join(CAP_KEYS)))
        d = p.get("desc")
        if not isinstance(d, str) or not d.strip() or len(d) > 300:
            errs.append(w + "：desc 要写一句话说明（≤300 字，Agent 靠它判断什么时候用）")
        if p.get("mode") not in _caps.MODES:
            errs.append(w + "：mode 只能是 read / write（会改数据就写 write）")
        if p.get("ask") is not None and (p.get("ask") not in _caps.ASKS or p.get("mode") != "write"):
            errs.append(w + "：ask 只能是 send / delete / restore / spend，且只给 mode=write")
        if p.get("risk", "normal") not in _caps.RISKS:
            errs.append(w + "：risk 只能是 normal / high（删除、对外发送、花钱、访问外部服务写 high）")
        try:
            _caps._check_schema(p.get("schema"))
        except ValueError as ex:
            errs.append(w + "：schema 不对：%s" % ex)
        for k in ("agent", "rule_action"):
            if k in p and not isinstance(p[k], bool):
                errs.append(w + "：%s 要是 true / false" % k)
        if p.get("rule_action") is True and (p.get("mode") != "write" or p.get("risk", "normal") != "normal"):
            errs.append(w + "：只有 mode=write 且 risk=normal 的能力能当联动动作（rule_action）")
        to = p.get("timeout")
        if to is not None and (isinstance(to, bool) or not isinstance(to, int) or not 1 <= to <= CAP_TIMEOUT_MAX):
            errs.append(w + "：timeout 要是 1–%d 的整数（秒）" % CAP_TIMEOUT_MAX)
        lb = p.get("label")
        if lb is not None and (not isinstance(lb, str) or len(lb) > 40):
            errs.append(w + "：label 要是 ≤40 字的文字")
    return errs, names


def _validate_emits(pid, emits):
    errs, names = [], []
    if not isinstance(emits, list) or len(emits) > EMITS_MAX:
        return ["emits 要是列表（最多 %d 个事件）" % EMITS_MAX]
    for i, ev in enumerate(emits):
        w = "emits[%d]" % i
        if not isinstance(ev, dict):
            errs.append(w + " 要是对象"); continue
        n = ev.get("name")
        if not isinstance(n, str) or len(n) > 64 or not _events.NAME_RE.fullmatch(n):
            errs.append(w + ".name 要是小写、点分 2–3 段的事件名，如 \"%s.added\"" % pid); continue
        w = "事件 %s" % n
        if not n.startswith(pid + "."):
            errs.append(w + "：名字必须以「%s.」开头" % pid)
        if n in names:
            errs.append(w + " 重复了")
        names.append(n)
        bad = sorted(set(ev) - set(EMIT_KEYS))
        if bad:
            errs.append(w + " 有不认识的字段：%s（可用：%s）" % (", ".join(bad), ", ".join(EMIT_KEYS)))
        d = ev.get("desc")
        if not isinstance(d, str) or not d.strip() or len(d) > 300:
            errs.append(w + "：desc 要写一句话说明（≤300 字）")
        try:
            sc = _events._check_schema(n, ev.get("schema"))
            if ev.get("sample") is not None:
                _caps.validate(sc, ev["sample"])
        except ValueError as ex:
            errs.append(w + "：%s" % ex)
        lb = ev.get("label")
        if lb is not None and (not isinstance(lb, str) or len(lb) > 40):
            errs.append(w + "：label 要是 ≤40 字的文字")
    return errs


def _validate_calendar(cal):
    if cal is None:
        return []
    if not isinstance(cal, dict) or set(cal) - {"label", "color"}:
        return ["calendar 要写成 {\"label\": \"日历里显示的来源名\", \"color\": \"#2563eb\"}（都可省）"]
    errs = []
    lb = cal.get("label")
    if lb is not None and (not isinstance(lb, str) or not lb.strip() or len(lb) > 40):
        errs.append("calendar.label 要是 1–40 字")
    c = cal.get("color")
    if c is not None and (not isinstance(c, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", c)):
        errs.append("calendar.color 要是 #rrggbb")
    return errs


def validate_manifest(m, dirname):
    """返回错误列表（人话）。空列表 = 合格。"""
    errs = []
    if not isinstance(m, dict):
        return ["manifest.json 不是一个 JSON 对象"]
    pid = m.get("id")
    if not isinstance(pid, str) or not ID_RE.fullmatch(pid):
        errs.append("id 要用小写字母开头，只含小写字母、数字、下划线，2–32 个字符")
        pid = ""
    elif pid != dirname:
        errs.append("id（%s）要和文件夹名（%s）一致" % (pid, dirname))
    elif pid in RESERVED_IDS:
        errs.append("id「%s」是内核 / 内置插件用的领域名，用户插件不能用（能力名以 id 开头，会和内核能力混淆），请换一个" % pid)
    elif _taken_prefix(pid):
        errs.append("id「%s」开头的能力或事件已被「%s」登记，请换一个 id" % (pid, _taken_prefix(pid)))
    for k in ("name", "desc", "version"):
        v = m.get(k)
        if not isinstance(v, str) or not v.strip() or len(v) > (200 if k == "desc" else 40):
            errs.append("缺少 %s，或太长" % k)
    if "actions" in m:
        errs.append(LEGACY_ACTIONS_HINT)
    if m.get("api_version") != PLUGIN_API_VERSION:
        errs.append("api_version 要写 %d（插件 API v%d：能力写在 provides、事件写在 emits、日程写在 calendar）"
                    % (PLUGIN_API_VERSION, PLUGIN_API_VERSION))
    sch = m.get("schedule")
    if sch is not None:
        if not isinstance(sch, str) or _parse_cron(sch) is None:
            errs.append("schedule 要是 5 段 cron，例如 \"0 * * * *\"")
    has_source = isinstance(m.get("source"), dict)
    perrs, pnames = _validate_provides(pid or "?", m.get("provides", []), has_source)
    errs += perrs
    errs += _validate_emits(pid or "?", m.get("emits", []))
    errs += _validate_calendar(m.get("calendar"))
    sets = m.get("settings", [])
    if not isinstance(sets, list) or len(sets) > 20:
        errs.append("settings 要是列表（最多 20 项）")
        sets = []
    snames = set()
    for i, st in enumerate(sets):
        if not isinstance(st, dict) or not isinstance(st.get("name"), str) or not ACTION_RE.fullmatch(st.get("name", "")):
            errs.append("settings[%d] 要有 name（小写字母、数字、下划线）" % i); continue
        if st["name"] in snames:
            errs.append("设置项 %s 重复了" % st["name"])
        snames.add(st["name"])
        if st.get("type", "text") not in SETTING_TYPES:
            errs.append("设置项 %s 的 type 只能是 %s" % (st["name"], "/".join(SETTING_TYPES)))
    to = m.get("timeout")
    if to is not None:
        if not isinstance(to, dict) or any(k not in ("run",) for k in to) or any(
                isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= TIMEOUT_MAX for v in to.values()):
            errs.append("timeout 要写成 {\"run\": 秒}（定时任务时限，1–%d 的整数）；能力的时限写在 provides[].timeout" % TIMEOUT_MAX)
    errs += _pluginsrc().validate(m.get("source"))
    readable = set(p.get("name") for p in (m.get("provides") or []) if isinstance(p, dict) and p.get("mode") == "read") \
        if isinstance(m.get("provides"), list) else set()
    if has_source and pid:
        readable.add(pid + ".source")
    errs += validate_cards(m.get("cards", []), readable)
    mu = m.get("menu")
    if mu is not None and mu is not False:
        if not isinstance(mu, dict):
            errs.append("menu 要是对象（如 {\"title\": \"待办\", \"order\": 10}），不想上侧栏就写 false")
        else:
            t = mu.get("title")
            if t is not None and (not isinstance(t, str) or not t.strip() or len(t) > 12):
                errs.append("menu.title 要是 1–12 个字的文字")
            o = mu.get("order")
            if o is not None and (isinstance(o, bool) or not isinstance(o, (int, float))):
                errs.append("menu.order 要是数字")
    return errs


def needs_code(m):
    """manifest 声明了要执行 plugin.py 的东西（能力、日程来源、定时）吗。"""
    return bool(isinstance(m, dict) and (m.get("provides") or m.get("calendar") is not None or m.get("schedule")))


def _secret_files():
    return SECRET_FILES + tuple(it["id"] for it in ext.items("api_key", all_packs=True))


def check_code(src):
    """返回可读的 AST 诊断；不构成沙箱，也不授权执行代码。"""
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return ["plugin.py 第 %s 行语法错误：%s" % (e.lineno, e.msg)]
    probs = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] in BANNED_MODULES:
                    probs.append("第 %d 行：不能 import %s" % (node.lineno, a.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                probs.append("第 %d 行：不能相对导入" % node.lineno)
            elif (node.module or "").split(".")[0] in BANNED_MODULES:
                probs.append("第 %d 行：不能 import %s" % (node.lineno, node.module))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in BANNED_CALLS:
            probs.append("第 %d 行：不能调用 %s()（存数据用 ctx.store）" % (node.lineno, node.func.id))
        elif isinstance(node, ast.Attribute) and node.attr in BANNED_ATTRS and isinstance(node.value, ast.Name) and node.value.id in ("os", "posix", "nt"):
            probs.append("第 %d 行：不能用 os.%s" % (node.lineno, node.attr))
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__") and node.attr not in ("__name__", "__doc__"):
            probs.append("第 %d 行：不能访问 %s" % (node.lineno, node.attr))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and any(s in node.value for s in _secret_files()):
            probs.append("第 %d 行：不能碰工作台的密钥文件" % node.lineno)
    for n in tree.body:   # 顶层只允许定义，不许跑代码（联网、读文件、死循环都在这里出事）
        ok = isinstance(n, (ast.FunctionDef, ast.Import, ast.ImportFrom, ast.ClassDef)) or (
            isinstance(n, ast.Expr) and isinstance(getattr(n, "value", None), ast.Constant)) or (
            isinstance(n, (ast.Assign, ast.AnnAssign)) and _const_expr(n.value))
        if not ok:
            probs.append("第 %d 行：模块顶层只能写函数定义、import 和常量" % n.lineno)
    return probs[:20]


def _const_expr(v):
    if v is None:
        return True
    try:
        ast.literal_eval(v)
        return True
    except Exception:
        return False


def _scan_one(dirname, root=None):
    path = os.path.join(root or _plugins_dir(), dirname)
    e = {"id": dirname, "path": path, "manifest": {}, "errors": [], "code_errors": [], "warnings": [], "entries": [], "has_code": False}
    mf = os.path.join(path, "manifest.json")
    try:
        if os.path.getsize(mf) > MANIFEST_MAX:
            e["errors"] = ["manifest.json 太大（超过 64KB）"]
            return e
        with open(mf, encoding="utf-8") as f:
            m = json.load(f)
    except FileNotFoundError:
        e["errors"] = ["缺少 manifest.json"]
        return e
    except Exception as ex:
        e["errors"] = ["manifest.json 读不了：%s" % str(ex)[:120]]
        return e
    e["manifest"] = m if isinstance(m, dict) else {}
    e["errors"] = validate_manifest(m, dirname)
    code = os.path.join(path, "plugin.py")
    if os.path.isfile(code):
        e["has_code"] = True
        try:
            if os.path.getsize(code) > CODE_MAX:
                raise ValueError("plugin.py 超过 512KB")
            with open(code, encoding="utf-8") as f:
                src = f.read()
            tree = ast.parse(src)
        except SyntaxError as ex:
            e["code_errors"] = ["plugin.py 第 %s 行语法错误：%s" % (ex.lineno, ex.msg)]
            return e
        except Exception as ex:
            e["code_errors"] = ["plugin.py 读不了：%s" % str(ex)[:120]]
            return e
        e["entries"] = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("handle", "run")]
        e["warnings"] = ["提示：" + x for x in check_code(src)][:10]
        m = e["manifest"]
        if (m.get("provides") or m.get("calendar") is not None) and "handle" not in e["entries"]:
            e["errors"].append("声明了 provides / calendar，但 plugin.py 里没有 def handle(ctx, name, args)")
        if m.get("schedule") and "run" not in e["entries"]:
            e["errors"].append("写了 schedule，但 plugin.py 里没有 def run(ctx)")
    elif needs_code(e["manifest"]):
        e["errors"].append("声明了 provides / calendar / schedule，但没有 plugin.py")
    return e


def scan():
    """重新扫描 plugins/ 目录。已加载的模块保留（文件变了要停用再启用才生效）。"""
    global _scanned
    found = {}
    try:
        names = sorted(os.listdir(_plugins_dir()))
    except FileNotFoundError:
        names = []
    for d in names:
        if d.startswith((".", "_")) or not os.path.isdir(os.path.join(_plugins_dir(), d)):
            continue
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", d):
            continue
        if d in ext.PACKS:   # 和内置插件包重名的不认，免得冒充
            continue
        found[d] = _scan_one(d)
    with _lock:
        for pid, e in found.items():
            old = _REG.get(pid) or {}
            for k in ("module", "status", "last_error", "fails", "running", "last_run", "loaded_version"):
                if k in old:
                    e[k] = old[k]
            e.setdefault("status", "off")
            e.setdefault("fails", 0)
            _REG[pid] = e
        gone = [p for p in _REG if p not in found and _REG[p].get("status") != "missing"]
        dropped = {}
        for pid in gone:
            _REG[pid].update({"status": "missing", "module": None})
            _REG[pid]["errors"] = ["插件文件夹不见了"]
            names = _unregister_interop(pid)
            if names[0] or names[1]:
                dropped[pid] = names
    for pid, names in dropped.items():
        _offline(pid, "插件「%s」的文件夹不见了" % pid, names=names)
    with _lock:
        _scanned = True
    return found


def _ensure():
    if not _scanned:
        scan()


# ---------------- 加载 / 启用 ----------------
class _ChildMod(object):
    """代替真模块：handle / run 被调用时起子进程去跑 plugin.py。只有 plugin.py 里真定义了才有对应属性。"""

    def __init__(self, pid, entries):
        self.pid = pid
        if "handle" in entries:
            self.handle = lambda ctx, action, params: _run_child(ctx, "handle", action, params)
        if "run" in entries:
            self.run = lambda ctx: _run_child(ctx, "run", None, None)


def _load_module(pid):
    """不导入代码，只登记入口；真正执行在子进程里（_run_child）。"""
    e = _REG[pid]
    if not e.get("has_code"):
        return None
    if not os.path.isfile(CHILD):
        raise RuntimeError("缺少 wbcore/plugins/child.py")
    return _ChildMod(pid, e.get("entries") or [])


def _activate(pid):
    """加载一个插件（调用方持锁）：登记能力 / 事件 / 日程来源，失败全部撤回、只记在它自己身上。"""
    e = _REG.get(pid)
    if not e:
        return False, "没有这个插件"
    if e["errors"] or e["code_errors"]:
        e["status"] = "error"
        e["last_error"] = (e["errors"] + e["code_errors"])[0]
        return False, e["last_error"]
    try:
        e["module"] = _load_module(pid)
        _register_interop(pid, e["manifest"])
    except Exception as ex:
        _unregister_interop(pid)
        e.update({"module": None, "status": "error", "last_error": "启用失败：%s" % str(ex)[:300]})
        _plog(pid, "启用失败：%s" % ex)
        return False, e["last_error"]
    e.update({"status": "on", "last_error": "", "fails": 0, "loaded_version": e["manifest"].get("version")})
    return True, ""


# ---------------- 互通：能力 / 事件 / 日程来源的登记与注销 ----------------
def _provider(pid):
    return "plugin:" + pid


def _register_interop(pid, m):
    """把 manifest 声明的东西登进注册表 / 事件总线。重名等错误 raise ValueError（调用方撤回）。"""
    prov = _provider(pid)
    _unregister_interop(pid)   # 同一插件上一次登记的残留（重新加载时）先撤掉，名字归属不变
    for p in m.get("provides") or []:
        _caps.register(p["name"], _cap_handler(pid, p["name"]), prov, mode=p["mode"], risk=p.get("risk", "normal"),
                       schema=p.get("schema"), desc=p.get("desc", ""), timeout=_reg_timeout(p.get("timeout") or ACTION_TIMEOUT),
                       label=p.get("label") or str(m.get("name") or pid), agent=p.get("agent", True) is not False,
                       meta={"rule_action": True} if p.get("rule_action") is True else {}, ask=p.get("ask"))
    if isinstance(m.get("source"), dict):
        _caps.register(pid + ".source", _source_handler(pid), prov, mode="read",
                       schema={"force": {"type": "boolean", "desc": "不用缓存，重新取"}},
                       desc="读取「%s」的数据源（%s）" % (m.get("name") or pid, m["source"].get("type") or ""),
                       timeout=30, label=str(m.get("name") or pid))
    cal = m.get("calendar")
    if cal is not None:
        _caps.register("calendar.source." + pid, _cap_handler(pid, "calendar.source." + pid), prov, mode="read",
                       schema={"from": {"type": "string", "required": True, "max": 10},
                               "to": {"type": "string", "required": True, "max": 10}},
                       desc="「%s」的日程" % (m.get("name") or pid), timeout=_reg_timeout(ACTION_TIMEOUT),
                       label=str(cal.get("label") or m.get("name") or pid)[:40], agent=False,
                       meta={"color": cal.get("color") or ""})
    for ev in m.get("emits") or []:
        _events.declare(ev["name"], schema=ev.get("schema"), desc=ev.get("desc", ""), provider=prov,
                        label=ev.get("label") or "", sample=ev.get("sample"))


def _reg_timeout(t):
    """注册表的时限比子进程多留 3 秒：到点由子进程这边整组 kill 并给出清楚的「已强制结束」，而不是注册表先回 504。"""
    return min(float(t) + 3, float(CAP_TIMEOUT_MAX))


def _unregister_interop(pid):
    """撤掉这个插件登记的全部能力和事件，返回 (能力名, 事件名)。"""
    prov = _provider(pid)
    try:
        caps = _caps.unregister_provider(prov) or []
    except Exception:
        caps = []
    try:
        evs = _events.unregister_provider(prov) or []
    except Exception:
        evs = []
    return caps, evs


def _offline(pid, reason, keep=None, names=None):
    """插件下线：注销能力 / 事件 / 日程来源；引用它们的联动规则标「失效」并暂停（keep 里的名字不算，升级时用）。
    names：调用方已在 _lock 里注销过、拿到的 (能力名, 事件名)（免得和并发的 enable 交错：先注销再标规则）。"""
    caps, evs = names if names is not None else _unregister_interop(pid)
    keep = set(keep or ())
    caps = [c for c in caps if c not in keep]
    evs = [x for x in evs if x not in keep]
    try:
        hit = _rules.invalidate(evs, caps, reason)
    except Exception as ex:
        print("[plugins] %s 下线时标记规则失效出错：%r" % (pid, ex), flush=True)
        hit = []
    if hit:
        _plog(pid, "%d 条联动规则因插件下线标为失效并暂停：%s" % (len(hit), ", ".join(hit)))
    return caps, evs, hit


def declared_names(pid):
    """manifest 现在声明的能力名和事件名（升级时比对哪些没了）。"""
    with _lock:
        m = ((_REG.get(pid) or {}).get("manifest")) or {}
    names = set(p.get("name") for p in (m.get("provides") or []) if isinstance(p, dict))
    names |= set(ev.get("name") for ev in (m.get("emits") or []) if isinstance(ev, dict))
    if isinstance(m.get("source"), dict):
        names.add(pid + ".source")
    if m.get("calendar") is not None:
        names.add("calendar.source." + pid)
    return names


def start():
    """进程启动时调用：加载已启用的插件，再起定时线程。任何插件出错都不影响工作台启动。"""
    global _started
    with _lock:
        if _started:
            return
        _started = True
        scan()
        st = _state()
        for pid in list(st["enabled"]):
            if pid in _REG:
                ok, msg = _activate(pid)
                if not ok:
                    print("[plugins] %s 没加载：%s" % (pid, msg), flush=True)
    threading.Thread(target=_cron_loop, daemon=True, name="plugin-cron").start()


def _lazy_start():
    if not _started:
        start()


def enable(pid):
    if pid in ext.PACKS:   # 内置插件包：只改启用状态，立即生效
        return ext.set_enabled(pid, True)
    _lazy_start()
    with _lock:
        scan()
        e = _REG.get(pid)
        if not e or e.get("status") == "missing":
            return False, "没有这个插件"
        if e.get("status") == "on":
            return True, ""
        ok, msg = _activate(pid)
        if not ok:
            return False, msg
        st = _state()
        st["enabled"][pid] = {"at": int(time.time()), "version": e["manifest"].get("version")}
        _save_state(st)
    _plog(pid, "已启用（版本 %s）" % e["manifest"].get("version"))
    return True, ""


def disable(pid, why="", invalidate=True):
    """停用：注销能力 / 事件 / 日程来源；invalidate=True 时引用它们的联动规则标「失效」并暂停（授权保留）。
    升级（drafts._install）传 invalidate=False，装好新版后只把新版不再提供的名字对应的规则标失效。"""
    if pid in ext.PACKS:
        return ext.set_enabled(pid, False)
    _lazy_start()
    with _lock:
        e = _REG.get(pid)
        st = _state()
        st["enabled"].pop(pid, None)
        _save_state(st)
        if e:
            e.update({"module": None, "status": "auto_off" if why else "off", "last_error": why or ""})
        names = _unregister_interop(pid)   # 锁里注销：并发的 enable 要么在这之前（随后被注销），要么在这之后（重新登记）
    if invalidate:
        _offline(pid, "插件「%s」已停用" % (plugin_name(pid) or pid) + ("（%s）" % why[:60] if why else ""), names=names)
    _plog(pid, "已停用" + ("：" + why if why else ""))
    return True, ""


# ---------------- ctx ----------------
class _Store(object):
    def __init__(self, pid, path=None):
        self._pid = pid
        self._path = path or _pdata(pid, "store.json")
        self._lk = threading.Lock()

    def _all(self):
        d = _read_json(self._path, {})
        return d if isinstance(d, dict) else {}

    def get(self, key, default=None):
        with self._lk:
            v = self._all().get(str(key), default)
        return copy.deepcopy(v)

    def set(self, key, value):
        with self._lk:
            d = self._all()
            d[str(key)] = value
            blob = json.dumps(d, ensure_ascii=False)   # 不能转 JSON 的值在这里就报错，不写坏文件
            if len(blob.encode("utf-8")) > STORE_MAX:
                raise ValueError("插件数据超过 1MB 上限")
            _write_json(self._path, d)

    def delete(self, key):
        with self._lk:
            d = self._all()
            if str(key) in d:
                d.pop(str(key))
                _write_json(self._path, d)

    def keys(self):
        with self._lk:
            return list(self._all().keys())


_REDACT = re.compile(r"(?i)(token|key|password|passwd|secret|authorization)([\"'=:\s]+)([^\s\"',;&]{4,})")


def _plog(pid, msg):
    try:
        path = _pdata(pid, "plugin.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > LOG_MAX:
            os.replace(path, path + ".1")
        line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), _REDACT.sub(r"\1\2***", str(msg))[:2000].replace("\n", " "))
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def log_tail(pid, n=30):
    try:
        with open(_pdata(pid, "plugin.log"), encoding="utf-8") as f:
            return f.read().splitlines()[-n:]
    except Exception:
        return []


def _blocked_host(host):
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return "域名解析失败"
    for inf in infos:
        ip = ipaddress.ip_address(inf[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return "不能访问本机或内网地址"
    return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):   # 跳转也要重新检查地址
        u = urllib.parse.urlparse(newurl)
        if u.scheme not in ("http", "https") or not u.hostname or _blocked_host(u.hostname):
            raise urllib.error.URLError("跳转到了不允许的地址")
        return urllib.request.HTTPRedirectHandler.redirect_request(self, req, fp, code, msg, headers, newurl)


class Ctx(object):
    """插件能用的全部东西。方法名是契约（docs/PLUGIN_DEV.md §4），只增不改。"""

    def __init__(self, pid, origin_caller=""):
        self.id = pid
        self.api_version = PLUGIN_API_VERSION
        self.origin_caller = origin_caller or ""
        self.store = _Store(pid)
        self._notes = []
        self._calls = 0
        self._deadline = None     # _run_child 设：子进程到点的 monotonic 时间，ctx.call 的时限不超过它

    def log(self, msg):
        _plog(self.id, msg)

    def _limit(self, kind):
        """频率限制：一次运行最多 CALLS_PER_RUN 次 call；同一插件每分钟 call / emit 各有上限。超了 raise。"""
        if kind == "call":
            self._calls += 1
            if self._calls > CALLS_PER_RUN:
                raise RuntimeError("一次运行里 ctx.call 超过 %d 次" % CALLS_PER_RUN)
        cap = CALL_PER_MIN if kind == "call" else EMIT_PER_MIN
        now = time.monotonic()
        with _lock:
            q = _RATES.setdefault((self.id, kind), collections.deque())
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= cap:
                raise RuntimeError("ctx.%s 太频繁（每分钟最多 %d 次），稍后再试" % (kind, cap))
            q.append(now)

    def call(self, name, args=None):
        """按能力名调用（以 plugin:<id> 身份，权限和第一方插件一致：read 直接调；write 只能调自己的，
        调别人的一律 403 cross_write（2026-12-02 二期：改发事件 ctx.emit，交给联动规则或 Agent）；high 不能由插件发起）。返回 dict：成功是能力的结果；失败 {"ok": False, "error", "msg"}；都带 "status"（HTTP 状态码）。"""
        try:
            self._limit("call")
        except RuntimeError as ex:
            return {"ok": False, "status": 429, "error": "rate_limited", "msg": str(ex)}
        timeout = None
        if self._deadline is not None:
            timeout = max(0.1, self._deadline - time.monotonic() - 0.5)
        code, out = _caps.call(_provider(self.id), str(name or ""), args if isinstance(args, dict) else {}, {},
                               timeout=timeout, _origin_caller=self.origin_caller or None)
        out = dict(out) if isinstance(out, dict) else {"ok": 200 <= code < 300, "result": out}
        out["status"] = code
        return out

    def emit(self, name, payload=None, dedupe_key=None):
        """发本插件在 manifest emits 里声明的事件；返回事件 id，被拒（没声明、payload 不合格、太频繁…）返回 None。"""
        try:
            self._limit("emit")
        except RuntimeError as ex:
            _plog(self.id, "emit 被拒：%s" % ex)
            return None
        eid = _events.emit(_provider(self.id), str(name or ""), payload if isinstance(payload, dict) else {},
                           dedupe_key=None if dedupe_key is None else str(dedupe_key)[:200])
        if eid is None:
            _plog(self.id, "emit %s 被拒（没声明、插件没启用或 payload 不合格，详见 data/events.log）" % str(name)[:64])
        return eid

    def setting(self, name):
        return _settings_load(self.id).get(str(name))

    def data(self, name):
        """只读数据。拿到的是副本，改了也不影响工作台。没有就返回 None。"""
        # 能力注册表里的 data.<name>（notes / work_records / 插件包登记的 …），提供方没启用就没有
        from wbcore.plugins.capabilities import read_data
        return read_data("plugin:" + self.id if not self.id.startswith("_") else "core", name)

    def notify(self, text, agent=None):
        text = str(text or "").strip()
        if not text:
            return False
        now = time.time()
        with _lock:
            e = _REG.get(self.id) or {}
            sent = [t for t in e.get("notify_at", []) if now - t < 3600]
            if len(sent) >= NOTIFY_PER_HOUR:
                _plog(self.id, "发消息太频繁，已丢弃一条")
                return False
            sent.append(now)
            e["notify_at"] = sent
        name = ((_REG.get(self.id) or {}).get("manifest") or {}).get("name") or self.id
        target = notify_agent()
        if agent and agent in [a[0] for a in CHAT_AGENTS]:
            target = agent
        try:
            chat_append(target, NOTIFY_SENDER, "【插件·%s】%s" % (name, text[:2000]))
            return True
        except Exception as ex:
            _plog(self.id, "发消息失败：%r" % ex)
            return False

    def http_get(self, url, timeout=10, headers=None):
        """访问外部网址。返回 {"ok", "status", "text", "json"}；不会抛异常。"""
        try:
            u = urllib.parse.urlparse(str(url))
            if u.scheme not in ("http", "https") or not u.hostname:
                return {"ok": False, "status": 0, "text": "", "json": None, "error": "只能访问 http/https 网址"}
            why = _blocked_host(u.hostname)
            if why:
                return {"ok": False, "status": 0, "text": "", "json": None, "error": why}
            h = {"User-Agent": "workbench-plugin/1"}
            for k, v in (headers or {}).items():
                if str(k).lower() not in ("host", "cookie"):
                    h[str(k)] = str(v)
            req = urllib.request.Request(str(url), headers=h)
            opener = urllib.request.build_opener(_NoRedirect)
            try:
                r = opener.open(req, timeout=max(1, min(20, float(timeout or 10))))
                status, raw = r.status, r.read(HTTP_MAX + 1)
                charset = r.headers.get_content_charset() or "utf-8"
            except urllib.error.HTTPError as he:
                status, raw, charset = he.code, he.read(HTTP_MAX + 1), "utf-8"
            if len(raw) > HTTP_MAX:
                return {"ok": False, "status": status, "text": "", "json": None, "error": "响应超过 2MB"}
            text = raw.decode(charset, "replace")
            try:
                js = json.loads(text)
            except Exception:
                js = None
            return {"ok": 200 <= status < 300, "status": status, "text": text, "json": js}
        except Exception as ex:
            return {"ok": False, "status": 0, "text": "", "json": None, "error": str(ex)[:200]}


# ---------------- 设置 ----------------
def _settings_load(pid):
    d = _read_json(_pdata(pid, "settings.json"), {})
    return d if isinstance(d, dict) else {}


def settings_info(pid):
    with _lock:
        e = _REG.get(pid) or {}
        decl = (e.get("manifest") or {}).get("settings") or []
    vals = _settings_load(pid)
    out = []
    for s in decl:
        if not isinstance(s, dict) or not s.get("name"):
            continue
        v = vals.get(s["name"])
        t = s.get("type", "text")
        out.append({"name": s["name"], "label": str(s.get("label") or s["name"])[:40], "type": t,
                    "has": v not in (None, ""), "value": "" if t == "secret" else ("" if v is None else v)})
    return out


def settings_save(pid, values):
    with _lock:
        e = _REG.get(pid)
        if not e:
            raise ValueError("没有这个插件")
        decl = {s["name"]: s.get("type", "text") for s in (e["manifest"].get("settings") or []) if isinstance(s, dict) and s.get("name")}
    if not isinstance(values, dict):
        raise ValueError("格式不对")
    cur = _settings_load(pid)
    for k, v in values.items():
        if k not in decl:
            continue
        if decl[k] == "secret" and (v is None or v == ""):
            continue                       # 密钥留空 = 不改
        if decl[k] == "number" and v not in (None, ""):
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise ValueError("%s 要填数字" % k)
        else:
            v = str(v if v is not None else "")[:2000]
        cur[k] = v
    _write_json(_pdata(pid, "settings.json"), cur)
    try:
        os.chmod(_pdata(pid, "settings.json"), 0o600)
    except Exception:
        pass
    try:   # 设置变了（比如换了令牌）：数据源缓存和失败退避作废，下次按新设置取
        os.remove(_pdata(pid, "source.json"))
    except OSError:
        pass


# ---------------- 调用 ----------------
def _call_limited(fn, args, timeout):
    """限时调用。超时只能先回话，线程本身停不下来（主进程内无法强杀，见文档）。"""
    box = {}

    def work():
        try:
            box["r"] = fn(*args)
        except BaseException as ex:   # noqa: B902  插件里的 SystemExit 等也不能带走工作台
            box["e"] = ex
    t = threading.Thread(target=work, daemon=True, name="plugin-call")
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError("超过 %d 秒没返回" % timeout)
    if "e" in box:
        ex = box["e"]
        if not isinstance(ex, Exception):   # SystemExit / KeyboardInterrupt 不能原样往上抛，否则会带走请求线程
            raise RuntimeError("插件试图退出进程（%s）" % type(ex).__name__)
        raise ex
    return box.get("r")


# ---------------- 子进程执行 ----------------
_RPC = {"log", "setting", "data", "notify", "http_get", "call", "emit", "store.get", "store.set", "store.delete", "store.keys"}
LINE_MAX = STORE_MAX * 2 + 64 * 1024


def _timeout(pid):
    """定时任务 run(ctx) 的时限：manifest timeout.run，默认 RUN_TIMEOUT。能力的时限写在 provides[].timeout。"""
    with _lock:
        to = ((_REG.get(pid) or {}).get("manifest") or {}).get("timeout") or {}
    v = to.get("run") if isinstance(to, dict) else None
    if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= TIMEOUT_MAX:
        return v
    return RUN_TIMEOUT


def _child_tz():
    """子进程时区（2026-12-06）：用户最近上报的设备时区；没上报时照旧（服务进程的 TZ，没有就 Asia/Shanghai）。"""
    try:
        from wbcore.util import user_tz_env
        tz = user_tz_env()
    except Exception:
        tz = None
    return tz or os.environ.get("TZ") or "Asia/Shanghai"


def _child_env(ddir):
    """子进程只拿最少的环境变量：工作台口令、令牌等环境变量一个都不给。"""
    env = {"PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "HOME": ddir, "TZ": _child_tz()}
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "no_proxy", "NO_PROXY"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def _dispatch(ctx, method, args):
    if method not in _RPC or not isinstance(args, list) or len(args) > 4:
        raise ValueError("不认识的 ctx 调用：%s" % str(method)[:40])
    if method.startswith("store."):
        return getattr(ctx.store, method[6:])(*args)
    return getattr(ctx, method)(*args)


def _kill(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except Exception:
        try:
            p.kill()
        except Exception:
            pass


def _run_child(ctx, entry, action, params, path=None, timeout=None, ddir=None, log=None):
    """在子进程里跑 plugin.py 的 handle/run。超时整组 kill；返回插件的返回值，出错抛异常（调用方记失败次数）。
    path/timeout/ddir/log 给草稿试跑用（drafts.py）：代码目录、时限、工作目录、输出收集函数。"""
    pid = ctx.id
    if not path:
        with _lock:
            path = (_REG.get(pid) or {}).get("path")
    if not path:
        raise RuntimeError("插件不见了")
    timeout = timeout or (ACTION_TIMEOUT if entry == "handle" else _timeout(pid))
    ddir = ddir or _pdata(pid)
    log = log or (lambda m: _plog(pid, m))
    os.makedirs(ddir, exist_ok=True)
    p = subprocess.Popen([sys.executable, "-I", CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         cwd=ddir, env=_child_env(ddir), start_new_session=True, encoding="utf-8", errors="replace", bufsize=1)
    timed_out = []
    timer = threading.Timer(timeout, lambda: (timed_out.append(1), _kill(p)))
    ctx._deadline = time.monotonic() + timeout
    timer.daemon = True
    timer.start()
    err = []

    def read_err():
        size = 0
        for line in p.stderr:
            if size < 8192:
                err.append(line.rstrip("\n"))
                size += len(line)
    te = threading.Thread(target=read_err, daemon=True, name="plugin-stderr")
    te.start()
    try:
        p.stdin.write(json.dumps({"pid": pid, "path": path, "data_dir": ddir, "entry": entry, "action": action,
                                  "params": params or {}}, ensure_ascii=False) + "\n")
        p.stdin.flush()
        while True:
            line = p.stdout.readline(LINE_MAX)
            if not line:
                break
            if not line.endswith("\n"):
                _kill(p)
                raise ValueError("插件一次传回的数据太大")
            msg = json.loads(line)
            if "rpc" in msg:
                try:
                    reply = {"result": _dispatch(ctx, msg.get("rpc"), msg.get("args") or [])}
                    blob = json.dumps(reply, ensure_ascii=False, default=str)
                except Exception as ex:
                    blob = json.dumps({"error": "%s：%s" % (type(ex).__name__, str(ex)[:300])}, ensure_ascii=False)
                p.stdin.write(blob + "\n")
                p.stdin.flush()
            elif "done" in msg:
                return msg["done"]
            elif "fail" in msg:
                if msg.get("tb"):
                    log("traceback: " + msg["tb"].replace("\n", " | "))
                raise RuntimeError(msg["fail"])
        if timed_out:
            raise TimeoutError("超过 %d 秒没返回，已强制结束" % timeout)
        raise RuntimeError("插件进程意外退出（退出码 %s）" % p.poll())
    except (BrokenPipeError, OSError, ValueError) as ex:
        if timed_out:
            raise TimeoutError("超过 %d 秒没返回，已强制结束" % timeout)
        raise ex
    finally:
        timer.cancel()
        _kill(p)
        try:
            p.wait(timeout=2)
        except Exception:
            pass
        te.join(timeout=1)
        for f in (p.stdin, p.stdout, p.stderr):
            try:
                f.close()
            except Exception:
                pass
        if err:
            log("输出: " + " | ".join(err)[-2000:])


def _record_fail(pid, msg):
    with _lock:
        e = _REG.get(pid)
        if not e:
            return
        e["fails"] = e.get("fails", 0) + 1
        e["last_error"] = msg
        n = e["fails"]
    _plog(pid, "出错（连续第 %d 次）：%s" % (n, msg))
    if n >= FAIL_LIMIT:
        disable(pid, "连续出错 %d 次，已自动停用：%s" % (n, msg[:120]))


def _sem(pid):
    with _lock:
        return _SEMS.setdefault(pid, threading.BoundedSemaphore(CAP_CONCURRENCY))


def _check_result(r):
    if not isinstance(r, dict):
        raise ValueError("handle 要返回 dict，实际返回了 %s" % type(r).__name__)
    blob = json.dumps(r, ensure_ascii=False, default=str)
    if len(blob.encode("utf-8")) > RESULT_MAX:
        raise ValueError("返回结果超过 256KB")
    return json.loads(blob)


def _cap_handler(pid, name):
    """注册表里这个插件能力的 handler：起子进程跑 handle(ctx, name, args)。
    能力：返回 dict（插件的结果，默认补 ok:true）；日程来源：返回日程项列表（或 {"events": [...]}）。
    同一插件同时最多 CAP_CONCURRENCY 个子进程，多了 429；出错计入连续失败（5 次自动停用）。"""
    is_cal = name.startswith("calendar.source.")

    def handler(args, cctx):
        with _lock:
            e = _REG.get(pid)
            ok = bool(e and e.get("status") == "on" and e.get("module") and callable(getattr(e["module"], "handle", None)))
            timeout = None
            for p in ((e or {}).get("manifest") or {}).get("provides") or []:
                if isinstance(p, dict) and p.get("name") == name:
                    timeout = p.get("timeout")
        if not ok:
            return 409, {"ok": False, "error": "provider_disabled", "msg": "插件「%s」没启用" % pid}
        sem = _sem(pid)
        if not sem.acquire(False):
            return 429, {"ok": False, "error": "busy", "msg": "插件「%s」同时在跑的调用太多（最多 %d 个），稍后再试" % (pid, CAP_CONCURRENCY)}
        try:
            r = _run_child(Ctx(pid, origin_caller=getattr(cctx, "origin_caller", "")), "handle", name, args or {},
                           timeout=timeout or ACTION_TIMEOUT)
            if is_cal:
                if isinstance(r, dict):
                    r = r.get("events")
                if not isinstance(r, list):
                    raise ValueError("日程来源要返回日程项列表（或 {\"events\": [...]}）")
                r = json.loads(json.dumps(r[:2000], ensure_ascii=False, default=str))
            else:
                r = _check_result(r)
                r.setdefault("ok", True)
        except Exception as ex:
            msg = "%s：%s" % (type(ex).__name__, str(ex)[:200])
            _record_fail(pid, msg)
            if isinstance(ex, TimeoutError):
                return 504, {"ok": False, "error": "timeout", "msg": "插件出错：" + msg}
            return 500, {"ok": False, "error": "provider_error", "msg": "插件出错：" + msg}
        finally:
            sem.release()
        with _lock:
            if pid in _REG:
                _REG[pid]["fails"] = 0
        return r
    return handler


def _source_handler(pid):
    def handler(args, cctx):
        with _lock:
            e = _REG.get(pid)
            src = (e or {}).get("manifest", {}).get("source") if e and e.get("status") == "on" else None
        if not isinstance(src, dict):
            return 409, {"ok": False, "error": "provider_disabled", "msg": "插件「%s」没启用" % pid}
        out = _pluginsrc().fetch(pid, src, force=bool((args or {}).get("force")))
        return (200 if out.get("ok") else 502), out
    return handler


def call_capability(pid, short, args, confirmed=False):
    """POST /api/plugins/<id>/<能力名去掉「<id>.」>：用户本人（插件页「试一下」、首页卡片）调这个插件自己的能力。
    caller = user：write 不用授权，high 要页面先确认（confirmed=True）。返回 (状态码, dict)。"""
    _lazy_start()
    name = "%s.%s" % (pid, short)
    cap = _caps.get(name)
    if not cap or cap["provider"] != _provider(pid):
        return 404, {"ok": False, "error": "no_provider", "msg": "插件「%s」没有能力「%s」" % (pid, name)}
    return _caps.call("user", name, args if isinstance(args, dict) else {}, {}, confirmed=bool(confirmed))


def run_now(pid):
    _lazy_start()
    with _lock:
        e = _REG.get(pid)
        if not e or e.get("status") != "on" or not callable(getattr(e.get("module"), "run", None)):
            return False, "插件没启用或没有定时任务"
        if e.get("running"):
            return False, "上一次还在跑"
        e["running"] = True
        mod = e["module"]
    try:
        _call_limited(mod.run, (Ctx(pid),), _timeout(pid) + 3)
        with _lock:
            if pid in _REG:
                _REG[pid].update({"fails": 0, "last_run": int(time.time())})
        _changes.bump("plugin:" + pid)   # 定时任务 / 立即运行可能改了插件数据：它的首页卡片、页面跟着变（2026-12-02）
        return True, ""
    except Exception as ex:
        msg = "%s：%s" % (type(ex).__name__, str(ex)[:200])
        _record_fail(pid, msg)
        return False, msg
    finally:
        with _lock:
            if pid in _REG:
                _REG[pid]["running"] = False


# ---------------- 定时 ----------------
def _cron_field(f, lo, hi):
    vals = set()
    for part in f.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            if not s.isdigit() or int(s) < 1:
                return None
            step = int(s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            if not (a.isdigit() and b.isdigit()):
                return None
            a, b = int(a), int(b)
        elif part.isdigit():
            a = b = int(part)
        else:
            return None
        if a < lo or b > hi or a > b:
            return None
        vals.update(range(a, b + 1, step))
    return vals


def _parse_cron(s):
    parts = str(s).split()
    if len(parts) != 5:
        return None
    spec = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]
    out = []
    for f, (lo, hi) in zip(parts, spec):
        v = _cron_field(f, lo, hi)
        if v is None:
            return None
        out.append(v)
    if 7 in out[4]:
        out[4].add(0)
    return out


def cron_due(s, t):
    """Cron 5 段；分/时/月必须匹配。日和星期遵循常见 Cron 规则：两者都受限时取 OR，否则由受限字段决定。
    t 是 time.struct_time（2026-12-06 起是用户设备时区的现在，见 _cron_loop；没上报 = 北京时间）。"""
    c = _parse_cron(s)
    if not c:
        return False
    wd = (t.tm_wday + 1) % 7   # cron：0=周日
    if not (t.tm_min in c[0] and t.tm_hour in c[1] and t.tm_mon in c[3]):
        return False
    dom_match = t.tm_mday in c[2]
    dow_match = wd in c[4]
    parts = str(s).split()
    if parts[2] == "*":
        day_match = dow_match
    elif parts[4] == "*":
        day_match = dom_match
    else:
        day_match = dom_match or dow_match
    return day_match


def _cron_loop():
    last = None
    while True:
        try:
            from wbcore.util import user_now
            now = user_now().timetuple()   # 2026-12-06：按用户设备时区（原服务进程本地时区）
            key = time.strftime("%Y%m%d%H%M", now)
            if key != last:
                last = key
                with _lock:
                    due = [pid for pid, e in _REG.items()
                           if e.get("status") == "on" and e["manifest"].get("schedule") and cron_due(e["manifest"]["schedule"], now)]
                for pid in due:
                    threading.Thread(target=run_now, args=(pid,), daemon=True, name="plugin-run-" + pid).start()
        except Exception as ex:
            print("[plugins] 定时线程出错：%r" % ex, flush=True)
        time.sleep(5)


# ---------------- 侧栏菜单（像 OpenWrt：装好启用就出菜单，点进去是自动生成的页面） ----------------
def menu_title(m):
    mu = m.get("menu") if isinstance(m, dict) else None
    t = mu.get("title") if isinstance(mu, dict) else None
    return (t.strip() if isinstance(t, str) and t.strip() else str(m.get("name") or "")).strip()[:12] if isinstance(m, dict) else ""


def nav_plugins():
    """已启用、没写 menu:false 的用户插件 -> [{"id", "title"}]，按 menu.order、再按名字排。出任何错都返回空表，不拖垮侧栏。"""
    try:
        _lazy_start()
        rows = []
        with _lock:
            _ensure()
            for pid, e in _REG.items():
                m = e.get("manifest") or {}
                if e.get("status") != "on" or m.get("menu") is False:
                    continue
                mu = m.get("menu") if isinstance(m.get("menu"), dict) else {}
                o = mu.get("order", 50)
                o = o if isinstance(o, (int, float)) and not isinstance(o, bool) else 50
                rows.append((float(o), menu_title(m) or pid, pid))
        return [{"id": r[2], "title": r[1]} for r in sorted(rows)]
    except Exception as ex:
        print("[plugins] 侧栏菜单出错：%r" % ex, flush=True)
        return []


def menu_plugins():
    """导航固定用：所有没写 menu:false 的用户插件（含停用的）-> [{"id", "title", "on"}]，排序同 nav_plugins。"""
    try:
        _lazy_start()
        rows = []
        with _lock:
            _ensure()
            for pid, e in _REG.items():
                m = e.get("manifest") or {}
                if not m or m.get("menu") is False:
                    continue
                mu = m.get("menu") if isinstance(m.get("menu"), dict) else {}
                o = mu.get("order", 50)
                o = o if isinstance(o, (int, float)) and not isinstance(o, bool) else 50
                rows.append((float(o), menu_title(m) or pid, pid, e.get("status") == "on"))
        return [{"id": r[2], "title": r[1], "on": r[3]} for r in sorted(rows)]
    except Exception as ex:
        print("[plugins] 导航固定读插件列表出错：%r" % ex, flush=True)
        return []


def plugin_name(pid):
    """插件页标题用：用户插件或内置包的名字；不认识返回空。"""
    with _lock:
        e = _REG.get(pid)
        if e and e.get("manifest"):
            return str(e["manifest"].get("name") or pid)[:40]
    p = ext.PACKS.get(pid)
    if p:
        return str((p.get("manifest") or {}).get("name") or pid)[:40]
    return ""


# ---------------- 管理页用 ----------------
STATUS_TEXT = {"on": "已启用", "off": "未启用", "error": "出错", "auto_off": "已自动停用", "missing": "文件不见了"}


def list_plugins():
    _lazy_start()
    with _lock:
        scan()
        rows = []
        for pid in sorted(_REG):
            e = _REG[pid]
            m = e.get("manifest") or {}
            st = e.get("status", "off")
            blocking = (e.get("errors") or []) + (e.get("code_errors") or [])
            problems = blocking + (e.get("warnings") or [])
            if st == "off" and blocking:
                st = "error"
            rows.append({
                "id": pid, "name": str(m.get("name") or pid)[:40], "desc": str(m.get("desc") or "")[:200],
                "version": str(m.get("version") or "")[:40], "kind": "代码" if e.get("has_code") else "配置",
                "status": st, "status_text": STATUS_TEXT.get(st, st), "problems": problems[:10],
                "last_error": e.get("last_error") or "", "schedule": m.get("schedule") or "",
                "last_run": e.get("last_run") or 0, "menu": m.get("menu") is not False,
                "stale": st == "on" and e.get("loaded_version") not in (None, m.get("version")),
                "capabilities": manifest_caps(pid, m), "events": manifest_events(m),
                "calendar": ({"name": "calendar.source." + pid,
                              "label": str((m.get("calendar") or {}).get("label") or m.get("name") or pid)[:40]}
                             if isinstance(m.get("calendar"), dict) else None),
                "settings": settings_info(pid), "log": log_tail(pid, 20),
                "versions": _versions(pid),
                "page": os.path.isfile(os.path.join(e.get("path") or "", "page", "index.html")),
            })
    return ext.list_packs() + rows


def manifest_caps(pid, m):
    """manifest 声明的能力（插件页 / 草稿卡片显示用；short = 去掉「<id>.」，给 /api/plugins/<id>/<short>）。"""
    rows = []
    for p in (m.get("provides") or []) if isinstance(m.get("provides"), list) else []:
        if not isinstance(p, dict) or not isinstance(p.get("name"), str):
            continue
        n = p["name"]
        rows.append({"name": n, "short": n[len(pid) + 1:] if n.startswith(pid + ".") else n,
                     "desc": str(p.get("desc") or "")[:300], "mode": p.get("mode"), "risk": p.get("risk") or "normal",
                     "schema": p.get("schema") if isinstance(p.get("schema"), dict) else {},
                     "agent": p.get("agent", True) is not False, "rule_action": p.get("rule_action") is True,
                     "ask": p.get("ask") or ""})
    if isinstance(m.get("source"), dict):
        rows.append({"name": pid + ".source", "short": "source", "desc": "读取数据源（%s）" % (m["source"].get("type") or ""),
                     "mode": "read", "risk": "normal", "schema": {"force": {"type": "boolean"}}, "agent": True,
                     "rule_action": False})
    return rows


def manifest_events(m):
    return [{"name": ev.get("name"), "desc": str(ev.get("desc") or "")[:300],
             "schema": ev.get("schema") if isinstance(ev.get("schema"), dict) else {}}
            for ev in ((m.get("emits") or []) if isinstance(m.get("emits"), list) else []) if isinstance(ev, dict)]


def _versions(pid):
    try:
        from wbcore.plugins import drafts as plugindraft
        return plugindraft.versions(pid)[:10]
    except Exception:
        return []


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.config import STATE_DIR as BASE  # noqa: E402
from wbcore.chat import CHAT_AGENTS, chat_append  # noqa: E402
from wbcore.config import NOTIFY_SENDER, notify_agent  # noqa: E402
from wbcore.plugins import packs as ext  # noqa: E402
from wbcore.plugins import capabilities as _caps  # noqa: E402
from wbcore.plugins import events as _events  # noqa: E402
from wbcore.plugins import rules as _rules  # noqa: E402
from wbcore import changes as _changes  # noqa: E402
