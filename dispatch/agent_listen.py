#!/usr/bin/env python3
"""Agent 长连客户端：连上工作台，用户一发消息就收到（不用再 1 分钟轮询）。纯标准库。

用法：
  export WB_URL=https://你的工作台地址      # 或 http://100.x.x.x:8080（Tailscale 内网）
  export WB_AGENT_TOKEN=<agent_tokens.json 里自己的那个令牌>

  # 1) 只监听：每条用户消息打印一行 JSON（给 Agent 自己的循环读 stdout）
  python3 agent_listen.py

  # 2) 自动回复：每条消息交给一个命令处理，命令从 stdin 读 JSON，stdout 就是回复
  python3 agent_listen.py --exec "python3 my_reply.py"

  # 3) 单独发一条回复 / 开关正在输入
  python3 agent_listen.py --reply "收到，马上处理" [--reply-to 12]
  python3 agent_listen.py --typing 1

--exec 收到的 stdin：{"agent": "muse", "message": {...}, "context": [最近几条]}
断线自动重连（1s→30s 退避），重连时会把没回过的消息补发一遍。
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

URL = os.environ.get("WB_URL", "http://127.0.0.1:8080").rstrip("/")
TOKEN = os.environ.get("WB_AGENT_TOKEN", "")


def call(method, path, body=None, timeout=20):
    data = json.dumps(body or {}).encode("utf-8") if method == "POST" else None
    req = urllib.request.Request(URL + path, data=data, method=method, headers={
        "Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def handle(agent, msg, context, cmd, done):
    if msg.get("id") in done:
        return
    done.add(msg.get("id"))
    if not cmd:
        print(json.dumps({"agent": agent, "message": msg}, ensure_ascii=False), flush=True)
        return
    try:
        call("POST", "/api/agent/typing", {"typing": True})
        p = subprocess.run(cmd, shell=True, input=json.dumps({"agent": agent, "message": msg, "context": context}, ensure_ascii=False),
                           capture_output=True, text=True, timeout=600)
        reply = (p.stdout or "").strip()
        if reply:
            call("POST", "/api/agent/reply", {"text": reply, "reply_to": msg.get("id")})
        else:
            call("POST", "/api/agent/typing", {"typing": False})
            if p.returncode:
                sys.stderr.write("[agent_listen] 命令失败：%s\n" % (p.stderr or "")[-500:])
    except Exception as e:
        sys.stderr.write("[agent_listen] 处理消息 %s 出错：%s\n" % (msg.get("id"), e))


def listen(cmd):
    backoff, done, context = 1, set(), []
    while True:
        try:
            req = urllib.request.Request(URL + "/api/agent/stream", headers={"Authorization": "Bearer " + TOKEN, "Accept": "text/event-stream"})
            with urllib.request.urlopen(req, timeout=90) as r:
                sys.stderr.write("[agent_listen] 已连上 %s\n" % URL)
                backoff, event, data = 1, "", []
                for raw in r:
                    line = raw.decode("utf-8").rstrip("\n").rstrip("\r")
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].strip())
                    elif line == "":
                        if event and data:
                            d = json.loads("\n".join(data))
                            if event == "hello":
                                agent, context = d.get("agent"), d.get("context") or []
                                for m in d.get("unreplied") or []:
                                    handle(agent, m, context, cmd, done)
                            elif event == "message":
                                m = d.get("message") or {}
                                context = (context + [m])[-6:]
                                handle(d.get("agent"), m, context, cmd, done)
                        event, data = "", []
        except KeyboardInterrupt:
            return
        except Exception as e:
            sys.stderr.write("[agent_listen] 断开（%s），%d 秒后重连\n" % (e, backoff))
            time.sleep(backoff)
            backoff = min(30, backoff * 2)


def main():
    ap = argparse.ArgumentParser(description="工作台 Agent 长连客户端")
    ap.add_argument("--exec", dest="cmd", help="每条消息交给这个命令处理，stdout 作为回复")
    ap.add_argument("--reply", help="直接发一条回复后退出")
    ap.add_argument("--reply-to", type=int, default=0)
    ap.add_argument("--typing", choices=["0", "1"])
    a = ap.parse_args()
    if not TOKEN:
        sys.exit("先设置 WB_AGENT_TOKEN")
    if a.reply:
        print(json.dumps(call("POST", "/api/agent/reply", {"text": a.reply, "reply_to": a.reply_to}), ensure_ascii=False)); return
    if a.typing:
        print(json.dumps(call("POST", "/api/agent/typing", {"typing": a.typing == "1"}), ensure_ascii=False)); return
    listen(a.cmd)


if __name__ == "__main__":
    main()
