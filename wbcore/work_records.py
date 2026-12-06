"""工作记录。

从 app.py 拆出的内核模块。
"""
import fcntl
import base64, uuid, queue
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math
from datetime import date, datetime, timedelta, timezone

from wbcore.config import STATE_DIR


WORK_RECORDS_FILE = os.path.join(STATE_DIR, "work_records.json")
WORK_RECORDS_LOCK = os.path.join(STATE_DIR, "work_records.lock")
WORK_RECORD_CATEGORIES = ("客户跟进", "报价/订单", "采购/供应商", "生产/交付", "售后服务", "内部事务", "其他")


def _work_records_file_lock(exclusive=False):
    lock = open(WORK_RECORDS_LOCK, "a")
    os.chmod(WORK_RECORDS_LOCK, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
    return lock


def _work_record_date(value, field, required=False):
    value = str(value or "").strip()
    if not value:
        if required:
            raise ValueError("工作日期必填" if field == "work_date" else "日期格式不正确")
        return ""
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("日期格式不正确，请使用 YYYY-MM-DD")
    if parsed.isoformat() != value:
        raise ValueError("日期格式不正确，请使用 YYYY-MM-DD")
    return value


def _work_records_read_unlocked():
    try:
        with open(WORK_RECORDS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError):
        raise ValueError("工作记录文件无法读取")
    if not isinstance(data, list):
        raise ValueError("工作记录文件格式不正确")
    out = []
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("工作记录文件格式不正确")
        rid = str(item.get("id") or "")
        if not re.fullmatch(r"[0-9a-f]{32}", rid):
            raise ValueError("工作记录编号无效")
        work_date = _work_record_date(item.get("work_date"), "work_date", True)
        reminder_date = _work_record_date(item.get("reminder_date"), "reminder_date")
        try:
            created_at = int(item.get("created_at") or 0)
            updated_at = int(item.get("updated_at") or created_at)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("工作记录时间格式不正确")
        out.append({
            "id": rid, "work_date": work_date,
            "customer_project": str(item.get("customer_project") or "")[:120],
            "category": str(item.get("category") or "其他")[:40],
            "content": str(item.get("content") or "")[:8000],
            "result": str(item.get("result") or "")[:3000],
            "next_step": str(item.get("next_step") or "")[:3000],
            "reminder_date": reminder_date,
            "created_at": created_at, "updated_at": updated_at,
        })
    return out


def work_records_load():
    lock = _work_records_file_lock()
    try:
        return _work_records_read_unlocked()
    finally:
        lock.close()


def _work_records_write_unlocked(records):
    directory = os.path.dirname(WORK_RECORDS_FILE) or BASE
    os.makedirs(directory, exist_ok=True)
    tmp = WORK_RECORDS_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            os.chmod(tmp, 0o600)
            json.dump(records, f, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, WORK_RECORDS_FILE)
        os.chmod(WORK_RECORDS_FILE, 0o600)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def _work_record_payload(payload):
    if not isinstance(payload, dict):
        raise ValueError("记录内容格式不正确")
    fields = (("customer_project", 120), ("category", 40), ("content", 8000),
              ("result", 3000), ("next_step", 3000))
    values = {}
    for key, limit in fields:
        value = str(payload.get(key) or "").strip()
        if len(value) > limit:
            raise ValueError("字段内容过长")
        values[key] = value
    values["work_date"] = _work_record_date(payload.get("work_date"), "work_date", True)
    values["reminder_date"] = _work_record_date(payload.get("reminder_date"), "reminder_date")
    if not values["content"]:
        raise ValueError("工作内容必填")
    values["category"] = values["category"] or "其他"
    rid = str(payload.get("id") or "").strip()
    if rid and not re.fullmatch(r"[0-9a-f]{32}", rid):
        raise ValueError("工作记录编号无效")
    values["id"] = rid
    return values


def work_records_save(payload):
    values = _work_record_payload(payload)
    lock = _work_records_file_lock(exclusive=True)
    try:
        records = _work_records_read_unlocked()
        now = int(time.time())
        if values["id"]:
            index = next((i for i, item in enumerate(records) if item["id"] == values["id"]), None)
            if index is None:
                return None
            values["created_at"] = records[index]["created_at"]
            values["updated_at"] = now
            records[index] = values
        else:
            values["id"] = uuid.uuid4().hex
            values["created_at"] = values["updated_at"] = now
            records.insert(0, values)
        _work_records_write_unlocked(records)
    finally:
        lock.close()
    emit_saved(values, created=not str(payload.get("id") or "").strip())
    return dict(values)


def work_records_delete(rid):
    rid = str(rid or "").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", rid):
        raise ValueError("工作记录编号无效")
    lock = _work_records_file_lock(exclusive=True)
    try:
        records = _work_records_read_unlocked()
        kept = [item for item in records if item["id"] != rid]
        if len(kept) == len(records):
            return False
        _work_records_write_unlocked(kept)
        return True
    finally:
        lock.close()


def work_records_query(params):
    def value(key):
        return str((params.get(key) or [""])[0] or "").strip()
    from_date = _work_record_date(value("from"), "from")
    to_date = _work_record_date(value("to"), "to")
    if from_date and to_date and from_date > to_date:
        raise ValueError("开始日期不能晚于结束日期")
    customer = value("customer")[:120]
    category = value("category")[:40]
    query = value("q")
    if len(query) > 120:
        raise ValueError("搜索内容不能超过 120 个字")
    due = value("due")
    if due not in ("", "has", "overdue", "soon"):
        raise ValueError("提醒筛选条件无效")
    try:
        limit = int(value("limit") or 100)
        offset = int(value("offset") or 0)
    except (TypeError, ValueError):
        raise ValueError("分页参数无效")
    if not 1 <= limit <= 200 or not 0 <= offset <= 1000000:
        raise ValueError("分页参数超出范围")
    records = work_records_load()
    today = user_today()
    today_date = date.fromisoformat(today)
    soon_until = (today_date + timedelta(days=7)).isoformat()
    customers = sorted({r["customer_project"] for r in records if r["customer_project"]})
    categories = sorted(set(WORK_RECORD_CATEGORIES) | {r["category"] for r in records if r["category"]})
    overdue_count = sum(bool(r["reminder_date"] and r["reminder_date"] < today) for r in records)
    soon_count = sum(bool(r["reminder_date"] and today <= r["reminder_date"] <= soon_until) for r in records)
    q_lower = query.casefold()
    filtered = []
    for record in records:
        if from_date and record["work_date"] < from_date:
            continue
        if to_date and record["work_date"] > to_date:
            continue
        if customer and record["customer_project"].casefold() != customer.casefold():
            continue
        if category and record["category"].casefold() != category.casefold():
            continue
        if due == "has" and not record["reminder_date"]:
            continue
        if due == "overdue" and not (record["reminder_date"] and record["reminder_date"] < today):
            continue
        if due == "soon" and not (record["reminder_date"] and today <= record["reminder_date"] <= soon_until):
            continue
        if q_lower:
            searchable = " ".join(record[key] for key in
                ("work_date", "customer_project", "category", "content", "result", "next_step", "reminder_date"))
            if q_lower not in searchable.casefold():
                continue
        filtered.append(record)
    filtered.sort(key=lambda r: (r["work_date"], r["created_at"], r["id"]), reverse=True)
    return {"records": filtered[offset:offset + limit], "total": len(filtered),
            "limit": limit, "offset": offset, "customers": customers, "categories": categories,
            "today": today, "overdueCount": overdue_count, "soonCount": soon_count}


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.util import user_today


def _cap_data(args, ctx):
    return {"ok": True, "data": work_records_load()}


from wbcore.plugins import capabilities as _caps  # noqa: E402
_caps.register("data.work_records", _cap_data, _caps.CORE, label="工作记录",
               desc="工作记录全部条目（只读副本）：日期、客户/项目、分类、内容、结果、下一步、提醒日期")


# ---- 事件 work_record.saved（2026-11-28，联动第二期）：旧页面和随手记保存工作记录后都调它（锁外发，emit 不阻塞不抛异常）----
def emit_saved(rec, created):
    try:
        notes_on = _ext.enabled("notes")
    except Exception:
        notes_on = False
    rid = rec.get("id") or ""
    _events.emit("core", "work_record.saved",
                 {"id": rid, "created": bool(created), "work_date": rec.get("work_date") or "",
                  "customer": (rec.get("customer_project") or "")[:120], "category": (rec.get("category") or "")[:40],
                  "content": (rec.get("content") or "")[:500], "result": (rec.get("result") or "")[:300],
                  "next_step": (rec.get("next_step") or "")[:500], "reminder_date": rec.get("reminder_date") or "",
                  "has_reminder": bool(rec.get("reminder_date")),
                  "url": ("/?mode=notes&cat=work&id=wr-" + rid) if notes_on else "/?mode=records"},
                 dedupe_key=rid)


from wbcore.plugins import events as _events  # noqa: E402
from wbcore.plugins import packs as _ext  # noqa: E402
_events.declare("work_record.saved", desc="工作记录新建或保存（旧页面、随手记的工作记录分类都算）", label="工作记录保存",
                schema={"id": {"type": "string", "max": 32, "desc": "记录 id"},
                        "created": {"type": "boolean", "desc": "true = 新建，false = 修改"},
                        "work_date": {"type": "string", "max": 10, "desc": "工作日期 YYYY-MM-DD"},
                        "customer": {"type": "string", "max": 120, "desc": "客户/项目"},
                        "category": {"type": "string", "max": 40, "desc": "工作分类"},
                        "content": {"type": "string", "max": 500, "desc": "工作内容（前 500 字）"},
                        "result": {"type": "string", "max": 300, "desc": "结果（前 300 字）"},
                        "next_step": {"type": "string", "max": 500, "desc": "下一步（前 500 字）"},
                        "reminder_date": {"type": "string", "max": 10, "desc": "提醒日期 YYYY-MM-DD（可能为空）"},
                        "has_reminder": {"type": "boolean", "desc": "有没有提醒日期"},
                        "url": {"type": "string", "max": 200, "desc": "站内打开地址"}},
                sample={"id": "0" * 32, "created": True, "work_date": "2026-11-28", "customer": "华东某客户",
                        "category": "拜访", "content": "拜访客户，聊了明年的合作计划", "result": "对方有意向",
                        "next_step": "下周报价", "reminder_date": "2026-12-03", "has_reminder": True,
                        "url": "/?mode=records"})
