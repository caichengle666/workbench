"""提醒、每早简报、定时刷新与任务队列循环（内容由插件包登记）。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math


# ---- 提醒与每早简报：写进 muse 的聊天，发件人是「工作台」 ----
def notify_post(text, idempotency_key=None):
    try:
        meta = {"idempotency_key": idempotency_key} if idempotency_key else None
        chat_append(notify_agent(), NOTIFY_SENDER, text, meta=meta)
        return True
    except Exception:
        return False


def build_brief():
    """每早简报：标题 + 已启用插件包各自的一段（各包自己登记的摘要），某段出错就跳过。"""
    parts = [f"☀️ 每早简报 · {user_now().strftime('%m月%d日')}"]
    for it in ext.items("brief"):
        try:
            parts += [x for x in (it["fn"]() or []) if x]
        except Exception as e:
            print("[packs] 简报段出错：%r" % e, flush=True)
    return "\n".join(parts)


def brief_ready():
    """今天的数据到了没：登记了 ready 的包有一个说到了就算；
    都没登记 ready 时，有任何一段内容就算。"""
    rs = [it["ready"] for it in ext.items("brief") if it.get("ready")]
    if not rs:
        return len(build_brief().split("\n")) > 1
    for f in rs:
        try:
            if f():
                return True
        except Exception:
            pass
    return False


def task_brief():
    """派给 Agent 的每条任务都附带这段：工作台此刻的数据摘要（同每早简报，只读缓存，不另外请求）。"""
    b = build_brief()
    lines = b.split("\n")[1:]
    return ("【工作台实时数据 · %s】\n" % user_now().strftime("%m-%d %H:%M") + "\n".join(lines)) if lines else ""


def _agentq_loop():
    while True:
        try:
            AQ.offline_check(lambda ag, text: chat_append(ag, NOTIFY_SENDER, text))
        except Exception:
            pass
        time.sleep(60)


def _todo_reminder_loop():
    """只检查日历待办；较短轮询延迟不改变旧插件提醒/简报的调度频率。"""
    while True:
        try:
            dispatch_todo_reminders(notify_post, user_now())
        except Exception as e:
            print("[todos] 提醒循环出错：%r" % e, flush=True)
        time.sleep(30)


def _notify_loop():
    while True:
        try:
            state = _load_json_file(NOTIFY_FILE, {})
            for it in ext.items("tick"):   # 插件包的提醒
                try:
                    it["fn"](state)
                except Exception as e:
                    print("[packs] 提醒出错：%r" % e, flush=True)
            now = user_now()
            bh = brief_hour()
            if bh <= now.hour < bh + 3 and state.get("brief_day") != now.date().isoformat() and brief_ready():
                if notify_post(build_brief()):
                    state["brief_day"] = now.date().isoformat()
            _save_json_file(NOTIFY_FILE, state)
        except Exception:
            pass
        time.sleep(120)


def _refresh_loop():
    while True:
        for it in ext.items("refresh"):   # 已启用插件包的取数，按 order 依次跑；停用的包不再请求上游
            try:
                it["fn"]()
            except Exception:
                pass
        time.sleep(60)


def refresh_start():
    threading.Thread(target=_refresh_loop, daemon=True).start()
    threading.Thread(target=_notify_loop, daemon=True).start()
    threading.Thread(target=_todo_reminder_loop, daemon=True, name="todo-reminders").start()
    try:
        calhub.start()   # 日程提醒通知（当天 9 点起，带 notify 的日程项）
    except Exception as e:
        print("[calendar] 启动失败：%r" % e, flush=True)
    try:
        events.start()   # 事件总线工作线程（联动规则）；重启不补发已丢的事件
    except Exception as e:
        print("[events] 启动失败：%r" % e, flush=True)
    try:
        webpush.start()   # 手机/电脑系统通知（没有设备订阅时只记进度，不发）
    except Exception as e:
        print("[push] 启动失败：%r" % e, flush=True)


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore import calhub, webpush
from wbcore.plugins import events, packs as ext
from wbcore.agent import AQ
from wbcore.chat import chat_append
from wbcore.config import NOTIFY_FILE, NOTIFY_SENDER, brief_hour, notify_agent
from wbcore.util import _load_json_file, _save_json_file, user_now
from wbcore.todos import dispatch_todo_reminders
