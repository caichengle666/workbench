"""内置插件包（packs/）的挂载点：内核只认这里登记的东西，不认识任何具体行业。

一个包 = packs/<id>/manifest.json + pack.py（里面一个 register(r) 函数）。包是随仓库发布、经过评审的
「可信代码」，可以直接 import wbcore 的模块；用户自己写的插件走 plugins/ + pluginhost（受限 ctx）。

包能往内核挂的东西（都带 order，数字小的在前；只有「已启用」的包才会被用到，切换立即生效，不用重启）：
  nav      侧栏 / 手机底栏入口            page     /?mode=<key> 页面（含标题、?refresh=1 时调的刷新函数）
  home     首页卡片（slot 见 views_home；2026-11-30 起推荐 slot "card" + 标准卡片数据，见 PLUGIN_DEV.md §18）
           topbar   顶栏左侧小标
  get/post 接口路由（只增：老地址照旧）    refresh  后台每分钟一轮的取数
  tick     提醒循环（每 2 分钟，带共享状态） brief    每早简报 / 派给 Agent 的数据摘要里的一段
  api_key  设置页里的密钥                 service  系统状态里探测的线上服务
  source   系统状态里的数据源             asset    启动时预登记的前端资源
  capability  能力（wbcore/plugins/capabilities.py）：插件之间、插件和 Agent 打通的唯一通道，按能力名调用，不写死提供方。
           只读数据（data.<name>）、日程来源（calendar.source.<id>）、Agent 工具都是能力。
  setting  包自己的参数（数据源地址、提醒阈值等），在插件页里改；值存 data/packs_settings.json，
           环境变量优先。包里用 ext.setting(name) 读，改了立即生效。密钥用 api_key，也在插件页里填。
  （2026-11-27 新增，只增不改）
  stream_post  大请求体的 POST（如分块上传）：在读请求体之前交给包，包自己从 rfile 流式读；内核先查登录、X-WB 和同源
               （/api/agent/ 开头的查 Agent 令牌）。
  public_get   不要登录 cookie 的 GET（如带签名、有时效的下载链接），包自己验签；prefix=True 时按路径前缀
               （如随手记公开分享页 /n/<token>），见 RESERVED_PREFIXES。
  agent_get    Agent 令牌（Bearer）认证的 GET，fn(handler, u, q, aid)。
  handoff      「交给 Agent」的对象校验/补充说明（wbcore/plugins/handoff.py 调用），每个包最多一个。

启用状态存在 data/plugins_state.json 的 "packs" 里；没有记录时看 workbench.json 的 "packs" 列表。
一个包导入或登记出错，只把这个包标成出错，内核和别的包照常。

扩展包（2026-12-04，docs/PLUGIN_DEV.md §21）：和内置包同一套 register(r)、同进程运行、功能完全一样，只是代码不随镜像，
由用户在插件页「安装扩展包」上传 zip 装到状态目录 <state>/packs_ext/（容器里 /data/packs_ext；环境变量 WB_PACKS_EXT 可改，
开发 / 测试用）。启动时 packs/ 和 packs_ext/ 一起扫描；packs_ext 目录追加在 `packs` 包的 __path__ 末尾，所以扩展包里
`from packs.common import …`、`packs.<包 id>.core` 这类 import 不用改。规矩：
  - 内置优先：packs/ 里先找到；扩展包 id 和内置包 id 一样时扩展包那份一律不加载（EXT_CONFLICTS 里记一笔），安装时也直接拒绝。
  - packs/ 里只剩 __pycache__ 的空目录（老部署 git pull 删掉某个包、改由扩展包提供之后）不当成包，免得把同名扩展包挡掉。
  - 安装 / 升级 / 卸载 / 回退在 wbcore/plugins/packs_ext.py；这里只管加载（load_packs、load_ext）和撤掉登记（unload_ext）。
"""
import hashlib
import importlib
import json
import os
import re
import sys
import threading
import time

from wbcore import util as _util

PACK_API_VERSION = 1
ID_RE = re.compile(r"[a-z][a-z0-9_]{1,31}")
KINDS = ("nav", "page", "home", "topbar", "get", "post", "refresh", "tick", "brief", "api_key", "service",
         "source", "asset", "setting",
         "stream_post", "public_get", "agent_get", "handoff")
SETTING_TYPES = ("text", "url", "number")

_lock = threading.RLock()
PACKS = {}      # id -> {"id", "manifest", "module", "error", "order"}
_REG = {k: [] for k in KINDS}   # kind -> [(order, seq, pack_id, item)]
_seq = [0]
_loaded = [False]
PACK_MODULES = []   # 给 app.py 兼容层导出名字用


def packs_dir():
    return os.path.join(BASE, "packs")


def ext_dir():
    """扩展包目录：WB_PACKS_EXT（开发 / 测试用）> <状态根>/packs_ext。不存在也照样返回（装第一个扩展包时才建）。"""
    d = os.environ.get("WB_PACKS_EXT", "").strip()
    return os.path.abspath(d) if d else os.path.join(STATE_DIR, "packs_ext")


EXT_CONFLICTS = {}   # 扩展包目录里和内置包重名、因此没加载的 id -> 说明
LOADED_SIG = {}      # 扩展包 id -> 加载那一刻它目录里代码的指纹（判断升级要不要重启）
LOADED_SHARED = {}   # 扩展包共享模块文件名（common.py）-> 加载那一刻的 sha256


def is_ext(pid):
    return bool((PACKS.get(pid) or {}).get("ext"))


def _ensure_ext_path():
    """把扩展包目录追加到 `packs` 包的 __path__ 末尾（内置 packs/ 在前，同名时内置优先）。
    装了新文件后也调一次：清掉导入系统对这个目录的缓存，新放进去的模块才找得到。"""
    try:
        import packs as _pkg
    except Exception:
        return
    d = ext_dir()
    path = getattr(_pkg, "__path__", None)
    if isinstance(path, list) and d not in path:
        path.append(d)
    sys.path_importer_cache.pop(d, None)
    importlib.invalidate_caches()


def tree_sig(root):
    """目录里代码文件（不含 __pycache__）的指纹：sha256(相对路径 + 内容) 逐个累加。"""
    h = hashlib.sha256()
    try:
        for dp, dns, fns in os.walk(root):
            dns[:] = sorted(x for x in dns if x != "__pycache__")
            for fn in sorted(fns):
                if fn.endswith((".pyc", ".pyo")):
                    continue
                fp = os.path.join(dp, fn)
                h.update(os.path.relpath(fp, root).replace(os.sep, "/").encode("utf-8") + b"\0")
                with open(fp, "rb") as f:
                    h.update(hashlib.sha256(f.read()).digest())
    except OSError:
        return ""
    return h.hexdigest()


def file_sha(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


def _state_file():
    return os.path.join(STATE_DIR, "data", "plugins_state.json")


def _read_state():
    try:
        with open(_state_file(), encoding="utf-8") as f:
            s = json.load(f)
        return s if isinstance(s, dict) else {}
    except Exception:
        return {}


def _packs_state():
    v = _read_state().get("packs")
    return v if isinstance(v, dict) else {}


def _packs_removed():
    """插件页里删掉的包：{id: 删除时间}。代码随仓库留在 packs/ 里，但不加载功能、不在列表里显示，回收站可恢复。"""
    v = _read_state().get("packs_removed")
    return {k: int(t) if isinstance(t, (int, float)) else 0 for k, t in v.items()} if isinstance(v, dict) else {}


def _has_legacy_data(pid):
    """只接受受信任 packs manifest 声明的仓库相对数据标记；绝不导入或执行用户代码。

    标记可以是一个路径或路径列表（任一存在即算有旧数据）：思维导图迁移成多张后，旧 data/mindmap.json 会改名，
    所以它同时声明 data/mindmaps（2026-11-30）。"""
    manifest = (PACKS.get(pid) or {}).get("manifest") or {}
    markers = manifest.get("legacy_data_marker")
    if isinstance(markers, str):
        markers = [markers]
    if not isinstance(markers, list):
        return False
    for marker in markers[:8]:
        if not isinstance(marker, str) or not marker or os.path.isabs(marker):
            continue
        parts = marker.replace("\\", "/").split("/")
        if any(part in ("", ".", "..") for part in parts):
            continue
        try:
            if os.path.exists(os.path.join(STATE_DIR, *parts)):
                return True
        except OSError:
            continue
    return False


_enabled_cache = {"at": 0.0, "map": None}


def enabled(pid):
    """这个包现在是否启用（出错的包一律当没启用）。结果缓存 2 秒，切换时立即清掉。"""
    p = PACKS.get(pid)
    if not p or p.get("error"):
        return False
    now = time.time()
    m = _enabled_cache["map"]
    if m is None or now - _enabled_cache["at"] > 2:
        st = _packs_state()
        defaults = set(INSTANCE.get("packs") or [])
        # 显式记录（包括 false）优先；旧实例仅在有受信任包声明的数据标记时兼容启用。
        gone = _packs_removed()
        m = {k: (False if k in gone else (bool(st[k]) if k in st else (k in defaults or _has_legacy_data(k)))) for k in PACKS}
        _enabled_cache.update(at=now, map=m)
    return bool(m.get(pid))


def set_enabled(pid, on):
    """用户在插件页点启用/停用。写进 data/plugins_state.json（和用户插件同一个文件，各管各的键）。"""
    if pid not in PACKS:
        return False, "没有这个插件"
    if on and PACKS[pid].get("error"):
        return False, PACKS[pid]["error"]
    if on and pid in _packs_removed():
        return False, "这个插件已删除，先在回收站里恢复"
    with _lock:
        s = _read_state()
        st = s.get("packs") if isinstance(s.get("packs"), dict) else {}
        st[pid] = bool(on)
        s["packs"] = st
        _write_state(s)
    return True, ""


def _write_state(s):
    _util.atomic_write_json(_state_file(), s, mode=None, indent=1, fsync=False, makedirs=True)
    _enabled_cache["map"] = None


def remove_pack(pid):
    """插件页「删除」随仓库发布的包（邮箱、文件、随手记、思维导图…）：要先停用；记进 packs_removed，
    之后不加载、不显示，仓库更新也不会让它回来；数据原地保留。返回 (ok, msg)。"""
    if pid not in PACKS:
        return False, "没有这个插件"
    if enabled(pid):
        return False, "先停用再删除"
    with _lock:
        s = _read_state()
        gone = s.get("packs_removed") if isinstance(s.get("packs_removed"), dict) else {}
        gone[pid] = int(time.time())
        st = s.get("packs") if isinstance(s.get("packs"), dict) else {}
        st[pid] = False   # 恢复后保持停用，不会因 workbench.json 的默认启用列表自己跑起来
        s["packs_removed"], s["packs"] = gone, st
        _write_state(s)
    return True, ""


def restore_pack(pid):
    """从回收站恢复包：恢复后是停用状态。"""
    with _lock:
        s = _read_state()
        gone = s.get("packs_removed") if isinstance(s.get("packs_removed"), dict) else {}
        pur = s.get("packs_purged") if isinstance(s.get("packs_purged"), dict) else {}
        if pid not in gone or pid in pur:
            return False, "回收站里没有这一项"
        gone.pop(pid, None)
        s["packs_removed"] = gone
        st = s.get("packs") if isinstance(s.get("packs"), dict) else {}
        st[pid] = False
        s["packs"] = st
        _write_state(s)
    if pid not in PACKS:
        return True, "已从回收站移除，但当前版本里没有这个插件的代码"
    return True, "已恢复，现在是停用状态"


def _packs_purged():
    s = _read_state()
    v = s.get("packs_purged")
    return v if isinstance(v, dict) else {}


def purge_pack(pid):
    """回收站里彻底删除包：不再出现在回收站，也不能恢复（代码随仓库，不动）。"""
    with _lock:
        s = _read_state()
        gone = s.get("packs_removed") if isinstance(s.get("packs_removed"), dict) else {}
        pur = s.get("packs_purged") if isinstance(s.get("packs_purged"), dict) else {}
        if pid not in gone or pid in pur:
            return False, "回收站里没有这一项"
        pur[pid] = int(time.time())
        s["packs_purged"] = pur
        _write_state(s)
    return True, ""


def removed_packs():
    """回收站用：删掉、还没彻底删除的包。"""
    out = []
    pur = _packs_purged()
    for pid, at in sorted(_packs_removed().items(), key=lambda kv: -kv[1]):
        if pid in pur:
            continue
        m = (PACKS.get(pid) or {}).get("manifest") or {}
        out.append({"name": "pack:" + pid, "id": pid, "label": str(m.get("name") or pid)[:40], "at": at,
                    "version": str(m.get("version") or "")[:40], "with_data": False, "pack": True})
    return out


class Registrar(object):
    """pack.py 的 register(r) 拿到的就是它。每个方法登记一项，order 小的在前。"""

    def __init__(self, pid):
        self.id = pid

    def _add(self, kind, order, item):
        _seq[0] += 1
        _REG[kind].append((float(order), _seq[0], self.id, item))

    def nav(self, key, url, title, short, order=50, sub=None, icon=None):
        """登记一个侧栏一级入口。

        sub 已停用（2026-11-25 导航规矩）：侧栏不再挂子菜单，参数只为老包兼容保留、不会渲染。
        子页请在自己页面顶部用 wbcore.util.seg_tabs，列表筛选用 chip。
        """
        if sub is not None and self.id not in _SUB_WARNED:
            _SUB_WARNED.add(self.id)
            print("[packs] %s：nav(sub=) 已不显示，子导航请放到页面顶部（wbcore.util.seg_tabs）" % self.id, flush=True)
        sub = None
        self._add("nav", order, {"key": key, "url": url, "title": title, "short": short, "sub": sub, "icon": icon or key})

    def page(self, mode, render, title, refresh=None, shortcut=False):
        """render(q) -> 页面 HTML，q 是 {"cat","level","nid","view"}；refresh(force=True) 给 ?refresh=1 用。"""
        self._add("page", 0, {"mode": mode, "render": render, "title": title, "refresh": refresh, "shortcut": shortcut})

    def home(self, slot, render=None, order=50, key=None, title=None, data=None, url=None, link="", icon=None,
             every=0, default_on=True, live=None):
        """登记一张首页卡片（docs/PLUGIN_DEV.md §18「首页卡片」）。每张都进首页「编辑首页」的开关 / 排序列表，
        id = "pack:<包 id>:<key>"（key 省略 = slot）。
        - slot "kpi" / "main1" / "main2"：老位置，render() 返回整块 HTML（老写法，仍兼容），懒加载。
        - slot "card"（2026-11-30 新增，推荐）：顶部可拖动卡片区里的一张小卡。不写 HTML：data() 返回标准卡片数据
          （{"type": "list"|"metric"|"text", …}，见 §18），内核统一转义、排版、懒加载，出错只影响这一张。
          title 1–12 字必填；url 是标题右边「更多 →」的同源地址；link 是它的文字（默认「打开」）；icon 是内核图标名；
          every 秒数（0 = 只在打开首页时取一次，否则 60–86400）；default_on=False 时默认隐藏。
          live（2026-12-02，可选）：这张卡显示哪些数据域，如 ("mindmap",)；别处改了这些数据（wbcore/changes.py）时首页马上重取这张卡，
          不给 = 任何数据变化都重取（有防抖）。见 docs/PLUGIN_DEV.md §20。"""
        key = key or slot
        if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9_]{1,24}", key):
            raise ValueError("home 的 key 要是 1–24 个小写字母 / 数字 / 下划线")
        cid = "pack:%s:%s" % (self.id, key)
        if any(r[3].get("cid") == cid for r in _REG["home"]):
            raise ValueError("首页卡片重名：%s（同一个包登记多张时给不同的 key）" % cid)
        item = {"slot": slot, "render": render, "cid": cid, "title": (str(title)[:12] if title else ""),
                "default_on": bool(default_on)}
        if slot == "card":
            if not callable(data):
                raise ValueError("home(\"card\") 要给 data=函数（返回标准卡片数据），不写 HTML")
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 12:
                raise ValueError("home(\"card\") 的 title 要是 1–12 个字")
            if url is not None and not same_origin_url(url):
                raise ValueError("home(\"card\") 的 url 只能是同源地址（以 / 开头，不能 //）")
            if isinstance(every, bool) or not isinstance(every, int) or not (every == 0 or 60 <= every <= 86400):
                raise ValueError("home(\"card\") 的 every 要是 0 或 60–86400 秒")
            if live is not None:
                if isinstance(live, str):
                    live = (live,)
                if (not isinstance(live, (list, tuple)) or len(live) > 8
                        or not all(isinstance(t, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,23}(?::[a-z0-9][a-z0-9_.-]{0,39})?", t) for t in live)):
                    raise ValueError("home(\"card\") 的 live 要是数据域名字的列表（如 (\"mindmap\",)），最多 8 个")
            item.update({"data": data, "url": url or "", "link": str(link or "打开")[:8], "icon": icon or "",
                         "every": every, "live": tuple(live or ())})
        elif not callable(render):
            raise ValueError("home(%r) 要给 render=函数" % slot)
        self._add("home", order, item)

    def topbar(self, render, order=50):
        self._add("topbar", order, {"render": render})

    def get(self, path, fn):
        """fn(handler, u, q)：自己 send_json / send_html。"""
        self._add("get", 0, {"path": path, "fn": fn})

    def post(self, path, fn):
        """fn(handler, payload)：已过登录和 X-WB 检查。"""
        self._add("post", 0, {"path": path, "fn": fn})

    def refresh(self, fn, order=50):
        self._add("refresh", order, {"fn": fn})

    def tick(self, fn, order=50):
        """fn(state)：state 是 notify.json 里的共享字典，改了内核负责保存。"""
        self._add("tick", order, {"fn": fn})

    def brief(self, fn, order=50, ready=None):
        """fn() -> 若干行文字（list）或空；ready() -> 今天的数据到了没（到了才发每早简报）。"""
        self._add("brief", order, {"fn": fn, "ready": ready})

    def api_key(self, kid, env, name, use, where, test_url=None, refresh=(), order=50):
        """设置页密钥（文件名 kid 存在仓库根目录、权限 600）；test_url() 返回测试地址；refresh 是改完后要强刷的函数。"""
        self._add("api_key", order, {"id": kid, "env": env, "name": name, "use": use, "where": where,
                                     "test_url": test_url, "refresh": tuple(refresh)})

    def setting(self, name, label, default="", type="text", env=None, help="", refresh=(), order=50):
        """包的参数：插件页里显示、可改。type 是 text/url/number；refresh 是改完后要强刷的函数（fn(force=True)）。
        同名参数可以被几个包共同登记（比如两个包共用一个数据源地址），存一份，改一次都生效。"""
        if type not in SETTING_TYPES:
            raise ValueError("setting 的 type 只能是 " + "/".join(SETTING_TYPES))
        self._add("setting", order, {"name": name, "label": label, "default": default, "type": type, "env": env,
                                     "help": help, "refresh": tuple(refresh)})

    def service(self, name, url, order=50):
        """url 可以是字符串，也可以是返回地址的函数（地址在插件页里改了也跟着变）。"""
        self._add("service", order, {"name": name, "url": url})

    def source(self, key, name, order=50):
        self._add("source", order, {"key": key, "name": name})

    def asset(self, name, html):
        self._add("asset", 0, {"name": name, "html": html})

    def capability(self, name, handler, mode="read", risk="normal", schema=None, desc="", timeout=None,
                   label="", meta=None, agent=True, undo=None, ask=None, ask_if=None):
        """登记一个能力（见 wbcore/plugins/capabilities.py 和 docs/PLUGIN_DEV.md §11）：handler(args, ctx) -> dict 或 (状态码, dict)。
        重名报错（整个包标成出错，不覆盖别人的）；manifest 写了 "read_only": true 的包只能登记 read。
        undo（2026-12-02，可选）：撤销钩子 fn(entry, ctx)，见 docs/PLUGIN_DEV.md §19；ask（可选）只给 write，send / delete / restore / spend 要求 Agent 每次确认；
        ask_if（2026-12-03，可选）只给 write：fn(args) -> None 或上面四种之一，按这一次的参数决定要不要每次问（§11.5）。"""
        m = (PACKS.get(self.id) or {}).get("manifest") or {}
        _caps.register(name, handler, self.id, mode=mode, risk=risk, schema=schema, desc=desc, timeout=timeout,
                       label=label, meta=meta, agent=agent, read_only=bool(m.get("read_only")), undo=undo, ask=ask,
                       ask_if=ask_if)

    def event(self, name, schema=None, desc="", label="", sample=None):
        """声明本包会发的事件（见 wbcore/plugins/events.py 和 docs/PLUGIN_DEV.md §14）：发的时候 events.emit("pack:<包 id>", name, payload)。
        重名报错（整个包标成出错）。"""
        from wbcore.plugins import events as _events
        _events.declare(name, schema=schema, desc=desc, provider=self.id, label=label, sample=sample)

    # ---- 2026-11-27 新增挂载点（只增不改）----
    def stream_post(self, path, fn):
        """fn(handler, u, length, aid)：请求体还没读，包自己从 handler.rfile 最多读 length 字节。
        浏览器路径：内核已查登录、X-WB: 1 和同源，aid=None；/api/agent/ 开头：内核已查 Bearer 令牌，aid=Agent 编号。
        没读完请求体就回复时要设 handler.close_connection = True。"""
        self._add("stream_post", 0, {"path": path, "fn": fn})

    def public_get(self, path, fn, prefix=False):
        """fn(handler, u, q)：不经登录检查（比如带签名的下载链接），包必须自己验签。
        prefix=True（2026-11-27 随手记新增，只增）：path 以 / 开头和结尾（如 "/n/"），所有以它开头的地址都交给 fn
        （公开分享页 /n/<token>、/n/<token>/img/<id> 这种路径里带参数的）；不能占用 /api/、/static/ 等内核前缀。"""
        if prefix:
            if (not isinstance(path, str) or len(path) < 3 or not path.startswith("/") or not path.endswith("/")
                    or any(path.startswith(x) or x.startswith(path) for x in RESERVED_PREFIXES)):
                raise ValueError("public_get 前缀不合法或占用了内核地址：%r" % path)
        self._add("public_get", 0, {"path": path, "fn": fn, "prefix": bool(prefix)})

    def agent_get(self, path, fn):
        """fn(handler, u, q, aid)：路径须以 /api/agent/ 开头，内核已查 Bearer 令牌。"""
        if not path.startswith("/api/agent/"):
            raise ValueError("agent_get 的路径要以 /api/agent/ 开头")
        self._add("agent_get", 0, {"path": path, "fn": fn})

    def handoff(self, fn):
        """fn(conv, objects) -> {"objects": [...], "extra": "附加说明", "after": fn(msg_id) 或 None}；
        objects 不合法时 raise ValueError（人话）。由 wbcore.plugins.handoff.handoff 调用。"""
        self._add("handoff", 0, {"fn": fn, "pack": self.id})


_SUB_WARNED = set()


def items(kind, all_packs=False):
    """某类已登记的项，按 order 排好，只含已启用的包。"""
    rows = sorted(_REG.get(kind, ()), key=lambda r: (r[0], r[1]))
    return [r[3] for r in rows if all_packs or enabled(r[2])]


def items_ordered(kind):
    rows = sorted(_REG.get(kind, ()), key=lambda r: (r[0], r[1]))
    return [(r[0], r[3]) for r in rows if enabled(r[2])]


def nav_catalog():
    """导航固定用（wbcore/navpins.py）：所有已加载包登记的 nav，含已停用的 -> [(order, pid, item, enabled)]。
    出错的包、已删除（回收站里）的包不列。"""
    gone = _packs_removed()
    rows = sorted(_REG.get("nav", ()), key=lambda r: (r[0], r[1]))
    return [(r[0], r[2], r[3], enabled(r[2])) for r in rows
            if r[2] in PACKS and not PACKS[r[2]].get("error") and r[2] not in gone]


def pack_descs():
    """包 id -> manifest 里的名字/说明（插件页「导航显示」列表的副标题用）。"""
    out = {}
    for pid, p in PACKS.items():
        m = p.get("manifest") or {}
        out[pid] = str(m.get("desc") or m.get("name") or "")[:120]
    return out


def items_with_pack(kind):
    rows = sorted(_REG.get(kind, ()), key=lambda r: (r[0], r[1]))
    return [(r[2], r[3]) for r in rows if enabled(r[2])]


def items_of(kind, pid):
    """某个包（已启用）登记的某类项。"""
    if not enabled(pid):
        return []
    rows = sorted(_REG.get(kind, ()), key=lambda r: (r[0], r[1]))
    return [r[3] for r in rows if r[2] == pid]


def find(kind, field, value):
    for it in items(kind):
        if it.get(field) == value:
            return it
    return None


def same_origin_url(u):
    """首页卡片等处的链接只认同源相对地址：以单个 / 开头，不含反斜杠、空白和控制字符，≤500 字。"""
    return (isinstance(u, str) and 0 < len(u) <= 500 and u.startswith("/") and not u.startswith("//")
            and not re.search(r"[\\\s\x00-\x1f\x7f]", u))


# public_get(prefix=True) 不能占用的内核地址前缀
RESERVED_PREFIXES = ("/api/", "/static/", "/assets/", "/plugin-ui/", "/plugin-draft-ui/", "/plugin-sdk", "/bgimg/",
                     "/avatar", "/chat", "/command-center", "/login", "/logout", "/change-password", "/healthz",
                     "/manifest", "/sw.js", "/principle")


def find_prefix(kind, path):
    """前缀登记的项（目前只有 public_get(prefix=True)）：path 以它开头就算命中，只含已启用的包。"""
    for it in items(kind):
        if it.get("prefix") and isinstance(path, str) and path.startswith(it.get("path") or "\0"):
            return it
    return None


def safe_render(fn, *args):
    """包的页面片段出错时不拖垮整页。"""
    try:
        return fn(*args) or ""
    except Exception as e:
        print("[packs] 渲染出错：%r" % e, flush=True)
        return ""


def _read_manifest(d, base=None):
    with open(os.path.join(base or packs_dir(), d, "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    if not isinstance(m, dict):
        raise ValueError("manifest.json 不是对象")
    if m.get("id") != d:
        raise ValueError("manifest 里的 id 和文件夹名不一致")
    if m.get("api_version") != PACK_API_VERSION:
        raise ValueError("api_version 应为 %d" % PACK_API_VERSION)
    return m


def _is_pack_dir(base, d):
    """packs/<d> 或 packs_ext/<d> 算不算一个包：名字合规、是目录（不是符号链接）、有 manifest.json 或 pack.py。
    只剩 __pycache__ 的空目录不算（老部署 git pull 删掉包之后会留下）。"""
    p = os.path.join(base, d)
    return (bool(ID_RE.fullmatch(d)) and os.path.isdir(p) and not os.path.islink(p)
            and (os.path.isfile(os.path.join(p, "manifest.json")) or os.path.isfile(os.path.join(p, "pack.py"))))


def _scan_dir(base, ext=False):
    try:
        names = sorted(os.listdir(base))
    except OSError:
        names = []
    out = []
    for d in names:
        if not _is_pack_dir(base, d):
            continue
        e = {"id": d, "manifest": {}, "module": None, "error": "", "order": 50, "ext": ext,
             "path": os.path.join(base, d)}
        try:
            e["manifest"] = _read_manifest(d, base)
            e["order"] = float(e["manifest"].get("order", 50))
        except Exception as ex:
            e["error"] = "manifest.json 有问题：%s" % str(ex)[:160]
        out.append(e)
    return out


def _register_entry(e, module=None):
    """导入一个包并让它登记（module 给了 = 用已经导入过的模块重新登记，扩展包卸载后同版本再装时用）。出错只标这个包。"""
    before = {k: len(v) for k, v in _REG.items()}
    try:
        mod = module or importlib.import_module("packs.%s.pack" % e["id"])
        if not callable(getattr(mod, "register", None)):
            raise ValueError("pack.py 里没有 register(r)")
        mod.register(Registrar(e["id"]))
        e["module"] = mod
        for sub in getattr(mod, "MODULES", ()):
            if sub not in PACK_MODULES:
                PACK_MODULES.append(sub)
    except Exception as ex:
        for k, n in before.items():   # 登记到一半出错：撤掉它已登记的
            del _REG[k][n:]
        _caps.unregister_provider(e["id"])
        try:
            from wbcore.plugins import events as _events
            _events.unregister_provider(e["id"])
        except Exception:
            pass
        e["error"] = "加载失败：%s" % str(ex)[:200]
        print("[packs] %s 没加载：%r" % (e["id"], ex), flush=True)
    if e.get("ext"):
        LOADED_SIG[e["id"]] = tree_sig(e["path"])
        _note_shared()


def _note_shared():
    """记下已经导入的扩展包共享模块（packs_ext/<名>.py）的指纹：升级时内容变了就要重启。"""
    base = ext_dir()
    try:
        names = os.listdir(base)
    except OSError:
        return
    for n in names:
        if n.endswith(".py") and ("packs." + n[:-3]) in sys.modules and n not in LOADED_SHARED:
            mod = sys.modules.get("packs." + n[:-3])
            if os.path.dirname(os.path.abspath(getattr(mod, "__file__", "") or "")) == os.path.abspath(base):
                LOADED_SHARED[n] = file_sha(os.path.join(base, n))


def load_packs():
    """进程启动时（wbcore 导入完）调一次：导入每个包（packs/ 和扩展包 packs_ext/）并让它登记。出错只标这个包。"""
    with _lock:
        if _loaded[0]:
            return
        _loaded[0] = True
        found = _scan_dir(packs_dir())
        for e in found:
            PACKS[e["id"]] = e
        _ensure_ext_path()
        for e in _scan_dir(ext_dir(), ext=True):
            if e["id"] in PACKS:   # 内置优先：同名的扩展包不加载
                EXT_CONFLICTS[e["id"]] = "和内置包「%s」重名，扩展包里的这份没有加载（内置优先）" % e["id"]
                print("[packs] 扩展包 %s 和内置包重名，没加载" % e["id"], flush=True)
                continue
            PACKS[e["id"]] = e
            found.append(e)
        for e in sorted(found, key=lambda x: (x["order"], x["id"])):
            if not e["error"]:
                _register_entry(e)


def load_ext(pids):
    """热加载扩展包（安装后不用重启的情况，判断在 packs_ext.py）：按 order 导入并登记。返回 {id: 出错说明或 ""}。
    已经导入过、代码没变的（卸载后同版本再装）直接用内存里的模块重新登记。"""
    out = {}
    with _lock:
        _ensure_ext_path()
        base = ext_dir()
        ents = []
        for pid in pids:
            if pid in PACKS:
                out[pid] = "" if is_ext(pid) and not PACKS[pid].get("error") else "已经在了"
                continue
            if not _is_pack_dir(base, pid):
                out[pid] = "扩展包目录里没有它"
                continue
            e = {"id": pid, "manifest": {}, "module": None, "error": "", "order": 50, "ext": True,
                 "path": os.path.join(base, pid)}
            try:
                e["manifest"] = _read_manifest(pid, base)
                e["order"] = float(e["manifest"].get("order", 50))
            except Exception as ex:
                e["error"] = "manifest.json 有问题：%s" % str(ex)[:160]
            PACKS[pid] = e
            EXT_CONFLICTS.pop(pid, None)
            ents.append(e)
        for e in sorted(ents, key=lambda x: (x["order"], x["id"])):
            if e["error"]:
                out[e["id"]] = e["error"]
                continue
            cached = sys.modules.get("packs.%s.pack" % e["id"])
            _register_entry(e, module=cached)
            out[e["id"]] = e["error"]
        _enabled_cache["map"] = None
    _after_change()
    return out


def unload_ext(pid):
    """撤掉一个扩展包在内存里的全部登记（卸载时；它已经停用）。模块留在 sys.modules 里，重启后才真正没了。"""
    with _lock:
        e = PACKS.get(pid)
        if not e or not e.get("ext"):
            return False
        for k in _REG:
            _REG[k][:] = [r for r in _REG[k] if r[2] != pid]
        _caps.unregister_provider(pid)
        try:
            from wbcore.plugins import events as _events
            _events.unregister_provider(pid)
        except Exception:
            pass
        PACKS.pop(pid, None)
        _enabled_cache["map"] = None
    _after_change()
    return True


def _after_change():
    """包登记变了（热加载 / 卸载）：前端资源预登记、旧 app.API_KEYS 快照跟着更新。"""
    try:
        from wbcore import views_assets as _va
        for it in items("asset", all_packs=True):
            _va.ext_assets(it["name"], it["html"])
    except Exception as ex:
        print("[packs] 预登记前端资源出错：%r" % (ex,), flush=True)
    try:
        from wbcore import apikeys as _ak
        _ak.API_KEYS = [tuple(row[:5]) for row in _ak.api_keys(all_packs=True)]
    except Exception:
        pass


# ---- 包参数 ----
_set_lock = threading.RLock()


def _settings_file():
    return os.path.join(STATE_DIR, "data", "packs_settings.json")


def _settings_all():
    d = _util.read_json_cached(_settings_file(), {})   # 按 mtime 缓存：系统状态一次请求要读几十次
    return d if isinstance(d, dict) else {}


def _setting_decl(name):
    for r in _REG["setting"]:
        if r[3]["name"] == name:
            return r[3]
    return None


def setting(name, default=None):
    """包参数的当前值：环境变量 > 插件页里存的 > 登记时的默认值。number 型返回 float。"""
    d = _setting_decl(name) or {}
    env = d.get("env")
    v = os.environ.get(env, "").strip() if env else ""
    if not v:
        v = _settings_all().get(name)
    if v in (None, ""):
        v = d.get("default", default) if d else default
    if d.get("type") == "number":
        try:
            return float(v)
        except Exception:
            try:
                return float(d.get("default"))
            except Exception:
                return default
    if d.get("type") == "url" and isinstance(v, str):
        return v.strip().rstrip("/")
    return v


def url_of(u):
    try:
        return u() if callable(u) else u
    except Exception:
        return ""


def pack_settings(pid):
    """插件页用：这个包的参数和密钥（密钥只给打码后的样子）。"""
    rows = []
    store = _settings_all()
    for r in sorted(_REG["setting"], key=lambda r: (r[0], r[1])):
        if r[2] != pid:
            continue
        it = r[3]
        env = it.get("env")
        env_on = bool(env and os.environ.get(env, "").strip())
        rows.append({"name": it["name"], "label": it["label"], "type": it["type"], "help": it.get("help") or "",
                     "value": str(setting(it["name"]) if it["type"] != "number" else ("%g" % setting(it["name"]))),
                     "default": str(it.get("default") or ""), "custom": it["name"] in store, "env": env_on})
    try:
        from wbcore.apikeys import api_key_info
        keys = {k["id"]: k for k in api_key_info(all_packs=True)}
    except Exception:
        keys = {}
    seen = set()
    for r in sorted(_REG["api_key"], key=lambda r: (r[0], r[1])):
        if r[2] != pid or r[3]["id"] in seen:
            continue
        seen.add(r[3]["id"])
        k = keys.get(r[3]["id"]) or {}
        rows.append({"name": "key:" + r[3]["id"], "label": r[3]["name"], "type": "secret", "key_id": r[3]["id"],
                     "help": "用于：%s · 去哪拿：%s" % (r[3]["use"], r[3]["where"]), "has": bool(k.get("has")),
                     "masked": k.get("masked") or "", "env": bool(k.get("env")), "test": bool(r[3].get("test_url")),
                     "value": "", "updated": k.get("updated") or 0})
    return rows


def pack_settings_save(pid, values):
    """插件页「保存设置」：values = {name: 值}。密钥字段名是 key:<id>，留空 = 不改。返回 (ok, msg)。"""
    if pid not in PACKS:
        return False, "没有这个插件"
    if not isinstance(values, dict):
        return False, "格式不对"
    mine = {r[3]["name"]: r[3] for r in _REG["setting"] if r[2] == pid}
    my_keys = {r[3]["id"] for r in _REG["api_key"] if r[2] == pid}
    clean, keys, refresh = {}, {}, []
    for k, v in values.items():
        v = "" if v is None else str(v).strip()
        if k.startswith("key:"):
            kid = k[4:]
            if kid not in my_keys:
                return False, "不认识的密钥：%s" % kid
            if v:
                keys[kid] = v
            continue
        d = mine.get(k)
        if not d:
            return False, "不认识的设置：%s" % k
        if len(v) > 300:
            return False, "「%s」太长" % d["label"]
        if v and d["type"] == "url" and not re.fullmatch(r"https?://[^\s/$.?#][^\s]*", v):
            return False, "「%s」要是 http:// 或 https:// 开头的地址" % d["label"]
        if v and d["type"] == "number":
            try:
                float(v)
            except Exception:
                return False, "「%s」要填数字" % d["label"]
        clean[k] = v
    try:
        from wbcore.apikeys import api_key_save, api_key_refresh
        for kid, v in keys.items():
            api_key_save(kid, v)
    except ValueError as ex:
        return False, "密钥%s" % (str(ex) if str(ex) != "unknown key" else "不认识")
    with _set_lock:
        store = _settings_all()
        changed = False
        for k, v in clean.items():
            ch = False
            if v == "" or v == str(mine[k].get("default") or ""):
                if k in store:
                    store.pop(k)
                    ch = True
            elif store.get(k) != v:
                store[k] = v
                ch = True
            changed = changed or ch
            if ch and mine[k].get("refresh"):
                refresh += [f for f in mine[k]["refresh"] if f not in refresh]
        if changed:
            _util.atomic_write_json(_settings_file(), store, mode=None, indent=1, fsync=False, makedirs=True)
    for kid in keys:
        api_key_refresh(kid)
    if refresh and enabled(pid):
        def run():
            for fn in refresh:
                try:
                    fn(force=True)
                except Exception as ex:
                    print("[packs] 改设置后刷新出错：%r" % ex, flush=True)
        threading.Thread(target=run, daemon=True).start()
    return True, ""


def list_packs():
    """插件管理页用：内置插件包一行一个。"""
    rows = []
    gone = _packs_removed()
    for pid in sorted(PACKS, key=lambda k: (PACKS[k]["order"], k)):
        if pid in gone:
            continue
        e = PACKS[pid]
        m = e["manifest"] or {}
        on = enabled(pid)
        st = "error" if e["error"] else ("on" if on else "off")
        manager_group = "mine" if m.get("manager_group") == "mine" else "builtin"
        ext = bool(e.get("ext"))
        rows.append({
            "id": pid, "name": str(m.get("name") or pid)[:40], "desc": str(m.get("desc") or "")[:300],
            "version": str(m.get("version") or "")[:40], "kind": "扩展包" if ext else "第一方",
            "builtin": True, "removable": True, "manager_group": manager_group, "ext": ext,
            "status": st, "status_text": {"on": "已启用", "off": "未启用", "error": "出错"}[st],
            "problems": [e["error"]] if e["error"] else [], "last_error": e["error"], "schedule": "",
            "last_run": 0, "stale": False, "capabilities": [], "settings": pack_settings(pid), "log": [],
            "provides": [str(x)[:60] for x in (m.get("provides") or [])][:12],
        })
    try:   # 扩展包：来自哪个扩展包、要不要重启；装好了但要重启才加载的也列一行
        from wbcore.plugins import packs_ext as _pe
        rows = _pe.decorate_rows(rows)
    except Exception as ex:
        print("[packs] 扩展包信息出错：%r" % (ex,), flush=True)
    return rows


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.config import BASE, INSTANCE, STATE_DIR  # noqa: E402
from wbcore.plugins import capabilities as _caps  # noqa: E402
