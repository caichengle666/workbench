#!/usr/bin/env python3
"""工作台聊天 helper：Agent 侧读写聊天记录（relay_fetch.py / relay_send.py 依赖它）。
和 app.py 用同一套文件格式、同一把锁，工作台的 SSE 会在 1 秒内把变化推到网页。

聊天目录：环境变量 WB_CHAT_DIR，默认 /opt/chat（工作台启动时也设 WB_CHAT_DIR=/opt/chat 即可对齐）。

用法：
  chat-helper.py append   <agent> <from> <text>     # 追加一条消息，from=agent 名或 user；输出 {"ok":true,"id":N}
  chat-helper.py typing   <agent> 0|1               # 开/关「正在输入」
  chat-helper.py readmark <agent> user|agent <id>   # 记已读（只进不退）
  chat-helper.py history  <agent> [N]               # 打印最近 N 条（默认 20）
  chat-helper.py unreplied <agent>                  # 打印最后一条 agent 回复之后的用户消息
"""
import fcntl
import json
import os
import sys
import time

CHAT_DIR = os.environ.get("WB_CHAT_DIR", "/opt/chat")
HIST = os.path.join(CHAT_DIR, "history")
LOCK = os.path.join(CHAT_DIR, "history.lock")
TYPING = os.path.join(CHAT_DIR, "typing")
READ = os.path.join(CHAT_DIR, "read")


def _lock():
    os.makedirs(HIST, exist_ok=True)
    f = open(LOCK, "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def _hist(agent):
    d = _load(os.path.join(HIST, agent + ".json"), [])
    return d if isinstance(d, list) else []


def out(obj):
    print(json.dumps(obj, ensure_ascii=False))


def main(a):
    if len(a) < 2:
        print(__doc__)
        return 2
    cmd, agent = a[0], a[1]
    if "/" in agent or agent.startswith("."):
        out({"ok": False, "error": "bad agent"}); return 2
    if cmd == "append" and len(a) >= 4:
        lk = _lock()
        try:
            msgs = _hist(agent)
            nid = max((m.get("id", 0) for m in msgs), default=0) + 1
            msgs.append({"id": nid, "from": a[2], "text": a[3], "ts": int(time.time())})
            _save(os.path.join(HIST, agent + ".json"), msgs)
        finally:
            lk.close()
        out({"ok": True, "id": nid}); return 0
    if cmd == "typing" and len(a) >= 3:
        _save(os.path.join(TYPING, agent + ".json"), {"typing": a[2] == "1", "ts": int(time.time())})
        out({"ok": True}); return 0
    if cmd == "readmark" and len(a) >= 4:
        lk = _lock()
        try:
            p = os.path.join(READ, agent + ".json")
            d = _load(p, {})
            d = d if isinstance(d, dict) else {}
            if int(a[3]) > int(d.get(a[2]) or 0):
                d[a[2]] = int(a[3])
                _save(p, d)
        finally:
            lk.close()
        out({"ok": True}); return 0
    if cmd == "history":
        n = int(a[2]) if len(a) >= 3 else 20
        out({"ok": True, "messages": _hist(agent)[-n:]}); return 0
    if cmd == "unreplied":
        msgs = _hist(agent)
        last_reply = max((i for i, m in enumerate(msgs) if m.get("from") == agent), default=-1)
        out({"ok": True, "messages": [m for m in msgs[last_reply + 1:] if m.get("from") == "user"]}); return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
