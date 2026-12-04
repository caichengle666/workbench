#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交结论：python3 act.py --task <ID>，JSON 从标准输入喂进来（heredoc）。
  {"reply": "要发的正文"}                    正式回复（空字符串 / {} = 不回，这条结束）
  {"reply": "说明", "files": ["/本机/路径/图.png", "/本机/路径/报价.xlsx"]}   回传图片/文件（自动上传，每个 ≤10MB，最多 10 个）
  {"reply": "可选的稍等话", "wait_min": 3}    先回一句稍等、任务留在手里去查，查完再跑一次同样的 act（别再带 wait_min）
  {"reply": "正文", "reply_to": 123}         可选：引用回复用户的第 123 条消息（同一对话里找不到就当没给）
输出：
  已交回                       结束
  [redo] {...}                 你想的时候用户又发了新消息：看 new 和 draft，按全部消息重写 JSON 再跑一次同样的 act
  已不是本机的                  超时收回 / 别的实例接手 / 已处理：直接结束，不用汇报"""
import base64, json, mimetypes, os, sys
import wb


def upload(files):
    """把 files 里的本地路径传到工作台，换成工作台给的 {url,name,size,mime}。已经是 dict 的原样保留。"""
    out = []
    for f in files[:10]:
        if isinstance(f, dict):
            out.append(f)
            continue
        p = os.path.expanduser(str(f))
        if not os.path.isfile(p):
            wb.die("files 里的文件不存在：%s" % p)
        if os.path.getsize(p) > 10 * 1024 * 1024:
            wb.die("文件超过 10MB：%s（压缩或拆开再发）" % p)
        data = base64.b64encode(open(p, "rb").read()).decode()
        code, r = wb.api("POST", "/api/agent/upload", {"filename": os.path.basename(p), "mime": mimetypes.guess_type(p)[0] or "", "data": data}, timeout=120)
        if code != 200 or not r.get("ok"):
            wb.die("上传失败 %s：%s %s（工作台支持图片、pdf、Office、txt/csv/json、代码文本等）" % (p, code, r.get("msg") if isinstance(r, dict) else r))
        out.append({k: r.get(k) for k in ("url", "name", "size", "mime")})
    return out

WATCH = os.path.join(wb.HERE, "watch.py")


def main():
    a = sys.argv[1:]
    if len(a) < 2 or a[0] != "--task":
        wb.die(__doc__)
    tid = a[1]
    path = os.path.join(wb.INBOX, tid + ".json")
    try:
        task = json.load(open(path, encoding="utf-8"))
    except Exception:
        task = {}
    raw = sys.stdin.read().strip()
    try:
        body = json.loads(raw) if raw else {}
        if not isinstance(body, dict):
            raise ValueError
    except Exception:
        wb.die("标准输入不是 JSON 对象：%s" % raw[:200])
    if body.get("files"):
        if not isinstance(body["files"], list):
            body["files"] = [body["files"]]
        body["files"] = upload(body["files"])
    body["redo_ok"] = True
    body["seen_upto"] = task.get("seen_upto", task.get("upto", 0))
    open(os.path.join(wb.INBOX, ".%s.acted" % tid), "w").close() if os.path.isdir(wb.INBOX) else None
    code, r = wb.api("POST", "/api/agent/task/" + tid, body, timeout=30)

    def cleanup():
        import subprocess
        subprocess.run([sys.executable, WATCH, "done", tid])

    if code == 200 and r.get("status") == "WAIT_AI":
        with open(os.path.join(wb.INBOX, ".%s.left" % tid), "w") as f:
            f.write(str(r.get("left", 300)))
        print("已发稍等。这条还能占 %s 秒，查完按正式格式再跑一次同样的 act（别再带 wait_min）。" % r.get("left"))
        return
    if code == 200:
        cleanup()
        print("已交回" + ("，已在群里接力给 %s" % "、".join(r["handed_to"]) if r.get("handed_to") else "") + ("（%s）" % r["note"] if r.get("note") else ""))
        return
    if code == 409 and r.get("error") == "redo":
        new = wb.fetch_files(r.get("new") or [])
        if task:
            task["new"] = (task.get("new") or []) + [m for m in new if m.get("id", 0) > task.get("seen_upto", 0)]
            task["upto"] = task["seen_upto"] = r.get("upto", task.get("upto"))
            tmp = path + ".tmp"
            json.dump(task, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        print("[redo] " + json.dumps({"new": new, "draft": r.get("draft", "")}, ensure_ascii=False))
        print("用户又说话了，回复还没发。按 context + 之前的 new + 这几条新消息重写 JSON（不用改就原样），再跑一次同样的 act。")
        return
    if code == 409:
        cleanup()
        print("已不是本机的（%s），直接结束。" % r.get("msg", r.get("error")))
        return
    wb.die("交回失败：%s %s（可以再跑一次同样的 act；5 分钟内没交上会被收回）" % (code, r))


if __name__ == "__main__":
    main()
