"""工作台日历待办：带日期的事项进入日历，未设日期的事项保留在未安排列表。"""
import fcntl
import json
import os
import re
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from wbcore.config import STATE_DIR
from wbcore.util import bj_now  # noqa: F401  保留兼容（2026-12-06 起内部用 user_now）
from wbcore.util import user_now, user_tz_display, user_tzinfo
from wbcore.util import fingerprint as _fp

TODOS_FILE = os.path.join(STATE_DIR, "todos.json")
TODOS_LOCK = os.path.join(STATE_DIR, "todos.lock")
MAX_TODOS = 5000
TITLE_LIMIT = 300
_BEIJING = timezone(timedelta(hours=8))   # 旧常量保留；2026-12-06 起日期 / 提醒按用户设备时区（util.user_tzinfo()）
_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
_MONTH_RE = re.compile(r"(\d{4})-(\d{2})\Z")
_TIME_RE = re.compile(r"\d{2}:\d{2}\Z")
_REMINDER_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}\Z")
_PRIORITIES = {"low", "normal", "high"}
_ANALYSIS_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
# 2026-11-28：Agent 建的待办带 created_by="agent:<Agent id>"；联动规则建的 "rule:<规则 id>"；第一方包建的 "pack:<包 id>"；
# 没有这个字段的（含全部旧数据）= 用户建的
_CREATED_BY_RE = re.compile(r"(?:agent|rule|pack):[A-Za-z0-9_.-]{1,64}\Z")
AGENT_CREATE_PER_DAY = 30


def _file_lock(exclusive=False):
    directory = os.path.dirname(TODOS_LOCK) or STATE_DIR
    os.makedirs(directory, exist_ok=True)
    fd = os.open(TODOS_LOCK, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        lock = os.fdopen(fd, "r+", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise
    try:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
    except Exception:
        lock.close()
        raise
    return lock


def _date_value(value, field):
    value = str(value or "").strip()
    if not value:
        return ""
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("日期格式不正确，请使用 YYYY-MM-DD")
    if parsed.isoformat() != value or not 1901 <= parsed.year <= 2099:
        raise ValueError("日期需为 1901-01-01 至 2099-12-31")
    return value


def _time_value(value):
    value = str(value or "").strip()
    if not value:
        return ""
    if not _TIME_RE.fullmatch(value):
        raise ValueError("时间格式不正确，请使用 HH:MM")
    try:
        parsed = datetime.strptime(value, "%H:%M")
    except ValueError:
        raise ValueError("时间需为 00:00 至 23:59")
    if parsed.strftime("%H:%M") != value:
        raise ValueError("时间格式不正确，请使用 HH:MM")
    return value


def _reminder_value(value):
    value = str(value or "").strip()
    if not value:
        return ""
    if not _REMINDER_RE.fullmatch(value):
        raise ValueError("提醒时间格式不正确")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        raise ValueError("提醒时间无效")
    if parsed.strftime("%Y-%m-%dT%H:%M") != value or not 1901 <= parsed.year <= 2099:
        raise ValueError("提醒时间无效")
    return value


def _priority_value(value):
    value = str(value or "normal").strip().lower()
    if value not in _PRIORITIES:
        raise ValueError("优先级无效")
    return value


def _read_unlocked():
    try:
        with open(TODOS_FILE, encoding="utf-8") as f:
            rows = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("待办文件无法读取；原文件已保留") from exc
    if not isinstance(rows, list) or len(rows) > MAX_TODOS:
        raise ValueError("待办文件格式不正确")
    out = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("待办文件格式不正确")
        rid = str(row.get("id") or "")
        if not _ID_RE.fullmatch(rid):
            raise ValueError("待办编号无效")
        title = row.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > TITLE_LIMIT:
            raise ValueError("待办标题格式不正确")
        due_date = _date_value(row.get("due_date"), "due_date")
        due_time = _time_value(row.get("due_time"))
        if due_time and not due_date:
            raise ValueError("未设置日期时不能单独设置到期时间")
        reminder_at = _reminder_value(row.get("reminder_at"))
        priority = _priority_value(row.get("priority", "normal"))
        done = row.get("done")
        if not isinstance(done, bool):
            raise ValueError("待办完成状态格式不正确")
        try:
            created_at = int(row.get("created_at"))
            updated_at = int(row.get("updated_at"))
            reminder_sent_at = int(row.get("reminder_sent_at") or 0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("待办时间格式不正确") from exc
        if min(created_at, updated_at, reminder_sent_at) < 0:
            raise ValueError("待办时间格式不正确")
        item = {
            "id": rid, "title": title.strip(), "due_date": due_date, "due_time": due_time,
            "reminder_at": reminder_at, "priority": priority, "done": done, "created_at": created_at,
            "updated_at": updated_at, "reminder_sent_at": reminder_sent_at,
        }
        by = row.get("created_by")
        if isinstance(by, str) and _CREATED_BY_RE.fullmatch(by):   # 形状不对的来源标记忽略，按用户建的算
            item["created_by"] = by
        out.append(item)
    return out


def _write_unlocked(rows):
    directory = os.path.dirname(TODOS_FILE) or BASE
    os.makedirs(directory, exist_ok=True)
    tmp = TODOS_FILE + ".tmp"
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            tmp_file = os.fdopen(fd, "w", encoding="utf-8")
        except Exception:
            os.close(fd)
            raise
        with tmp_file as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(rows, f, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, TODOS_FILE)
        os.chmod(TODOS_FILE, 0o600)
        try:
            fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def todos_load():
    lock = _file_lock()
    try:
        return _read_unlocked()
    finally:
        lock.close()


def _payload_values(payload):
    if not isinstance(payload, dict):
        raise ValueError("待办内容格式不正确")
    title = payload.get("title")
    if not isinstance(title, str):
        raise ValueError("待办内容必填")
    title = title.strip()
    if not title:
        raise ValueError("待办内容必填")
    if len(title) > TITLE_LIMIT:
        raise ValueError("待办内容不能超过 300 个字")
    due_date = _date_value(payload.get("due_date"), "due_date")
    due_time = _time_value(payload.get("due_time"))
    if due_time and not due_date:
        raise ValueError("设置到期时间前，请先选日期")
    reminder_at = _reminder_value(payload.get("reminder_at"))
    priority = _priority_value(payload.get("priority", "normal"))
    rid = str(payload.get("id") or "").strip()
    if rid and not _ID_RE.fullmatch(rid):
        raise ValueError("待办编号无效")
    return {"id": rid, "title": title, "due_date": due_date, "due_time": due_time,
            "reminder_at": reminder_at, "priority": priority}


def todo_save(payload):
    values = _payload_values(payload)
    lock = _file_lock(exclusive=True)
    try:
        rows = _read_unlocked()
        now = int(time.time())
        if values["id"]:
            index = next((i for i, row in enumerate(rows) if row["id"] == values["id"]), None)
            if index is None:
                return None
            old = rows[index]
            schedule_changed = old["reminder_at"] != values["reminder_at"]
            if "priority" not in payload:
                values["priority"] = old["priority"]
            values.update({
                "done": old["done"], "created_at": old["created_at"], "updated_at": now,
                "reminder_sent_at": 0 if schedule_changed else old["reminder_sent_at"],
            })
            if old.get("created_by"):   # 用户改 Agent 建的待办：来源标记保留
                values["created_by"] = old["created_by"]
            rows[index] = values
        else:
            if len(rows) >= MAX_TODOS:
                raise ValueError("待办最多保存 5000 条，请先整理已完成事项")
            values.update({
                "id": uuid.uuid4().hex, "done": False, "created_at": now,
                "updated_at": now, "reminder_sent_at": 0,
            })
            rows.insert(0, values)
        _write_unlocked(rows)
        return dict(values)
    finally:
        lock.close()


def todo_save_many(payloads):
    """一次性新增一批已由用户确认的建议；校验或写盘失败时不产生部分待办。"""
    if not isinstance(payloads, list) or not 1 <= len(payloads) <= 8:
        raise ValueError("请至少选择 1 条、最多 8 条建议")
    values = []
    for payload in payloads:
        item = _payload_values(payload)
        if item["id"]:
            raise ValueError("分析建议只能新增，不能覆盖已有待办")
        item.pop("id")
        values.append(item)
    lock = _file_lock(exclusive=True)
    try:
        rows = _read_unlocked()
        if len(rows) + len(values) > MAX_TODOS:
            raise ValueError("待办最多保存 5000 条，请先整理已完成事项")
        now = int(time.time())
        created = []
        for item in values:
            item.update({"id": uuid.uuid4().hex, "done": False, "created_at": now,
                         "updated_at": now, "reminder_sent_at": 0})
            created.append(dict(item))
        rows[0:0] = created
        _write_unlocked(rows)
        return created
    finally:
        lock.close()


def _agent_by(aid):
    """Agent 编号或完整来源（agent:/rule:/pack:…）-> created_by。"""
    aid = str(aid or "")
    by = aid if re.match(r"(?:agent|rule|pack):", aid) else "agent:" + aid
    if not _CREATED_BY_RE.fullmatch(by):
        raise ValueError("来源编号无效")
    return by


def _today_start_ts(now=None):
    cur = _user_datetime(now)
    return int(cur.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=user_tzinfo()).timestamp())


def agent_created_today(aid, rows=None, now=None):
    by = _agent_by(aid)
    rows = todos_load() if rows is None else rows
    start = _today_start_ts(now)
    return sum(1 for r in rows if r.get("created_by") == by and r["created_at"] >= start)


def todo_agent_create(aid, payload, now=None, limit=AGENT_CREATE_PER_DAY):
    """Agent（或联动规则 rule:<id>、第一方包 pack:<id>）新建一条待办（能力 todos.create）。校验同用户新建；标 created_by；
    每个来源每天（用户设备时区的自然日）最多 limit 条，计数和写入在同一把锁里。超额抛 OverflowError。"""
    by = _agent_by(aid)
    if not isinstance(payload, dict):
        raise ValueError("参数要是对象")
    values = _payload_values({k: payload.get(k, "") for k in ("title", "due_date", "due_time", "reminder_at", "priority")})
    values.pop("id")
    lock = _file_lock(exclusive=True)
    try:
        rows = _read_unlocked()
        if agent_created_today(aid, rows, now) >= limit:
            raise OverflowError("今天已经建了 %d 条待办（每个来源每天最多 %d 条）" % (limit, limit))
        if len(rows) >= MAX_TODOS:
            raise ValueError("待办最多保存 5000 条，请先整理已完成事项")
        ts = int(time.time())
        values.update({"id": uuid.uuid4().hex, "done": False, "created_at": ts, "updated_at": ts,
                       "reminder_sent_at": 0, "created_by": by})
        rows.insert(0, values)
        _write_unlocked(rows)
        return dict(values)
    finally:
        lock.close()


AGENT_UPDATE_FIELDS = ("title", "due_date", "due_time", "reminder_at", "priority", "done")


def todo_agent_update(aid, payload, before=None):
    """Agent 改待办（Agent 工具 todos.update）：只能改 created_by 是自己的；只改传了的字段，其余保留。
    -> 改后的待办；没有这条返回 None；不是它建的抛 PermissionError。
    before（2026-12-02，可选 dict）：在同一把锁里把改之前的那条复制进去（撤销留底用）。"""
    by = _agent_by(aid)
    if not isinstance(payload, dict):
        raise ValueError("参数要是对象")
    rid = str(payload.get("id") or "").strip()
    if not _ID_RE.fullmatch(rid):
        raise ValueError("id 要是待办编号（32 位十六进制，用 todos.list 查）")
    fields = [k for k in AGENT_UPDATE_FIELDS if k in payload]
    if not fields:
        raise ValueError("没有要改的字段（可改：%s）" % "、".join(AGENT_UPDATE_FIELDS))
    if "done" in fields and not isinstance(payload["done"], bool):
        raise ValueError("done 必须是 true 或 false")
    lock = _file_lock(exclusive=True)
    try:
        rows = _read_unlocked()
        index = next((i for i, row in enumerate(rows) if row["id"] == rid), None)
        if index is None:
            return None
        old = rows[index]
        if old.get("created_by") != by:
            raise PermissionError("这条待办不是你建的，不能改（只能改自己用 todos.create 建的）")
        if isinstance(before, dict):
            before.update(old)
        merged = {k: old[k] for k in ("title", "due_date", "due_time", "reminder_at", "priority")}
        merged.update({k: payload[k] for k in fields if k != "done"})
        values = _payload_values(merged)
        values.pop("id")
        new = dict(old)
        new.update(values)
        if "done" in fields:
            new["done"] = payload["done"]
        if new != old:
            new["updated_at"] = int(time.time())
            if new["reminder_at"] != old["reminder_at"]:
                new["reminder_sent_at"] = 0
            rows[index] = new
            _write_unlocked(rows)
    finally:
        lock.close()
    if new["done"] and not old["done"]:
        _emit_completed(new)
    return dict(new)


# ---- 撤销 Agent / 联动建、改的待办（2026-12-02，wbcore/journal.py 的撤销钩子用）----
UNDO_FIELDS = ("title", "due_date", "due_time", "reminder_at", "priority", "done")


def undo_fp(row):
    """待办「用户看得见的内容」的指纹：撤销前比对它，判断 Agent 写完以后有没有人改过（提醒发没发不算改）。"""
    return _fp({k: row.get(k) for k in UNDO_FIELDS})


def todo_undo_create(rid, fp):
    """删掉 Agent 建的那条（还是建的时候的样子才删）。-> 删掉的那条。
    没有了 LookupError（410）；之后被改过 ValueError（409）。和别的写待办共用一把锁。"""
    lock = _file_lock(exclusive=True)
    try:
        rows = _read_unlocked()
        row = next((r for r in rows if r["id"] == rid), None)
        if row is None:
            raise LookupError("这条待办已经不在了（可能你已经删了）")
        if undo_fp(row) != fp:
            raise ValueError("这条待办你之后又改过，没有删；不要的话在日历里自己删")
        _write_unlocked([r for r in rows if r["id"] != rid])
        return dict(row)
    finally:
        lock.close()


def todo_undo_update(rid, fp, before):
    """把 Agent 改过的那条恢复成改之前（before 是留底）。-> 恢复后的待办。错误同 todo_undo_create。"""
    if not isinstance(before, dict):
        raise LookupError("留底找不到了，撤销不了")
    lock = _file_lock(exclusive=True)
    try:
        rows = _read_unlocked()
        index = next((i for i, r in enumerate(rows) if r["id"] == rid), None)
        if index is None:
            raise LookupError("这条待办已经不在了（可能你已经删了）")
        cur = rows[index]
        if undo_fp(cur) != fp:
            raise ValueError("这条待办你之后又改过，没有覆盖；需要的话在日历里自己改")
        values = _payload_values({k: before.get(k, "") for k in ("title", "due_date", "due_time", "reminder_at", "priority")})
        values.pop("id")
        new = dict(cur)
        new.update(values)
        new["done"] = before.get("done") is True
        new["updated_at"] = int(time.time())
        if new["reminder_at"] != cur["reminder_at"]:   # 提醒改回原来的：「发没发过」也回到原来的
            try:
                new["reminder_sent_at"] = max(0, int(before.get("reminder_sent_at") or 0)) \
                    if new["reminder_at"] == before.get("reminder_at") else 0
            except (TypeError, ValueError):
                new["reminder_sent_at"] = 0
        rows[index] = new
        _write_unlocked(rows)
        return dict(new)
    finally:
        lock.close()


def todo_analysis_calendar_context(today=None, days=180, limit=160):
    """为 Agent 提供有限范围内、未完成的日历待办；返回的内容只用于建议，不会写入。"""
    start = date.fromisoformat(_date_value(today or user_now().date().isoformat(), "today"))
    end = start + timedelta(days=max(1, min(365, int(days))))
    rows = [row for row in todos_load() if not row["done"] and row["due_date"]
            and (start - timedelta(days=30)).isoformat() <= row["due_date"] <= end.isoformat()]
    rows.sort(key=_sort_key)
    clipped = len(rows) > max(1, int(limit))
    items = [{"id": row["id"], "title": row["title"][:120], "due_date": row["due_date"],
              "due_time": row["due_time"]} for row in rows[:max(1, int(limit))]]
    return {"from": (start - timedelta(days=30)).isoformat(), "through": end.isoformat(),
            "items": items, "truncated": clipped}


def _analysis_json(text):
    if not isinstance(text, str) or len(text) > 30000:
        raise ValueError("Agent 分析结果格式不正确")
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, count=1, flags=re.I)
        text = re.sub(r"\s*```\s*$", "", text, count=1)
    start = text.find("{")
    if start < 0:
        raise ValueError("Agent 没有返回可读取的建议")
    try:
        obj, _end = json.JSONDecoder().raw_decode(text[start:])
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError("Agent 分析结果格式不正确") from exc
    if not isinstance(obj, dict):
        raise ValueError("Agent 分析结果格式不正确")
    return obj


def todo_analysis_parse(text, analysis_id, calendar_items):
    """校验 Agent JSON；只接受格式受限的建议，并把冲突引用限制在给定日历项目内。"""
    if not _ANALYSIS_ID_RE.fullmatch(str(analysis_id or "")):
        raise ValueError("分析编号无效")
    obj = _analysis_json(text)
    if obj.get("analysis_id") != analysis_id:
        raise ValueError("Agent 返回的分析编号不匹配")
    summary = obj.get("summary", "")
    if not isinstance(summary, str):
        raise ValueError("Agent 分析摘要格式不正确")
    summary = summary.strip()[:1000]
    raw_items = obj.get("suggestions")
    if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= 8:
        raise ValueError("Agent 建议需为 1 至 8 条待办")
    known = {str(item.get("id")): item for item in calendar_items
             if isinstance(item, dict) and item.get("id")}
    suggestions = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise ValueError("Agent 建议格式不正确")
        values = _payload_values({key: raw.get(key, "") for key in
                                  ("title", "due_date", "due_time", "reminder_at", "priority")})
        reason = raw.get("reason", "")
        if not isinstance(reason, str):
            raise ValueError("Agent 建议说明格式不正确")
        item = {key: values[key] for key in ("title", "due_date", "due_time", "reminder_at", "priority")}
        item["reason"] = reason.strip()[:500]
        item["conflicts"] = []
        item["same_day"] = []
        if item["due_date"]:
            for existing in calendar_items:
                if existing.get("due_date") != item["due_date"]:
                    continue
                ref = {"id": existing["id"], "title": existing["title"],
                       "due_date": existing["due_date"], "due_time": existing.get("due_time", "")}
                item["same_day"].append(ref)
                if item["due_time"] and item["due_time"] == existing.get("due_time"):
                    item["conflicts"].append({**ref, "reason": "与现有待办的到期时间相同"})
        cited = raw.get("calendar_conflicts", [])
        if not isinstance(cited, list):
            raise ValueError("Agent 冲突列表格式不正确")
        for citation in cited[:20]:
            if not isinstance(citation, dict):
                continue
            existing = known.get(str(citation.get("todo_id") or ""))
            if not existing or existing.get("due_date") != item["due_date"]:
                continue
            if any(conflict["id"] == existing["id"] for conflict in item["conflicts"]):
                continue
            reason = citation.get("reason", "")
            if not isinstance(reason, str):
                continue
            item["conflicts"].append({"id": existing["id"], "title": existing["title"],
                                      "due_date": existing["due_date"], "due_time": existing.get("due_time", ""),
                                      "reason": reason.strip()[:240] or "Agent 提示同日可能冲突，请人工确认"})
        suggestions.append(item)
    return {"analysis_id": analysis_id, "summary": summary, "suggestions": suggestions}


def todo_set_done(rid, done):
    rid = str(rid or "").strip()
    if not _ID_RE.fullmatch(rid):
        raise ValueError("待办编号无效")
    if not isinstance(done, bool):
        raise ValueError("完成状态必须是 true 或 false")
    lock = _file_lock(exclusive=True)
    try:
        rows = _read_unlocked()
        row = next((item for item in rows if item["id"] == rid), None)
        if row is None:
            return None
        changed = row["done"] != done
        if changed:
            row["done"] = done
            row["updated_at"] = int(time.time())
            _write_unlocked(rows)
    finally:
        lock.close()
    if changed and done:
        _emit_completed(row)
    return dict(row)


def todo_delete(rid):
    rid = str(rid or "").strip()
    if not _ID_RE.fullmatch(rid):
        raise ValueError("待办编号无效")
    lock = _file_lock(exclusive=True)
    try:
        rows = _read_unlocked()
        kept = [row for row in rows if row["id"] != rid]
        if len(kept) == len(rows):
            return False
        _write_unlocked(kept)
        return True
    finally:
        lock.close()


def _sort_key(row):
    return (row["done"], row["due_date"] or "9999-12-31", row["due_time"] or "00:00",
            row["created_at"], row["id"])


def todos_query(month=""):
    month = str(month or "").strip()
    if month:
        match = _MONTH_RE.fullmatch(month)
        if not match or not 1901 <= int(match.group(1)) <= 2099 or not 1 <= int(match.group(2)) <= 12:
            raise ValueError("月份格式应为 1901-01 至 2099-12")
    rows = todos_load()
    planned = [row for row in rows if row["due_date"] and (not month or row["due_date"].startswith(month))]
    unplanned = [row for row in rows if not row["due_date"]]
    return {"todos": sorted(planned, key=_sort_key), "unplanned": sorted(unplanned, key=_sort_key), "month": month}


def _user_datetime(value):
    """「现在」→ 用户设备时区的 naive datetime（2026-12-06 前是北京时间）。naive 的按用户时区理解。"""
    if value is None:
        value = user_now()
    if not isinstance(value, datetime):
        raise ValueError("当前时间格式不正确")
    if value.tzinfo is not None:
        value = value.astimezone(user_tzinfo()).replace(tzinfo=None)
    return value


_beijing_datetime = _user_datetime   # 旧名字留着


def dispatch_todo_reminders(notify_fn, now=None):
    """派发已到点但尚未成功投递的提醒；同一提醒带稳定 key，可在重启后安全重试。"""
    current = _user_datetime(now)
    lock = _file_lock(exclusive=True)
    try:
        rows = _read_unlocked()
        changed = False
        sent = 0
        for row in rows:
            if row["done"] or not row["reminder_at"] or row["reminder_sent_at"]:
                continue
            reminder = datetime.strptime(row["reminder_at"], "%Y-%m-%dT%H:%M")
            if reminder > current:
                continue
            due = ""
            if row["due_date"]:
                due = "\n到期：" + row["due_date"] + (" " + row["due_time"] if row["due_time"] else "（全天）")
            reminder_text = reminder.strftime("%Y-%m-%d %H:%M") + "（%s）" % user_tz_display()
            text = "⏰ 日历待办提醒\n" + row["title"] + "\n提醒时间：" + reminder_text + due
            key = "todo-reminder:%s:%s" % (row["id"], row["reminder_at"])
            try:
                delivered = bool(notify_fn(text, key))
            except Exception as exc:
                print("[todos] 提醒投递失败：%r" % exc, flush=True)
                delivered = False
            if delivered:
                stamp = current.replace(tzinfo=user_tzinfo()).timestamp()
                row["reminder_sent_at"] = max(1, int(stamp))
                changed = True
                sent += 1
        if changed:
            _write_unlocked(rows)
        return sent
    finally:
        lock.close()


# ---- 事件 todos.completed（2026-11-28，联动第二期）：待办从未完成变成完成时发（锁外发，emit 不阻塞不抛异常）----
def _emit_completed(row):
    _events.emit("core", "todos.completed",
                 {"id": row["id"], "title": row["title"][:300], "due_date": row["due_date"], "priority": row["priority"],
                  "created_by": row.get("created_by") or "user"},
                 dedupe_key=row["id"])


from wbcore.plugins import events as _events  # noqa: E402
_events.declare("todos.completed", desc="日历待办被勾成完成", label="待办完成",
                schema={"id": {"type": "string", "max": 32, "desc": "待办 id"},
                        "title": {"type": "string", "max": 300, "desc": "待办内容"},
                        "due_date": {"type": "string", "max": 10, "desc": "到期日 YYYY-MM-DD（可能为空）"},
                        "priority": {"type": "string", "max": 10, "desc": "low / normal / high"},
                        "created_by": {"type": "string", "max": 80, "desc": "user / agent:<id> / rule:<id> / pack:<id>"}},
                sample={"id": "0" * 32, "title": "给华东客户回电话", "due_date": "2026-12-01", "priority": "normal",
                        "created_by": "user"})
