"""随手记。

从 app.py 拆出的内核模块。
"""
import fcntl
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math

from wbcore.config import STATE_DIR
from wbcore.util import _save_json_file


NOTES_FILE = os.path.join(STATE_DIR, "notes.json")
NOTES_LOCK = os.path.join(STATE_DIR, "notes.lock")

def _notes_lock():
    return open(NOTES_LOCK, "w")

def notes_load():
    try:
        with open(NOTES_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, list) else []
    except Exception:
        return []

def notes_save(notes):
    _save_json_file(NOTES_FILE, notes)

def notes_add(text):
    lock = _notes_lock()
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        notes = notes_load()
        nid = (max((n.get("id", 0) for n in notes), default=0) + 1)
        note = {"id": nid, "text": text, "done": False, "ts": int(time.time())}
        notes.insert(0, note)
        notes_save(notes)
        return note
    finally:
        lock.close()

def notes_toggle(nid):
    lock = _notes_lock()
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        notes = notes_load()
        for n in notes:
            if n.get("id") == nid:
                n["done"] = not n.get("done")
                notes_save(notes)
                return n
        return None
    finally:
        lock.close()

def notes_delete(nid):
    lock = _notes_lock()
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        notes = [n for n in notes_load() if n.get("id") != nid]
        notes_save(notes)
        return True
    finally:
        lock.close()
