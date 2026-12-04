"""Agent 写插件的草稿区（PLUGIN_AGENT_DEV.md 统一决议 ①：点「做」开工，做完点「启用」才上线）。

流程：
  Agent  POST /api/agent/plugin/propose  {plugin, title, desc, conv}  → 任务「待确认」，会话里出提示
  用户   插件页点「做」                                               → 任务「开发中」，会话里以用户身份发一句「开工」
  Agent  /api/agent/fs/list|read|write|delete                          → 只能写 plugins_draft/<plugin>/
  Agent  POST /api/agent/exec {plugin, capability, args} | {plugin, run}  → 子进程试跑草稿，数据在 data/plugins_draft/<plugin>/，
                                                                         消息不真发、事件不真发（收在结果里），ctx.call 只能调 read 能力
  Agent  POST /api/agent/plugin/ready {plugin, summary}                → 任务「待启用」（要求改完之后至少试跑成功过一次）
  用户   插件页点「启用」                                              → 校验 → 旧版备份到 data/plugin_versions/ → 复制到 plugins/ → 启用
Agent 不能写 plugins/、不能启用/重载；所有写入和试跑记在 data/plugin_drafts.log。
"""
import json
import os
import re
import shutil
import threading
import time
import uuid

from wbcore.plugins import host as _ph
from wbcore import util as _util

FILE_MAX = 256 * 1024
FILES_PER_DRAFT = 50
WRITE_BURST = (20, 10)          # 同一 Agent 10 秒内最多写 20 次
EXEC_TIMEOUT = 30
ALLOWED_EXT = (".py", ".json", ".md", ".txt", ".css", ".js", ".html", ".csv", ".svg")
NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,63}")
ACTIVE = ("approved", "ready")
STATUS_TEXT = {"proposed": "等你点「做」", "approved": "开发中", "ready": "等你点「启用」", "enabled": "已上线",
               "cancelled": "已取消"}

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # 文档随代码走，不跟数据目录
_lock = threading.RLock()
_writes = {}


# ---------------- 文件 ----------------
def _root():
    return os.path.join(_ph._state_root(), "plugins_draft")


def _tasks_file():
    return os.path.join(_ph._data_root(), "plugin_drafts.json")


def _ddir(pid):
    return os.path.join(_ph._data_root(), "plugins_draft", pid)


def _audit(aid, what):
    _util.append_log(os.path.join(_ph._data_root(), "plugin_drafts.log"),
                     "%s %s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), aid, str(what)[:500].replace("\n", " ")))


def _load():
    d = _ph._read_json(_tasks_file(), {})
    t = d.get("tasks") if isinstance(d, dict) else None
    return t if isinstance(t, dict) else {}


def _save(tasks):
    # 只留最近 200 个任务
    if len(tasks) > 200:
        for k in sorted(tasks, key=lambda k: tasks[k].get("created", 0))[:len(tasks) - 200]:
            tasks.pop(k, None)
    _ph._write_json(_tasks_file(), {"tasks": tasks})


def _active(tasks, pid):
    for t in tasks.values():
        if t.get("plugin") == pid and t.get("status") in ACTIVE:
            return t
    return None


def _by_plugin(tasks, pid, statuses):
    rows = [t for t in tasks.values() if t.get("plugin") == pid and t.get("status") in statuses]
    return max(rows, key=lambda t: t.get("created", 0)) if rows else None


ARCHIVE_KEEP = 20


def _archive_root():
    return os.path.join(_ph._data_root(), "plugin_draft_archive")


def _archive_draft(pid, tid=""):
    """把 plugins_draft/<pid> 整个移到 data/plugin_draft_archive/<时间>-<pid>-<任务号>/（只移不删，可人工找回）。

    任务启用成功或取消后调用，让同一 id 以后还能重新上传/提议。调用方持锁。返回备份路径；没有草稿目录返回 ""。
    """
    src = os.path.join(_root(), pid)
    if not os.path.lexists(src):
        return ""
    root = _archive_root()
    os.makedirs(root, exist_ok=True)
    name = "%s-%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), pid, re.sub(r"[^A-Za-z0-9_-]", "", str(tid or ""))[:16] or "none")
    dst = os.path.join(root, name)
    n = 1
    while os.path.lexists(dst):
        n += 1
        dst = os.path.join(root, "%s-%d" % (name, n))
    try:
        os.replace(src, dst)          # 同一文件系统：原子移动
    except OSError:
        shutil.move(src, dst)         # 状态目录和 data/ 不在同一文件系统时退回复制+删除
    old = sorted(x for x in os.listdir(root) if not x.startswith("."))
    for x in old[:max(0, len(old) - ARCHIVE_KEEP)]:
        shutil.rmtree(os.path.join(root, x), ignore_errors=True)
    return dst


def _tell(conv, text, as_user=False, agent="", card=None):
    """往会话里发一句。as_user=True 时以用户身份发（用户点了「做」= 用户同意，Agent 会被叫醒接着干）。"""
    try:
        if not chat_conv_ok(conv):
            return 0
        if as_user:
            if conv.startswith("g-") and agent:
                text = "@%s %s" % (agent, text)
            return chat_append(conv, "user", text, meta=group_route_user(conv, text) if conv.startswith("g-") else None)
        return chat_append(conv, NOTIFY_SENDER, text, meta={"card": card} if card else None)
    except Exception as ex:
        print("[plugin-draft] 发消息失败：%r" % ex, flush=True)
        return 0


def _remember_card(tid, conv, mid):
    """记下这个任务发过的卡片，用户在插件页处理后把聊天里的卡片也标成已处理（不留过期按钮）。"""
    if not mid:
        return
    with _lock:
        tasks = _load()
        t = tasks.get(tid)
        if t is not None:
            t.setdefault("cards", []).append([conv, int(mid)])
            t["cards"] = t["cards"][-5:]
            _save(tasks)


def _close_cards(t, done):
    for conv, mid in t.get("cards") or []:
        try:
            chat_card_done(conv, mid, done)
        except Exception as ex:
            print("[plugin-draft] 卡片状态没更新：%r" % ex, flush=True)


def _public(t):
    out = {k: t.get(k) for k in ("id", "plugin", "title", "desc", "agent", "conv", "status", "created", "approved_at",
                                  "ready_at", "enabled_at", "summary", "tested_ok", "dirty", "source", "upgrade", "version",
                                  "archive_files", "archive_bytes")}
    out["status_text"] = STATUS_TEXT.get(t.get("status"), t.get("status"))
    out["tests"] = (t.get("tests") or [])[-5:]
    out["files"] = _files(t.get("plugin")) if t.get("status") in ACTIVE else []
    entry = _ph._scan_one(t.get("plugin"), _root()) if t.get("status") in ACTIVE else {}
    manifest = entry.get("manifest") or {}
    out["capabilities"] = [c for c in _ph.manifest_caps(t.get("plugin") or "", manifest) if c["short"] != "source"]
    out["events"] = _ph.manifest_events(manifest)
    out["calendar"] = isinstance(manifest.get("calendar"), dict)
    out["schedule"] = manifest.get("schedule") or ""
    out["test_required"] = bool(entry.get("has_code") and _ph.needs_code(manifest))
    out["warnings"] = entry.get("warnings") or []
    out["problems"] = (entry.get("errors") or []) + (entry.get("code_errors") or [])
    out["page"] = bool(t.get("status") in ACTIVE and _pui().has_page(_root(), t.get("plugin")))
    out["preview"] = ("/plugin-draft-ui/%s/%s/index.html" % (_pui().draft_token(t["id"]), t["plugin"])) if out["page"] else ""
    return out


def _pui():
    from wbcore.plugins import page as pluginui
    return pluginui


def task_plugin(tid):
    """开发中 / 待启用的任务 → 插件 id；否则 None。"""
    with _lock:
        t = _load().get(str(tid or ""))
    return t["plugin"] if t and t.get("status") in ACTIVE else None


def user_exec(tid, body):
    """Run a draft action for an authenticated user preview, retaining task ownership checks."""
    with _lock:
        t = _load().get(str(tid or ""))
        if not t or t.get("status") not in ACTIVE:
            return 404, {"ok": False, "msg": "草稿任务不在开发中"}
        pid, aid = t["plugin"], t.get("agent") or "user"
    payload = dict(body or {})
    payload["plugin"] = pid
    return agent_exec(aid, payload)


def _files(pid):
    base = os.path.join(_root(), pid)
    rows = []
    for dp, dns, fns in os.walk(base):
        dns[:] = [d for d in dns if d != "__pycache__" and not d.startswith(".")]
        for fn in sorted(fns):
            fp = os.path.join(dp, fn)
            try:
                rows.append({"path": os.path.relpath(fp, base).replace(os.sep, "/"), "size": os.path.getsize(fp)})
            except OSError:
                pass
    return rows[:FILES_PER_DRAFT + 5]


def upload_archive(aid, raw, task_id=None):
    """Receive a bounded ZIP into a user-upload draft or an approved Agent task."""
    from wbcore.plugins import upload as _upload

    task_id = str(task_id or "").strip()
    if task_id:
        with _lock:
            existing = _load().get(task_id)
            if not existing or existing.get("status") not in ACTIVE:
                return 404, {"ok": False, "msg": "找不到可上传的草稿任务"}
            if existing.get("agent") != aid:
                return 403, {"ok": False, "msg": "只能向当前 Agent 获批的任务上传文件"}
            if existing.get("status") != "approved":
                return 409, {"ok": False, "msg": "任务已进入 ready/启用阶段，不能再替换文件"}

    if _upload.looks_like_bundle(raw):   # 扩展包（bundle.json）是完整权限的代码：只能用户在插件页「安装扩展包」装
        if aid == "user":
            return 400, {"ok": False, "code": "ext_bundle", "msg": "这是扩展包（根目录是 bundle.json），请用「安装扩展包」安装",
                         "problems": ["这是扩展包（根目录是 bundle.json），请用「安装扩展包」安装"]}
        return 403, {"ok": False, "code": "ext_user_only",
                     "msg": "扩展包是完整权限的代码，只能由用户在插件页「安装扩展包」安装；Agent 不能安装扩展包",
                     "problems": ["Agent 不能安装扩展包"]}
    try:
        package = _upload.stage_zip(raw, _root())
    except _upload.UploadError as exc:
        return exc.status, {"ok": False, "msg": str(exc), "problems": exc.problems}
    except Exception as exc:
        return 500, {"ok": False, "msg": "插件包校验失败：%s" % str(exc)[:200]}

    stage_root = package["stage_root"]
    pid = package["pid"]
    dest = os.path.join(_root(), pid)
    backup = ""
    moved_new = False
    try:
        with _lock:
            tasks = _load()
            if task_id:
                old = tasks.get(task_id)
                if not old or old.get("status") != "approved" or old.get("agent") != aid:
                    return 409, {"ok": False, "msg": "任务状态已变化，请重新检查后上传"}
                if old.get("plugin") != pid:
                    return 400, {"ok": False, "msg": "ZIP manifest 的 id 必须与获批任务一致"}
                other = _active(tasks, pid)
                if other and other.get("id") != task_id:
                    return 409, {"ok": False, "msg": "这个插件已有另一个进行中的任务"}
                tid = task_id
                t = dict(old)
                source = "agent_upload"
            else:
                other = _active(tasks, pid)
                if other:
                    return 409, {"ok": False, "msg": "这个插件已有一个进行中的任务", "task": _public(other)}
                if os.path.islink(dest):
                    return 409, {"ok": False, "msg": "草稿目录不能是符号链接"}
                if os.path.lexists(dest):
                    # 没有进行中的任务却还有草稿目录 = 旧任务的遗留。上一个任务是已结束的用户上传：走下面的
                    # 「备份 → 替换」；其他来源（Agent 写的、来历不明的）先整体移到备份，不删。
                    last = _by_plugin(tasks, pid, tuple(STATUS_TEXT))
                    if not (last and last.get("source") == "ui_upload" and last.get("status") in ("enabled", "cancelled")):
                        _archive_draft(pid, (last or {}).get("id") or "orphan")
                tid = uuid.uuid4().hex[:12]
                manifest = package["manifest"]
                formal = os.path.join(_ph._plugins_dir(), pid)
                title = str(manifest.get("name") or pid).strip()[:60]
                desc = str(manifest.get("desc") or manifest.get("description") or "通过插件管理页上传 ZIP").strip()[:2000]
                t = {"id": tid, "plugin": pid, "title": title, "desc": desc, "agent": "手动上传", "conv": "",
                     "status": "approved", "created": int(time.time()), "upgrade": os.path.isdir(formal), "tests": []}
                source = "ui_upload"

            if os.path.islink(dest):
                return 409, {"ok": False, "msg": "草稿目录不能是符号链接"}
            if os.path.lexists(dest):
                if not os.path.isdir(dest):
                    return 409, {"ok": False, "msg": "现有草稿路径不是目录，拒绝覆盖"}
                backup = os.path.join(_root(), ".previous-upload-" + uuid.uuid4().hex)
                os.replace(dest, backup)
            try:
                os.replace(package["candidate"], dest)
                moved_new = True
                t.update({"source": source, "archive_files": package["file_count"],
                          "archive_bytes": len(raw), "version": str(package["manifest"].get("version") or "")[:40],
                          "status": "approved", "tested_ok": False,
                          "dirty": bool(package["needs_test"]), "tests": [], "uploaded_at": int(time.time())})
                tasks[tid] = t
                _save(tasks)
            except Exception:
                if moved_new:
                    shutil.rmtree(dest, ignore_errors=True)
                if backup and os.path.lexists(backup):
                    os.replace(backup, dest)
                    backup = ""
                raise
            if backup:
                shutil.rmtree(backup, ignore_errors=True)
                backup = ""
            saved = tasks[tid]
        _audit(aid, "upload %s task=%s via=%s" % (pid, tid, source))
        return 200, {"ok": True, "msg": "ZIP 已校验并放入草稿；尚未启用", "task": _public(saved)}
    except Exception as exc:
        return 500, {"ok": False, "msg": "保存插件草稿失败：%s" % str(exc)[:200]}
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)


def list_tasks(all_=False):
    with _lock:
        tasks = _load()
        rows = [_public(t) for t in tasks.values() if all_ or t.get("status") in ("proposed",) + ACTIVE]
    return sorted(rows, key=lambda r: -(r.get("created") or 0))


# ---------------- Agent：提需求 / 交付 ----------------
def propose(aid, body):
    pid = str(body.get("plugin") or "").strip()
    title = str(body.get("title") or "").strip()[:60]
    desc = str(body.get("desc") or "").strip()[:2000]
    conv = str(body.get("conv") or aid)
    if not _ph.ID_RE.fullmatch(pid):
        return 400, {"ok": False, "msg": "plugin 要用小写字母开头，只含小写字母、数字、下划线，2–32 个字符"}
    if pid in _ext.PACKS:
        return 400, {"ok": False, "msg": "和内置插件包重名了，换个 id"}
    if not title or not desc:
        return 400, {"ok": False, "msg": "title 和 desc 都要写：做什么、怎么用"}
    if not chat_conv_ok(conv):
        conv = aid
    with _lock:
        tasks = _load()
        old = _active(tasks, pid) or _by_plugin(tasks, pid, ("proposed",))
        if old:
            return 409, {"ok": False, "msg": "这个插件已经有一个任务（%s）" % STATUS_TEXT.get(old["status"]), "task": _public(old)}
        tid = uuid.uuid4().hex[:12]
        upgrade = os.path.isdir(os.path.join(_ph._plugins_dir(), pid))
        tasks[tid] = {"id": tid, "plugin": pid, "title": title, "desc": desc, "agent": aid, "conv": conv,
                      "status": "proposed", "created": int(time.time()), "upgrade": upgrade, "tests": []}
        _save(tasks)
        t = tasks[tid]
    _audit(aid, "propose %s %s" % (pid, title))
    mid = _tell(conv, "【插件草稿】%s 提议%s插件「%s」：%s\n点「做」它才会开工（插件页也能点）。" %
          (aid, "升级" if upgrade else "做一个", title, desc[:300]),
          card={"kind": "draft", "ref": tid, "title": "插件草稿 · " + title,
                "buttons": [["cancel", "不用", ""], ["approve", "做", "primary"]]})
    _remember_card(tid, conv, mid)
    return 200, {"ok": True, "task": _public(t), "msg": "已提给用户，等用户点「做」"}


def ready(aid, body):
    pid = str(body.get("plugin") or "")
    summary = str(body.get("summary") or "").strip()[:2000]
    with _lock:
        tasks = _load()
        t = _active(tasks, pid)
        if not t:
            return 404, {"ok": False, "msg": "这个插件没有开发中的任务"}
        if t.get("agent") != aid:
            return 403, {"ok": False, "msg": "只能交付当前 Agent 获批的任务"}
        if t.get("status") != "approved":
            return 409, {"ok": False, "msg": "这个任务已经进入 ready/启用阶段"}
        e = _ph._scan_one(pid, _root())
        probs = (e.get("errors") or []) + (e.get("code_errors") or [])
        if probs:
            return 409, {"ok": False, "msg": "草稿还有问题：" + "；".join(probs[:5])}
        needs_test = bool(e.get("has_code") and _ph.needs_code(e.get("manifest")))
        if needs_test and (not t.get("tested_ok") or t.get("dirty")):
            return 409, {"ok": False, "msg": "改完之后还没有试跑成功过（POST /api/agent/exec），先测再交"}
        t["dirty"] = False
        t.update({"status": "ready", "ready_at": int(time.time()), "summary": summary})
        _save(tasks)
        out = _public(t)
    _audit(aid, "ready %s" % pid)
    _close_cards(t, "已交付")   # 之前的「做」卡片如果还开着，也收起来
    mid = _tell(t["conv"], "【插件草稿】「%s」做好了，自测通过。%s\n点「启用」才会上线（插件页也能点%s）。" % (
        t["title"], summary[:500], "，带页面的可先预览" if out.get("page") else ""),
          card={"kind": "draft", "ref": t["id"], "title": "插件做好了 · " + t["title"],
                "buttons": [["cancel", "不要了", ""], ["enable", "启用", "primary"]]})
    _remember_card(t["id"], t["conv"], mid)
    return 200, {"ok": True, "task": out}


# ---------------- Agent：文件 ----------------
def _split(path):
    """'plugins_draft/<pid>/a/b.py' -> (root, pid, rel)。不合法抛 ValueError。"""
    p = str(path or "").replace("\\", "/").strip().lstrip("/")
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if not parts or any(x == ".." for x in parts):
        raise ValueError("路径不合法")
    return parts[0], parts[1:]


def _resolve_read(path):
    root, rest = _split(path)
    if root == "docs" and len(rest) == 1 and re.fullmatch(r"PLUGIN_[A-Z0-9_]{1,40}\.md", rest[0]):
        return os.path.join(_REPO, "docs", rest[0])
    if root not in ("plugins_draft", "plugins"):
        raise PermissionError("只能读 plugins_draft/、plugins/ 和 docs/PLUGIN_*.md")
    base = os.path.realpath(_root() if root == "plugins_draft" else _ph._plugins_dir())
    fp = os.path.realpath(os.path.join(base, *rest)) if rest else base
    if fp != base and not fp.startswith(base + os.sep):
        raise PermissionError("路径越界")
    return fp


def fs_list(aid, path):
    try:
        fp = _resolve_read(path or "plugins_draft/")
    except (ValueError, PermissionError) as ex:
        return 403, {"ok": False, "msg": str(ex)}
    if not os.path.isdir(fp):
        return 404, {"ok": False, "msg": "没有这个目录"}
    rows = []
    for n in sorted(os.listdir(fp))[:200]:
        if n == "__pycache__" or n.startswith("."):
            continue
        q = os.path.join(fp, n)
        rows.append({"name": n, "type": "dir" if os.path.isdir(q) else "file",
                     "size": os.path.getsize(q) if os.path.isfile(q) else 0})
    return 200, {"ok": True, "path": path, "entries": rows}


def fs_read(aid, path):
    try:
        fp = _resolve_read(path)
    except (ValueError, PermissionError) as ex:
        return 403, {"ok": False, "msg": str(ex)}
    if not os.path.isfile(fp):
        return 404, {"ok": False, "msg": "没有这个文件"}
    if os.path.getsize(fp) > 1024 * 1024:
        return 413, {"ok": False, "msg": "文件太大"}
    with open(fp, encoding="utf-8", errors="replace") as f:
        text = f.read()
    return 200, {"ok": True, "path": path, "content": text, "size": len(text.encode("utf-8"))}


def _writable(path, aid):
    """返回 (pid, 绝对路径, 任务)；不能写抛 PermissionError/ValueError。调用方持锁。

    只有任务所属的 Agent（t["agent"] == aid）能写/删；用户通过插件页上传的草稿（source == "ui_upload"）
    任何 Agent 都不能写/删。"""
    root, rest = _split(path)
    if root != "plugins_draft" or len(rest) < 2:
        raise PermissionError("只能写 plugins_draft/<插件 id>/ 下面的文件")
    pid, rel = rest[0], rest[1:]
    if len(rel) > 3 or any(not NAME_RE.fullmatch(x) or x == "__pycache__" for x in rel):
        raise ValueError("文件名只能用字母、数字、下划线、点和减号，最多 3 层目录")
    if not rel[-1].lower().endswith(ALLOWED_EXT):
        raise ValueError("只能写 %s 文件" % " ".join(ALLOWED_EXT))
    t = _active(_load(), pid)
    if not t:
        raise PermissionError("「%s」没有开发中的任务：先 propose，等用户点「做」" % pid)
    if t.get("source") == "ui_upload":
        raise PermissionError("「%s」是用户上传的草稿，Agent 不能改写或删除" % pid)
    if not aid or t.get("agent") != aid:
        raise PermissionError("只能改当前 Agent 获批的草稿（「%s」属于 %s）" % (pid, t.get("agent") or "其他人"))
    base = os.path.realpath(os.path.join(_root(), pid))
    fp = os.path.realpath(os.path.join(base, *rel))
    if not fp.startswith(base + os.sep):
        raise PermissionError("路径越界")
    return pid, fp, t


def _rate_ok(aid):
    now = time.time()
    xs = [x for x in _writes.get(aid, []) if now - x < WRITE_BURST[1]]
    if len(xs) >= WRITE_BURST[0]:
        _writes[aid] = xs
        return False
    xs.append(now)
    _writes[aid] = xs
    return True


def _mark_dirty(pid):
    """草稿文件被写/删：标脏并清掉试跑通过记录（之前的试跑不再算数）。调用方持锁。"""
    tasks = _load()
    t = _active(tasks, pid)
    if t:
        t["dirty"] = True
        t["tested_ok"] = False
        if t["status"] == "ready":   # 交付后又改了：退回开发中，要重新测
            t["status"] = "approved"
        _save(tasks)


def fs_write(aid, body):
    content = body.get("content")
    if not isinstance(content, str):
        return 400, {"ok": False, "msg": "content 要是文字"}
    data = content.encode("utf-8")
    if len(data) > FILE_MAX:
        return 413, {"ok": False, "msg": "单个文件最大 256KB"}
    with _lock:
        try:
            pid, fp, t = _writable(body.get("path"), aid)
        except (ValueError, PermissionError) as ex:
            return 403, {"ok": False, "msg": str(ex)}
        if not _rate_ok(aid):
            return 429, {"ok": False, "msg": "写得太快了，10 秒内最多 20 次"}
        if not os.path.exists(fp) and len(_files(pid)) >= FILES_PER_DRAFT:
            return 413, {"ok": False, "msg": "一个草稿最多 %d 个文件" % FILES_PER_DRAFT}
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        tmp = fp + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, fp)
        _mark_dirty(pid)
    _audit(aid, "write %s (%d B)" % (body.get("path"), len(data)))
    return 200, {"ok": True, "path": body.get("path"), "size": len(data)}


def fs_delete(aid, body):
    with _lock:
        try:
            pid, fp, t = _writable(body.get("path"), aid)
        except (ValueError, PermissionError) as ex:
            return 403, {"ok": False, "msg": str(ex)}
        if not os.path.isfile(fp):
            return 404, {"ok": False, "msg": "没有这个文件"}
        os.remove(fp)
        _mark_dirty(pid)
    _audit(aid, "delete %s" % body.get("path"))
    return 200, {"ok": True}


# ---------------- Agent：试跑 ----------------
class DraftCtx(_ph.Ctx):
    """试跑用：数据在 data/plugins_draft/<id>/，消息和事件不真发，日志收在结果里。设置读草稿自己的，没有就读已上线版本的。
    ctx.call 只能调 read 能力（草稿不能改真实数据）。"""

    def __init__(self, pid):
        _ph.Ctx.__init__(self, pid)
        self.store = _ph._Store(pid, os.path.join(_ddir(pid), "store.json"))
        self.logs = []
        self.sent = []
        self.emitted = []

    def log(self, msg):
        if len(self.logs) < 200:
            self.logs.append(str(msg)[:2000])

    def notify(self, text, agent=None):
        text = str(text or "").strip()
        if text and len(self.sent) < 20:
            self.sent.append(text[:2000])
        return bool(text)

    def setting(self, name):
        d = _ph._read_json(os.path.join(_ddir(self.id), "settings.json"), {})
        if isinstance(d, dict) and str(name) in d:
            return d[str(name)]
        return _ph._settings_load(self.id).get(str(name))

    def call(self, name, args=None):
        cap = _caps.get(str(name or ""))
        if cap and (cap["mode"] != "read" or cap["risk"] != "normal"):
            self.log("草稿试跑里拒绝了 ctx.call(%s)：会改数据或高风险" % name)
            return {"ok": False, "status": 403, "error": "draft_readonly", "msg": "草稿试跑里只能调用只读能力，「%s」会改数据或是高风险" % name}
        return _ph.Ctx.call(self, name, args)

    def emit(self, name, payload=None, dedupe_key=None):
        if len(self.emitted) < 50:
            self.emitted.append({"name": str(name or "")[:64], "payload": payload if isinstance(payload, dict) else {}})
        return "draft-%d" % len(self.emitted)


def _draft_cap(e, pid, name):
    """草稿 manifest 里的能力声明 -> (能力全名, schema, mode)；没有返回 None。"""
    m = e.get("manifest") or {}
    if name == "calendar.source." + pid and m.get("calendar") is not None:
        return name, {"from": {"type": "string", "required": True, "max": 10}, "to": {"type": "string", "required": True, "max": 10}}, "read"
    for p in m.get("provides") or []:
        if isinstance(p, dict) and p.get("name") == name:
            return name, p.get("schema") or {}, p.get("mode")
    return None


def agent_exec(aid, body):
    """试跑草稿：{plugin, capability, args} 跑 handle(ctx, capability, args)；{plugin, run: true} 跑 run(ctx)。
    capability 可写短名（不带「<插件 id>.」）；preview=True（页面预览里的 WB.call）只许 read 能力。"""
    pid = str(body.get("plugin") or "")
    with _lock:
        t = _active(_load(), pid)
    if not t:
        return 403, {"ok": False, "msg": "「%s」没有开发中的任务" % pid}
    if t.get("agent") != aid:
        return 403, {"ok": False, "msg": "只能试跑当前 Agent 获批的任务"}
    e = _ph._scan_one(pid, _root())
    probs = (e.get("errors") or []) + (e.get("code_errors") or [])
    if probs:
        return 200, {"ok": False, "stage": "check", "problems": probs, "warnings": e.get("warnings") or []}
    run = bool(body.get("run"))
    entry = "run" if run else "handle"
    if entry not in (e.get("entries") or []):
        return 200, {"ok": False, "stage": "check", "problems": ["plugin.py 里没有 %s()" % entry]}
    name, args = None, None
    if not run:
        name = str(body.get("capability") or "")
        if name and "." not in name:
            name = "%s.%s" % (pid, name)
        decl = _draft_cap(e, pid, name)
        if not decl:
            return 200, {"ok": False, "stage": "check", "problems": ["manifest 里没有能力 %s（provides / calendar）" % (name or "（没写 capability）")]}
        if body.get("preview") and decl[2] != "read":
            return 403, {"ok": False, "stage": "check", "msg": "页面预览里只能调用只读能力；会改数据的能力请在插件页草稿卡片上「试跑」"}
        try:
            args = _caps.validate(_caps._check_schema(decl[1]), body.get("args"))
        except ValueError as ex:
            return 200, {"ok": False, "stage": "params", "problems": [str(ex)]}
    ctx = DraftCtx(pid)
    t0 = time.time()
    res = {"ok": True, "stage": "run", "warnings": e.get("warnings") or []}
    try:
        r = _ph._run_child(ctx, entry, name, args, path=e["path"], timeout=EXEC_TIMEOUT, ddir=_ddir(pid), log=ctx.log)
        if entry == "handle" and name.startswith("calendar.source."):
            if isinstance(r, dict):
                r = r.get("events")
            if not isinstance(r, list):
                raise ValueError("日程来源要返回日程项列表（或 {\"events\": [...]}）")
        elif entry == "handle" and not isinstance(r, dict):
            raise ValueError("handle 要返回 dict，实际返回了 %s" % type(r).__name__)
        blob = json.dumps(r, ensure_ascii=False, default=str)
        if len(blob.encode("utf-8")) > _ph.RESULT_MAX:
            raise ValueError("返回结果超过 256KB")
        res["result"] = json.loads(blob)
    except Exception as ex:
        res.update({"ok": False, "error": "%s：%s" % (type(ex).__name__, str(ex)[:300])})
    res.update({"ms": int((time.time() - t0) * 1000), "logs": ctx.logs, "notify": ctx.sent, "emitted": ctx.emitted})
    with _lock:
        tasks = _load()
        t = _active(tasks, pid)
        if t:
            t.setdefault("tests", []).append({"at": int(time.time()), "by": aid, "what": "run" if run else name,
                                              "ok": res["ok"], "error": res.get("error", ""), "ms": res["ms"]})
            t["tests"] = t["tests"][-20:]
            if res["ok"]:
                t.update({"tested_ok": True, "dirty": False})
            _save(tasks)
    _audit(aid, "exec %s %s -> %s" % (pid, "run" if run else name, "ok" if res["ok"] else res.get("error")))
    return 200, res


def capabilities():
    from wbcore.plugins import upload as _upload

    data = [c["name"][len("data."):] for c in _caps.all_caps("data.") if _caps.provider_enabled(c["provider"])]
    plugins = []
    for p in _ph.list_plugins():
        plugins.append({"id": p.get("id"), "name": p.get("name"), "status": p.get("status"), "builtin": bool(p.get("builtin")),
                        "capabilities": [{"name": c.get("name"), "desc": c.get("desc"), "mode": c.get("mode"),
                                          "schema": c.get("schema")} for c in (p.get("capabilities") or [])]})
    return {"ok": True, "api_version": _ph.PLUGIN_API_VERSION, "ctx_data": data, "plugins": plugins,
            "capabilities": "GET /api/agent/plugins/tools（能力注册表全量，含别的插件已开放的能力，写插件前先看能不能直接用）",
            "drafts": list_tasks(), "dev_doc": "/api/agent/dev-doc",
            "limits": {"file_max": FILE_MAX, "files_per_draft": FILES_PER_DRAFT, "exec_timeout": EXEC_TIMEOUT,
                       "ext": list(ALLOWED_EXT), "upload_archive_max": _upload.ARCHIVE_MAX,
                       "upload_unpacked_max": _upload.UNPACKED_MAX, "upload_file_max": _upload.FILE_MAX,
                       "upload_files_max": _upload.FILES_MAX},
            "plugin_upload": {"method": "POST", "path": "/api/agent/plugin/upload",
                              "content_type": "application/zip", "task_header": "X-Plugin-Task"}}


def dev_doc():
    try:
        with open(os.path.join(_REPO, "docs", "PLUGIN_DEV.md"), encoding="utf-8") as f:
            return f.read()
    except Exception:
        return ""


# ---------------- 版本：启用前自动备份，插件页可一键回滚 ----------------
VERSIONS_KEEP = 10


def _vdir(pid):
    return os.path.join(_ph._data_root(), "plugin_versions", pid)


def _backup(pid):
    """把 plugins/<pid> 当前文件存一版。返回版本名或 ""。"""
    cur = os.path.join(_ph._plugins_dir(), pid)
    if not os.path.isdir(cur):
        return ""
    name = time.strftime("%Y%m%d-%H%M%S")
    dst = os.path.join(_vdir(pid), name)
    n = 1
    while os.path.exists(dst):
        n += 1
        dst = os.path.join(_vdir(pid), "%s-%d" % (name, n))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copytree(cur, dst, ignore=shutil.ignore_patterns("__pycache__"))
    old = sorted(os.listdir(_vdir(pid)))
    for x in old[:max(0, len(old) - VERSIONS_KEEP)]:
        shutil.rmtree(os.path.join(_vdir(pid), x), ignore_errors=True)
    return os.path.basename(dst)


def _install(pid, src):
    """停用 → 备份当前 → 用 src 整体替换 plugins/<pid>（先拷到 .new 再换，避免半截）。
    返回旧版声明的能力 / 事件名（停用时先不标规则失效，装好新版后由 _after_install 只标新版不再提供的）。"""
    dst = os.path.join(_ph._plugins_dir(), pid)
    old = _ph.declared_names(pid) if _ph._state()["enabled"].get(pid) is not None else set()
    if _ph._state()["enabled"].get(pid) is not None:
        _ph.disable(pid, invalidate=False)
    _backup(pid)
    tmp = dst + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(src, tmp, ignore=shutil.ignore_patterns("__pycache__", "*.tmp"))
    shutil.rmtree(dst, ignore_errors=True)
    os.replace(tmp, dst)
    return old


def _after_install(pid, old, ok):
    """升级后：新版没再提供的能力 / 事件（启用失败则全部）→ 引用它们的联动规则标失效并暂停。"""
    if not old:
        return []
    gone = old - (_ph.declared_names(pid) if ok else set())
    return _rules.invalidate(gone, gone, "插件「%s」升级后不再提供" % pid) if gone else []


def versions(pid):
    d = _vdir(pid)
    rows = []
    if os.path.isdir(d):
        for x in sorted(os.listdir(d), reverse=True):
            m = _ph._read_json(os.path.join(d, x, "manifest.json"), {})
            rows.append({"name": x, "version": str((m or {}).get("version") or "")[:40]})
    return rows


def rollback(pid, name):
    """用备份的版本替换当前插件（当前的也先备份，所以回滚本身也能再退回）。返回 (ok, msg)。"""
    name = str(name or "")
    if not _ph.ID_RE.fullmatch(pid) or not NAME_RE.fullmatch(name):
        return False, "参数不对"
    src = os.path.join(_vdir(pid), name)
    if not os.path.isfile(os.path.join(src, "manifest.json")):
        return False, "没有这个版本"
    with _lock:
        was_on = _ph._state()["enabled"].get(pid) is not None
        old = _install(pid, src)
        _ph.scan()
        if was_on:
            ok, msg = _ph.enable(pid)
            _after_install(pid, old, ok)
            if not ok:
                return False, "已换回，但启用失败：%s" % msg
    _audit("user", "rollback %s -> %s" % (pid, name))
    return True, ""


# ---------------- 删除（进回收站，可恢复）----------------
TRASH_KEEP = 20
DIR_RE = re.compile(r"[A-Za-z0-9_\-]{1,64}")


def _trash_root():
    return os.path.join(_ph._data_root(), "plugin_trash")


def uninstall(pid, with_data=False):
    """删除用户插件：要先停用；代码移到回收站；数据默认留在原处（with_data=True 时一起进回收站）。返回 (ok, msg)。"""
    if not DIR_RE.fullmatch(pid or ""):   # 和 scan() 认的文件夹名一致：名字不合规的坏插件也能删
        return False, "插件 id 不对"
    from wbcore.plugins import packs_ext as _pext
    if _ext.is_ext(pid) or (pid not in _ext.PACKS and pid in _pext.ext_pack_ids()):   # 扩展包：代码进扩展包回收站，数据原地保留（2026-12-04）
        return _pext.uninstall(pid)
    if pid in _ext.PACKS:   # 随仓库发布的包：不动代码文件（仓库更新会带回来），记成「已删除」；数据原地保留
        ok, msg = _ext.remove_pack(pid)
        if ok:
            _audit("user", "uninstall pack %s" % pid)
        return ok, msg
    code = os.path.join(_ph._plugins_dir(), pid)
    if not os.path.isdir(code):
        return False, "没有这个插件"
    with _lock:
        if _ph.plugin_status(pid) == "on" or _ph._state()["enabled"].get(pid) is not None:
            return False, "先停用再删除"
        if _active(_load(), pid):
            return False, "这个插件还有开发中的草稿任务，先在「Agent 草稿」里取消"
        name = "%s-%s" % (pid, time.strftime("%Y%m%d-%H%M%S"))
        dst = os.path.join(_trash_root(), name)
        n = 1
        while os.path.exists(dst):
            n += 1
            dst = os.path.join(_trash_root(), "%s-%d" % (name, n))
        os.makedirs(dst)
        version = str((_ph._read_json(os.path.join(code, "manifest.json"), {}) or {}).get("version") or "")[:40]
        shutil.move(code, os.path.join(dst, "code"))
        data_dir = _ph._pdata(pid)
        moved_data = False
        if with_data and os.path.isdir(data_dir):
            shutil.move(data_dir, os.path.join(dst, "data"))
            moved_data = True
        _ph._write_json(os.path.join(dst, "meta.json"), {"id": pid, "at": int(time.time()), "version": version,
                                                         "with_data": moved_data})
        # 2026-12-02 二期：授权层已去掉，data/cap_grants.json 只留底不再读，删除插件时也不再去改它
        _ph.forget(pid)
        old = sorted(os.listdir(_trash_root()))
        for x in old[:max(0, len(old) - TRASH_KEEP)]:
            shutil.rmtree(os.path.join(_trash_root(), x), ignore_errors=True)
    _audit("user", "uninstall %s%s" % (pid, " +data" if moved_data else ""))
    return True, ""


def trash_list():
    try:
        rows = _ext.removed_packs()
    except Exception:
        rows = []
    try:
        from wbcore.plugins import packs_ext as _pext
        rows += _pext.trash_list()   # 扩展包：升级前的旧版、卸载的代码（name 以 ext: 开头）
    except Exception as e:
        print("[plugin-draft] 扩展包回收站读不了：%r" % (e,), flush=True)
    root = _trash_root()
    if os.path.isdir(root):
        for x in sorted(os.listdir(root), reverse=True):
            m = _ph._read_json(os.path.join(root, x, "meta.json"), {})
            if isinstance(m, dict) and m.get("id") and os.path.isdir(os.path.join(root, x, "code")):
                rows.append({"name": x, "id": m["id"], "at": m.get("at", 0), "version": m.get("version", ""),
                             "with_data": bool(m.get("with_data"))})
    rows.sort(key=lambda r: -(r.get("at") or 0))
    return rows


def restore(name):
    """从回收站恢复（恢复后是停用状态）。返回 (ok, msg)。"""
    name = str(name or "")
    if name.startswith("ext:"):   # 扩展包回收站：回退到旧版 / 装回卸载的（2026-12-04）
        from wbcore.plugins import packs_ext as _pext
        try:
            return True, _pext.restore(name[4:])["msg"]
        except _pext.ExtError as e:
            return False, str(e) + ("：" + "；".join(e.problems[:5]) if e.problems else "")
    if name.startswith("pack:"):
        pid = name[5:]
        if not DIR_RE.fullmatch(pid):
            return False, "参数不对"
        ok, msg = _ext.restore_pack(pid)
        if ok:
            _audit("user", "restore pack %s" % pid)
        return ok, msg
    if not NAME_RE.fullmatch(name):
        return False, "参数不对"
    src = os.path.join(_trash_root(), name)
    m = _ph._read_json(os.path.join(src, "meta.json"), {})
    pid = (m or {}).get("id") if isinstance(m, dict) else None
    if not pid or not DIR_RE.fullmatch(pid) or not os.path.isdir(os.path.join(src, "code")):
        return False, "回收站里没有这一项"
    with _lock:
        dst = os.path.join(_ph._plugins_dir(), pid)
        if os.path.exists(dst):
            return False, "已经有同名插件「%s」，先删除或改名再恢复" % pid
        note = ""
        if os.path.isdir(os.path.join(src, "data")):
            if os.path.exists(_ph._pdata(pid)):
                note = "；数据目录已经有新数据，旧数据留在回收站没覆盖"
        os.makedirs(_ph._plugins_dir(), exist_ok=True)
        shutil.move(os.path.join(src, "code"), dst)
        if os.path.isdir(os.path.join(src, "data")) and not note:
            os.makedirs(os.path.dirname(_ph._pdata(pid)), exist_ok=True)
            shutil.move(os.path.join(src, "data"), _ph._pdata(pid))
        if not os.path.isdir(os.path.join(src, "data")):
            shutil.rmtree(src, ignore_errors=True)
        _ph.scan()
    _audit("user", "restore %s from %s" % (pid, name))
    return True, ("已恢复，现在是停用状态" + note)


# ---------------- 用户：做 / 取消 / 启用 ----------------
def user_op(op, tid):
    with _lock:
        tasks = _load()
        t = tasks.get(str(tid or ""))
        if not t:
            return False, "没有这个草稿任务"
        pid = t["plugin"]
        if op == "approve":
            if t["status"] != "proposed":
                return False, "这个任务现在是「%s」" % STATUS_TEXT.get(t["status"])
            if _active(tasks, pid):
                return False, "这个插件已经有一个开发中的任务"
            t.update({"status": "approved", "approved_at": int(time.time()), "tested_ok": False, "dirty": False})
            _save(tasks)
            dst = os.path.join(_root(), pid)
            if os.path.lexists(dst) and (os.path.islink(dst) or not os.path.isdir(dst) or os.listdir(dst)):
                _archive_draft(pid, "leftover")   # 旧任务遗留的草稿：先备份，新任务从干净目录（或上线版本）开始
            os.makedirs(dst, exist_ok=True)
            cur = os.path.join(_ph._plugins_dir(), pid)
            if os.path.isdir(cur) and not os.listdir(dst):   # 升级：先把上线版本拷进草稿，在它基础上改
                shutil.copytree(cur, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        elif op == "cancel":
            if t["status"] not in ("proposed",) + ACTIVE:
                return False, "这个任务已经结束了"
            t["status"] = "cancelled"
            _save(tasks)
            if not _active(tasks, pid):
                try:
                    _archive_draft(pid, t["id"])   # 草稿移到备份，同一 id 之后能再上传/再提议
                except Exception as ex:
                    print("[plugin-draft] 取消后备份草稿失败：%r" % ex, flush=True)
        elif op == "ready":
            if t.get("source") != "ui_upload":
                return False, "这个操作只适用于手动上传的草稿"
            if t["status"] != "approved":
                return False, "这个草稿现在是「%s」" % STATUS_TEXT.get(t["status"])
            e = _ph._scan_one(pid, _root())
            probs = (e.get("errors") or []) + (e.get("code_errors") or [])
            if probs:
                return False, "草稿有问题：" + "；".join(probs[:3])
            needs_test = bool(e.get("has_code") and _ph.needs_code(e.get("manifest")))
            if needs_test and (not t.get("tested_ok") or t.get("dirty")):
                return False, "这个插件包含可运行代码，请先在草稿页试跑成功"
            t.update({"status": "ready", "ready_at": int(time.time()), "summary": "上传包已通过静态校验",
                      "dirty": False})
            _save(tasks)
        elif op == "enable":
            if t["status"] != "ready":
                return False, "还没做好（%s）" % STATUS_TEXT.get(t["status"])
            src = os.path.join(_root(), pid)
            e = _ph._scan_one(pid, _root())
            probs = (e.get("errors") or []) + (e.get("code_errors") or [])
            if probs:
                return False, "草稿有问题：" + "；".join(probs[:3])
            old = _install(pid, src)
            ok, msg = _ph.enable(pid)
            _after_install(pid, old, ok)
            if not ok:
                return False, "复制好了，但启用失败：%s" % msg
            t.update({"status": "enabled", "enabled_at": int(time.time())})
            _save(tasks)
            try:
                _archive_draft(pid, t["id"])   # 已复制到 plugins/：草稿移到备份，同一 id 之后能再上传/再提议
            except Exception as ex:
                print("[plugin-draft] 启用后备份草稿失败：%r" % ex, flush=True)
        else:
            return False, "不认识的操作"
    _audit("user", "%s %s" % (op, pid))
    _close_cards(t, {"approve": "已同意开工", "cancel": "已取消", "ready": "已完成校验，待启用", "enable": "已启用"}[op])
    if op == "approve":
        _tell(t["conv"], "同意，开工做「%s」吧。只能写 plugins_draft/%s/，用 /api/agent/exec 自测，测通了调 /api/agent/plugin/ready 交给我启用。" %
              (t["title"], pid), as_user=True, agent=t.get("agent", ""))
    elif op == "enable":
        _tell(t["conv"], "【插件】「%s」已上线。" % t["title"])
    elif op == "cancel":
        _tell(t["conv"], "【插件草稿】「%s」已取消，草稿文件已移到备份（data/plugin_draft_archive/）。" % t["title"])
    return True, ""


# ---- 跨模块引用（放在文件末尾，避免循环导入）----
from wbcore.config import NOTIFY_SENDER  # noqa: E402
from wbcore.chat import chat_append, chat_card_done, chat_conv_ok, group_route_user  # noqa: E402
from wbcore.plugins import packs as _ext  # noqa: E402
from wbcore.plugins import capabilities as _caps  # noqa: E402
from wbcore.plugins import rules as _rules  # noqa: E402


def purge(name):
    """回收站里彻底删除一项：插件代码（和一起放进来的数据）直接删掉，不能恢复。"""
    name = str(name or "")
    if name.startswith("ext:"):
        from wbcore.plugins import packs_ext as _pext
        ok, msg = _pext.purge(name[4:])
    elif name.startswith("pack:"):
        pid = name[5:]
        if not DIR_RE.fullmatch(pid):
            return False, "参数不对"
        ok, msg = _ext.purge_pack(pid)
    else:
        if not NAME_RE.fullmatch(name):
            return False, "参数不对"
        src = os.path.join(_trash_root(), name)
        if not os.path.isdir(src):
            return False, "回收站里没有这一项"
        with _lock:
            shutil.rmtree(src, ignore_errors=True)
        ok, msg = (not os.path.exists(src)), "没删干净，可能被占用，稍后再试"
    if ok:
        _audit("user", "purge %s" % name)
        msg = ""
    return ok, msg
