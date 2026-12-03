"""第一方思维导图的受限 JSON 存储；不执行用户提供的代码。"""
import fcntl
import json
import math
import os
import re
import time
import uuid
from copy import deepcopy

from wbcore.config import STATE_DIR

MINDMAP_DIR = os.path.join(STATE_DIR, "data")
MINDMAP_FILE = os.path.join(MINDMAP_DIR, "mindmap.json")
MINDMAP_LOCK = os.path.join(MINDMAP_DIR, "mindmap.lock")
MINDMAP_MAX_BYTES = 64 * 1024
MINDMAP_MAX_NODES = 120
MINDMAP_MAX_EDGES = 240
MINDMAP_MAX_TEXT = 180
MINDMAP_MAX_TITLE = 80
MINDMAP_MAX_COORD = 5000.0
MINDMAP_COLORS = frozenset(("teal", "blue", "amber", "rose", "violet"))
_ID_RE = re.compile(r"[0-9a-f]{32}\Z")


def _default_map():
    return {"schema_version": 1, "revision": 0, "title": "新建思维导图", "nodes": [], "edges": []}


class MindMapConflict(ValueError):
    """客户端基于旧版本保存；current 提供服务器当前版本供提示/恢复。"""
    def __init__(self, current):
        super().__init__("导图已在其他页面更新，请先加载服务器版本")
        self.current = current


def _valid_text(value, field, limit, allow_empty=False):
    if not isinstance(value, str):
        raise ValueError(field + "格式不正确")
    value = value.strip()
    if not value and not allow_empty:
        raise ValueError(field + "不能为空")
    if len(value) > limit:
        raise ValueError(field + "内容过长")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(field + "包含无效字符")
    return value


def _coordinate(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(field + "格式不正确")
    value = float(value)
    if not math.isfinite(value) or value < 0 or value > MINDMAP_MAX_COORD:
        raise ValueError(field + "超出范围")
    return round(value, 2)


def _normalize_map(data):
    if not isinstance(data, dict) or set(data) != {"schema_version", "revision", "title", "nodes", "edges"}:
        raise ValueError("导图数据格式不正确")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValueError("导图版本不受支持")
    revision = data["revision"]
    if type(revision) is not int or revision < 0:
        raise ValueError("导图版本号格式不正确")
    title = _valid_text(data["title"], "导图名称", MINDMAP_MAX_TITLE)
    nodes = data["nodes"]
    edges = data["edges"]
    if not isinstance(nodes, list) or len(nodes) > MINDMAP_MAX_NODES:
        raise ValueError("节点数量超出上限")
    if not isinstance(edges, list) or len(edges) > MINDMAP_MAX_EDGES:
        raise ValueError("连线数量超出上限")

    clean_nodes = []
    ids = set()
    for node in nodes:
        if not isinstance(node, dict) or set(node) != {"id", "text", "x", "y", "color"}:
            raise ValueError("节点数据格式不正确")
        node_id = node["id"]
        if not isinstance(node_id, str) or not _ID_RE.fullmatch(node_id) or node_id in ids:
            raise ValueError("节点编号无效或重复")
        text = _valid_text(node["text"], "节点内容", MINDMAP_MAX_TEXT)
        color = node["color"]
        if not isinstance(color, str) or color not in MINDMAP_COLORS:
            raise ValueError("节点颜色不受支持")
        ids.add(node_id)
        clean_nodes.append({"id": node_id, "text": text,
                            "x": _coordinate(node["x"], "节点横坐标"),
                            "y": _coordinate(node["y"], "节点纵坐标"), "color": color})

    clean_edges = []
    pairs = set()
    for edge in edges:
        if not isinstance(edge, dict) or set(edge) != {"from", "to"}:
            raise ValueError("连线数据格式不正确")
        source, target = edge["from"], edge["to"]
        if (not isinstance(source, str) or not _ID_RE.fullmatch(source)
                or not isinstance(target, str) or not _ID_RE.fullmatch(target)
                or source not in ids or target not in ids or source == target):
            raise ValueError("连线端点无效")
        pair = tuple(sorted((source, target)))
        if pair in pairs:
            raise ValueError("连线重复")
        pairs.add(pair)
        clean_edges.append({"from": source, "to": target})

    result = {"schema_version": 1, "revision": revision, "title": title,
              "nodes": clean_nodes, "edges": clean_edges}
    encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MINDMAP_MAX_BYTES:
        raise ValueError("导图数据超出大小上限")
    return result


# ---------------------------------------------------------------------------
# 多张导图（2026-11-30）：data/mindmaps/<id>.json 每张一份；data/mindmaps/.trash/ 是「最近删除」。
# 旧的单份 data/mindmap.json 首次访问时迁移成 id=main，原文件改名 mindmap.json.migrated 留备份。
# 所有导图共用一把文件锁 MINDMAP_LOCK（写入量很小，一把锁最简单、不会死锁）。
# ---------------------------------------------------------------------------
MAIN_ID = "main"
MINDMAP_MAX_MAPS = 200
MINDMAP_MAX_TRASH = 200
_MAP_ID_RE = re.compile(r"[0-9a-z][0-9a-z_-]{0,31}\Z")
_TRASH_ID_RE = re.compile(r"([0-9a-z][0-9a-z_-]{0,31})@([0-9]{10,16})\Z")
_DEFAULT_TITLE = "新建思维导图"
_migrate_failed = {"sig": None}
_summary_cache = {}


class MindMapNotFound(LookupError):
    """非 main 的导图不存在（没建过或已删除）。"""


class MindMapLimit(ValueError):
    """导图或「最近删除」数量到上限。"""


def maps_dir():
    return os.path.join(MINDMAP_DIR, "mindmaps")


def trash_dir():
    return os.path.join(maps_dir(), ".trash")


def valid_map_id(value):
    """导图 id：小写字母、数字、_、-，1–32 位，首字符是字母或数字；不合法抛 ValueError（防路径穿越）。"""
    if not isinstance(value, str) or not _MAP_ID_RE.fullmatch(value):
        raise ValueError("导图编号无效（只能用小写字母、数字、- 和 _，最多 32 位）")
    return value


def _new_path(map_id):
    return os.path.join(maps_dir(), valid_map_id(map_id) + ".json")


def _path(map_id):
    """导图实际读写的文件。main 在迁移没完成（旧文件损坏、写新文件失败）时回退到旧的 data/mindmap.json。"""
    path = _new_path(map_id)
    if map_id == MAIN_ID and not os.path.exists(path) and os.path.exists(MINDMAP_FILE):
        return MINDMAP_FILE
    return path


def _exists(map_id):
    return os.path.exists(_path(map_id))


def _read_path(path):
    try:
        if os.path.getsize(path) > MINDMAP_MAX_BYTES:
            raise ValueError("导图数据文件超出大小上限")
        with open(path, encoding="utf-8") as stream:
            raw = json.load(stream)
    except FileNotFoundError:
        raise
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("导图数据文件无法读取")
    return _normalize_map(raw)


def _fsync_dir(folder):
    try:
        dir_fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _write_path(path, data):
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(encoded) > MINDMAP_MAX_BYTES:
        raise ValueError("导图数据超出大小上限")
    temporary = path + "." + uuid.uuid4().hex + ".tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
        _fsync_dir(folder)
    finally:
        try:
            if os.path.exists(temporary):
                os.remove(temporary)
        except OSError:
            pass


def _backup_legacy_unlocked():
    """旧文件改名留备份（已有 .migrated 就带时间戳），绝不删除。"""
    target = MINDMAP_FILE + ".migrated"
    if os.path.exists(target):
        target = "%s.migrated-%d" % (MINDMAP_FILE, int(time.time() * 1000))
    os.rename(MINDMAP_FILE, target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    _fsync_dir(MINDMAP_DIR)
    return target


def _count_unlocked():
    try:
        names = os.listdir(maps_dir())
    except FileNotFoundError:
        names = []
    ids = {n[:-5] for n in names if n.endswith(".json") and _MAP_ID_RE.fullmatch(n[:-5])}
    if os.path.exists(MINDMAP_FILE):
        ids.add(MAIN_ID)
    return len(ids)


def _new_id_unlocked():
    for _ in range(20):
        mid = "m" + uuid.uuid4().hex[:12]
        if not os.path.exists(_new_path(mid)):
            return mid
    raise ValueError("生成导图编号失败，请重试")


def _migrate_unlocked():
    """把旧 data/mindmap.json 迁成 mindmaps/main.json（调用方持有排他锁）。幂等：

    - 只有旧文件：校验 → 原子写新文件 → 旧文件改名 .migrated；任何一步失败都保留旧文件，main 继续读写旧文件。
    - 新旧都在（上次写完新文件没来得及改名，或回滚旧版后又写了旧文件）：内容相同就只改名；不同且旧文件有效，
      把旧文件内容另存成一张新导图「…（旧版文件）」，再改名。旧文件始终留备份，不丢数据。
    """
    if not os.path.exists(MINDMAP_FILE):
        return
    try:
        st = os.stat(MINDMAP_FILE)
        sig = (MINDMAP_FILE, st.st_mtime_ns, st.st_size)
    except OSError:
        return
    if _migrate_failed["sig"] == sig:
        return
    try:
        legacy = _read_path(MINDMAP_FILE)
        main_path = _new_path(MAIN_ID)
        if os.path.exists(main_path):
            try:
                current = _read_path(main_path)
            except ValueError:
                current = None
            if current != legacy:
                if _count_unlocked() >= MINDMAP_MAX_MAPS:
                    raise MindMapLimit("导图数量已满，旧文件暂不迁移")
                copy = dict(legacy, revision=0, title=(legacy["title"][:MINDMAP_MAX_TITLE - 7] + "（旧版文件）"))
                _write_path(_new_path(_new_id_unlocked()), _normalize_map(copy))
        else:
            _write_path(main_path, legacy)
        _backup_legacy_unlocked()
        _migrate_failed["sig"] = None
    except Exception as exc:
        _migrate_failed["sig"] = sig
        print("[mindmap] 旧导图迁移没完成，继续使用 data/mindmap.json：%s" % (str(exc)[:200],), flush=True)


def _lock(exclusive=False):
    """所有导图共用的文件锁。旧 data/mindmap.json 还在时先在排他锁里迁移（迁移失败的同一份旧文件不再重试）。"""
    os.makedirs(MINDMAP_DIR, exist_ok=True)
    lock = open(MINDMAP_LOCK, "a", encoding="utf-8")
    os.chmod(MINDMAP_LOCK, 0o600)
    try:
        if os.path.exists(MINDMAP_FILE):
            fcntl.flock(lock, fcntl.LOCK_EX)
            _migrate_unlocked()
        fcntl.flock(lock, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
    except BaseException:
        lock.close()
        raise
    return lock


def _read_unlocked(map_id=MAIN_ID):
    valid_map_id(map_id)
    try:
        return _read_path(_path(map_id))
    except FileNotFoundError:
        if map_id == MAIN_ID:
            return _default_map()
        raise MindMapNotFound("没有这张导图（可能已删除）")


def _write_unlocked(data, map_id=MAIN_ID):
    _write_path(_path(map_id), data)


def mindmap_load(map_id=MAIN_ID):
    lock = _lock()
    try:
        return deepcopy(_read_unlocked(map_id))
    finally:
        lock.close()


def mindmap_exists(map_id):
    lock = _lock()
    try:
        return map_id == MAIN_ID or _exists(valid_map_id(map_id))
    finally:
        lock.close()


def mindmap_save(payload, map_id=MAIN_ID):
    if not isinstance(payload, dict):
        raise ValueError("导图内容格式不正确")
    lock = _lock(exclusive=True)
    try:
        current = _read_unlocked(map_id)
        incoming = _normalize_map(payload)
        if incoming["revision"] != current["revision"]:
            raise MindMapConflict(deepcopy(current))
        incoming["revision"] = current["revision"] + 1
        _write_unlocked(incoming, map_id)
        return deepcopy(incoming)
    finally:
        lock.close()


def _summary_of(map_id, path):
    st = os.stat(path)
    key = (path, st.st_mtime_ns, st.st_size, st.st_ino)
    hit = _summary_cache.get(path)
    if hit and hit[0] == key:
        return dict(hit[1])
    m = _read_path(path)
    row = {"id": map_id, "title": m["title"], "revision": m["revision"], "nodes": len(m["nodes"]),
           "edges": len(m["edges"]), "updated": int(st.st_mtime)}
    if len(_summary_cache) > 2 * (MINDMAP_MAX_MAPS + MINDMAP_MAX_TRASH):
        _summary_cache.clear()
    _summary_cache[path] = (key, row)
    return dict(row)


def mindmap_list(include_virtual_main=True):
    """全部导图的摘要（标题、节点数、连线数、revision、更新时间），按更新时间新的在前。
    文件坏了的也列出来（broken=True），方便用户看到。main 没有文件时：其他导图都没有才列一张空白 main（virtual=True）。"""
    lock = _lock()
    try:
        try:
            names = sorted(os.listdir(maps_dir()))
        except FileNotFoundError:
            names = []
        ids = [n[:-5] for n in names if n.endswith(".json") and _MAP_ID_RE.fullmatch(n[:-5])]
        if MAIN_ID not in ids and _exists(MAIN_ID):
            ids.append(MAIN_ID)
        rows = []
        for mid in ids:
            path = _path(mid)
            try:
                rows.append(_summary_of(mid, path))
            except FileNotFoundError:
                continue
            except (ValueError, OSError):
                rows.append({"id": mid, "title": "（导图文件损坏，无法读取）", "revision": 0, "nodes": 0, "edges": 0,
                             "updated": 0, "broken": True})
        rows.sort(key=lambda r: (-r["updated"], r["id"]))
        if not rows and include_virtual_main:
            rows.append({"id": MAIN_ID, "title": _DEFAULT_TITLE, "revision": 0, "nodes": 0, "edges": 0,
                         "updated": 0, "virtual": True})
        return rows
    finally:
        lock.close()


def _clean_title(title):
    if title is None or (isinstance(title, str) and not title.strip()):
        return _DEFAULT_TITLE
    return _valid_text(title, "导图名称", MINDMAP_MAX_TITLE)


def mindmap_create(title=None, copy_from=None, content=None):
    """新建一张导图：空白、复制某张（copy_from=id）或给定 content（nodes/edges）。返回 (id, map)。"""
    if copy_from is not None and content is not None:
        raise ValueError("新建导图参数不正确")
    lock = _lock(exclusive=True)
    try:
        if _count_unlocked() >= MINDMAP_MAX_MAPS:
            raise MindMapLimit("导图已有 %d 张（上限），请先删除不用的导图再新建" % MINDMAP_MAX_MAPS)
        if copy_from is not None:
            src = _read_unlocked(valid_map_id(copy_from))
            if title is None or (isinstance(title, str) and not title.strip()):
                title = src["title"][:MINDMAP_MAX_TITLE - 3] + " 副本"
            data = {"schema_version": 1, "revision": 0, "title": _clean_title(title),
                    "nodes": src["nodes"], "edges": src["edges"]}
        else:
            content = content or {}
            data = {"schema_version": 1, "revision": 0, "title": _clean_title(title),
                    "nodes": content.get("nodes") or [], "edges": content.get("edges") or []}
        data = _normalize_map(data)
        mid = _new_id_unlocked()
        _write_path(_new_path(mid), data)
        return mid, deepcopy(data)
    finally:
        lock.close()


def mindmap_rename(map_id, title, revision=None):
    """改名（revision 可选：给了就做乐观锁检查）。改名也是一次写入，revision +1。"""
    valid_map_id(map_id)
    if revision is not None and (type(revision) is not int or revision < 0):
        raise ValueError("导图版本号格式不正确")
    title = _valid_text(title, "导图名称", MINDMAP_MAX_TITLE)
    lock = _lock(exclusive=True)
    try:
        current = _read_unlocked(map_id)
        if revision is not None and revision != current["revision"]:
            raise MindMapConflict(deepcopy(current))
        updated = dict(current, title=title, revision=current["revision"] + 1)
        _write_unlocked(updated, map_id)
        return deepcopy(updated)
    finally:
        lock.close()


def _trash_entries_unlocked():
    try:
        names = os.listdir(trash_dir())
    except FileNotFoundError:
        return []
    out = []
    for n in names:
        if not n.endswith(".json"):
            continue
        m = _TRASH_ID_RE.fullmatch(n[:-5])
        if m:
            out.append((n[:-5], m.group(1), int(m.group(2))))
    return out


def mindmap_delete(map_id, expect_revision=None):
    """移到「最近删除」（不真删）。返回 {trash_id, id, title}。
    expect_revision（2026-12-02，可选，撤销 Agent 新建的导图用）：给了就在同一把锁里先核对版本号，不一致抛 MindMapConflict。"""
    valid_map_id(map_id)
    lock = _lock(exclusive=True)
    try:
        path = _path(map_id)
        if not os.path.exists(path):
            raise MindMapNotFound("没有这张导图（可能已删除）" if map_id != MAIN_ID else "这张导图还没有保存过内容，不用删除")
        try:
            data = _read_path(path)
            title = data["title"]
        except ValueError:
            data, title = None, "（损坏的导图）"
        if expect_revision is not None and (data is None or data["revision"] != expect_revision):
            raise MindMapConflict(deepcopy(data) if data else None)
        if len(_trash_entries_unlocked()) >= MINDMAP_MAX_TRASH:
            raise MindMapLimit("「最近删除」已满（%d 张），请先彻底删除一些" % MINDMAP_MAX_TRASH)
        os.makedirs(trash_dir(), exist_ok=True)
        stamp = int(time.time() * 1000)
        while os.path.exists(os.path.join(trash_dir(), "%s@%d.json" % (map_id, stamp))):
            stamp += 1
        trash_id = "%s@%d" % (map_id, stamp)
        target = os.path.join(trash_dir(), trash_id + ".json")
        os.rename(path, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        _fsync_dir(trash_dir())
        _fsync_dir(os.path.dirname(path))
        return {"trash_id": trash_id, "id": map_id, "title": title}
    finally:
        lock.close()


def mindmap_trash_list():
    lock = _lock()
    try:
        rows = []
        for trash_id, mid, stamp in _trash_entries_unlocked():
            path = os.path.join(trash_dir(), trash_id + ".json")
            try:
                row = _summary_of(mid, path)
            except FileNotFoundError:
                continue
            except (ValueError, OSError):
                row = {"id": mid, "title": "（导图文件损坏，无法读取）", "revision": 0, "nodes": 0, "edges": 0,
                       "broken": True}
            row.pop("updated", None)
            row.update(trash_id=trash_id, deleted_at=stamp // 1000)
            rows.append(row)
        rows.sort(key=lambda r: -r["deleted_at"])
        return rows
    finally:
        lock.close()


def _trash_path(trash_id):
    if not isinstance(trash_id, str) or not _TRASH_ID_RE.fullmatch(trash_id):
        raise ValueError("回收项编号无效")
    return os.path.join(trash_dir(), trash_id + ".json")


def mindmap_restore(trash_id):
    """从「最近删除」恢复。原 id 已被占用（比如删掉 main 后又新建了内容）就换一个新 id。返回 (id, map)。"""
    path = _trash_path(trash_id)
    mid = _TRASH_ID_RE.fullmatch(trash_id).group(1)
    lock = _lock(exclusive=True)
    try:
        if not os.path.exists(path):
            raise MindMapNotFound("「最近删除」里没有这张导图")
        data = _read_path(path)
        if _count_unlocked() >= MINDMAP_MAX_MAPS:
            raise MindMapLimit("导图已有 %d 张（上限），请先删除不用的导图再恢复" % MINDMAP_MAX_MAPS)
        if _exists(mid):
            mid = _new_id_unlocked()
        target = _new_path(mid)
        os.makedirs(maps_dir(), exist_ok=True)
        os.rename(path, target)
        try:
            os.utime(target, None)
        except OSError:
            pass
        _fsync_dir(maps_dir())
        _fsync_dir(trash_dir())
        return mid, deepcopy(data)
    finally:
        lock.close()


def mindmap_purge(trash_id):
    """彻底删除「最近删除」里的一张（真删，不能恢复）。返回原导图 id。"""
    path = _trash_path(trash_id)
    lock = _lock(exclusive=True)
    try:
        try:
            os.remove(path)
        except FileNotFoundError:
            raise MindMapNotFound("「最近删除」里没有这张导图")
        _fsync_dir(trash_dir())
        _summary_cache.pop(path, None)
        return _TRASH_ID_RE.fullmatch(trash_id).group(1)
    finally:
        lock.close()
