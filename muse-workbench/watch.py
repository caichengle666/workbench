#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""值班：一直挂在工作台上领任务（长轮询），手里永远只拿一条。照 ai-wechat-auto 的 watch.py 简化。
  python3 watch.py            常驻（已有一份在跑就直接退出，可反复调用来保活）
  python3 watch.py setup      一键上岗：自检 → 装 systemd 服务（系统级优先，再试用户级）→ 装不上才装 crontab 保活 → 拉起 → 打印平台 hook 那一行
  python3 watch.py hook       平台 hook 每 10 秒跑：保活 + 有新任务只打印一次，其余时候什么都不输出（不叫醒 AI、不费 token）
  python3 watch.py up         保活：没在跑就拉起一份，在跑就什么都不做
  python3 watch.py next       打印最早一条待处理任务（没有就不输出）
  python3 watch.py status     本机名字、指纹、工作台上的队列和在线情况
  python3 watch.py done ID    处理完删掉（act.py 交回后会自动删，一般不用）
  python3 watch.py release ID 原因   处理不了：交还工作台，别的实例马上可领
  python3 watch.py url 新地址  换工作台地址：先用令牌试通，再改 wb.env，值班 1 分钟内自己换过去
工作台规定：60 秒没心跳收回、单条 5 分钟没交收回（回了稍等可放宽到 8 分钟），所以拿到就做。"""
import fcntl, glob, json, os, shutil, subprocess, sys, threading, time
import wb

HERE = wb.HERE
INBOX = wb.INBOX
LOG = os.path.join(HERE, "watch.log")
LOCKF = os.path.join(HERE, ".watch.lock")
UNIT = "wb-watch"
GIVEBACK = 180      # 叫醒后这么久还没跑 act：交还
STALE = 330         # 本地任务超过这么久（没报稍等）：工作台那边已收回，丢掉
PY = sys.executable or "python3"


def log(m):
    line = time.strftime("%m-%d %H:%M:%S ") + m
    print(line, file=sys.stderr, flush=True)
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 1 << 20:
            os.replace(LOG, LOG + ".1")
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def pending():
    return sorted(glob.glob(os.path.join(INBOX, "*.json")), key=os.path.getmtime)


def side(tid, kind):
    return os.path.join(INBOX, ".%s.%s" % (tid, kind))


def rm(tid):
    for p in [os.path.join(INBOX, tid + ".json")] + glob.glob(os.path.join(INBOX, ".%s.*" % tid)):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass


def stale(path):
    tid = os.path.basename(path)[:-5]
    age = time.time() - os.path.getmtime(path)
    left = side(tid, "left")
    if os.path.exists(left):
        try:
            return time.time() > os.path.getmtime(left) + float(open(left).read() or 0) + 30
        except Exception:
            return False
    return age > STALE


def save(task):
    os.makedirs(INBOX, exist_ok=True)
    tid = task["id"]
    wb.fetch_files(task.get("new"))
    wb.fetch_files([m for m in (task.get("context") or [])[-12:] if m.get("image") or m.get("file")])
    task["act"] = "%s %s --task %s" % ("python3", os.path.join(HERE, "act.py"), tid)
    task["seen_upto"] = task.get("upto", 0)
    tmp = os.path.join(INBOX, ".%s.tmp" % tid)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(task, f, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(INBOX, tid + ".json"))
    log("[watch] 领到 %s（%d 条新消息）" % (tid[:8], len(task.get("new") or [])))


def notice(old, new):
    """升级后给 AI 留一条本地通知（kind=update，不用 act），hook 叫醒它重读 SKILL.md。"""
    os.makedirs(INBOX, exist_ok=True)
    tid = "update-" + new
    with open(os.path.join(INBOX, tid + ".json"), "w", encoding="utf-8") as f:
        json.dump({"id": tid, "kind": "update", "from": old, "to": new,
                   "say": "skill 已自动升级到 %s。重读 %s，按新版做；这条不用 act，读完即可。" % (new, os.path.join(HERE, "SKILL.md"))},
                  f, ensure_ascii=False, indent=1)


def url_notice(old, new, how):
    os.makedirs(INBOX, exist_ok=True)
    tid = "update-url-%d" % int(time.time())
    with open(os.path.join(INBOX, tid + ".json"), "w", encoding="utf-8") as f:
        json.dump({"id": tid, "kind": "update", "from": old, "to": new,
                   "say": "工作台地址已%s：%s → %s（wb.env 已改好，值班已重启）。这条不用 act，读完即可。" % (how, old, new)},
                  f, ensure_ascii=False, indent=1)


def beat_loop():
    while True:
        code, r = wb.api("POST", "/api/agent/heartbeat", {}, timeout=15)
        if code == 401:
            log("[watch] 令牌不对（401），停止。检查 wb.env 的 WB_AGENT_TOKEN")
            os._exit(2)
        time.sleep(20)


def run():
    if not wb.BASE or not wb.TOKEN:
        wb.die("wb.env 没填 WB_URL / WB_AGENT_TOKEN")
    lk = open(LOCKF, "w")
    try:
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return                           # 已有一份在跑
    lk.write(str(os.getpid()))
    lk.flush()
    threading.Thread(target=beat_loop, daemon=True).start()
    log("[watch] 上岗 %s 实例 %s 指纹 %s" % (wb.BASE, wb.inst()[:8], wb.build()))
    back = 2
    dup_said = False
    boot = wb.build()
    tried = {}                                    # 工作台给的新地址试过不通：url -> 时间，10 分钟内不再试
    while True:
        fu = wb.file_url()
        if fu and fu != wb.BASE and not os.environ.get("WB_URL"):   # 有人（watch.py url 或手改）改了 wb.env：换地址重启
            log("[watch] wb.env 地址已改 %s → %s，重启值班" % (wb.BASE, fu))
            lk.close()
            os.execv(PY, [PY, os.path.join(HERE, "watch.py")])
        p = [x for x in pending() if not os.path.basename(x).startswith("update-")]   # 通知不占手，不挡领活
        if not p and wb.build() != boot:          # 有人手动 update 过：空闲时换新代码
            log("[watch] 本机代码已变 %s → %s，重启值班" % (boot, wb.build()))
            lk.close()
            os.execv(PY, [PY, os.path.join(HERE, "watch.py")])
        if p:
            for x in p:
                if stale(x):
                    log("[watch] %s 超时已被收回，丢掉" % os.path.basename(x)[:8])
                    rm(os.path.basename(x)[:-5])
            time.sleep(2)
            continue
        code, r = wb.api("GET", "/api/agent/next?wait=50", timeout=70)
        if code == 200 and r.get("ok"):
            back = 2
            if dup_said:
                log("[watch] 同名冲突解除，开始领任务")
                dup_said = False
            if r.get("task"):
                save(r["task"])
            nu = wb.norm_url(r.get("url"))
            if nu and nu != wb.BASE and time.time() - tried.get(nu, 0) > 600:
                ok, why = wb.probe(nu)
                if ok:
                    old = wb.BASE
                    wb.set_url(nu)
                    log("[watch] 工作台换了正式地址 %s → %s，已改 wb.env，重启值班" % (old, nu))
                    url_notice(old, nu, "按工作台设置自动切换")
                    lk.close()
                    os.execv(PY, [PY, os.path.join(HERE, "watch.py")])
                tried[nu] = time.time()
                log("[watch] 工作台给的新地址 %s 连不通（%s），先用旧地址，10 分钟后再试" % (nu, why))
            if r.get("skill") and r["skill"] != wb.build() and not r.get("task") and not pending():
                old = wb.build()
                try:
                    update(quiet=True)
                except SystemExit:
                    pass
                except Exception as e:
                    log("[watch] 自动升级失败：%s" % e)
                if wb.build() != old:
                    log("[watch] skill 已自动升级 %s → %s，重启值班" % (old, wb.build()))
                    notice(old, wb.build())
                    lk.close()
                    os.execv(PY, [PY, os.path.join(HERE, "watch.py")])
            continue
        if code == 409 and r.get("error") == "dup_name":
            if not dup_said:
                log("[watch] %s。本机先不领任务，每分钟再看一次（那台下线后自动接手）" % r.get("msg"))
                dup_said = True
            time.sleep(60)
            continue
        if code == 401:
            log("[watch] 令牌不对（401），停止")
            return
        log("[watch] 领任务失败 %s %s，%d 秒后重试" % (code, str(r)[:200], back))
        for _ in range(back):                     # 等的时候地址被改了就马上换
            if wb.file_url() and wb.file_url() != wb.BASE:
                break
            time.sleep(1)
        back = min(back * 2, 60)


def running():
    try:
        lk = open(LOCKF, "a+")
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(lk, fcntl.LOCK_UN)
        return False
    except OSError:
        return True


def _systemctl(user, *args):
    cmd = ["systemctl"] + (["--user"] if user else []) + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=30)


def unit_kind():
    if os.path.exists("/etc/systemd/system/%s.service" % UNIT):
        return "system"
    if os.path.exists(os.path.expanduser("~/.config/systemd/user/%s.service" % UNIT)):
        return "user"
    return ""


def up():
    if running():
        return
    k = unit_kind()
    if k:
        r = _systemctl(k == "user", "restart", UNIT)
        time.sleep(1.5)
        if running():
            return
        log("[up] systemd 拉不起来：%s" % (r.stderr or r.stdout).strip()[:200])
    subprocess.Popen([PY, os.path.join(HERE, "watch.py")], cwd=HERE, start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)


def install_systemd():
    if not shutil.which("systemctl"):
        return "", "没有 systemctl"
    envs = "".join('Environment="%s=%s"\n' % (k, os.environ[k]) for k in
                   ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "NO_PROXY", "no_proxy", "SSL_CERT_FILE") if os.environ.get(k))
    body = ("[Unit]\nDescription=wbp workbench agent watch\nAfter=network-online.target\n\n[Service]\n"
            "WorkingDirectory=%s\nExecStart=%s %s\nRestart=always\nRestartSec=5\n%s\n[Install]\nWantedBy=%s\n")
    errs = []
    if os.geteuid() == 0:
        try:
            with open("/etc/systemd/system/%s.service" % UNIT, "w") as f:
                f.write(body % (HERE, PY, os.path.join(HERE, "watch.py"), envs, "multi-user.target"))
            _systemctl(False, "daemon-reload")
            r = _systemctl(False, "enable", "--now", UNIT)
            if r.returncode == 0:
                return "system", ""
            errs.append((r.stderr or r.stdout).strip()[:200])
            os.remove("/etc/systemd/system/%s.service" % UNIT)
        except Exception as e:
            errs.append(str(e))
    d = os.path.expanduser("~/.config/systemd/user")
    try:
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, UNIT + ".service")
        with open(p, "w") as f:
            f.write(body % (HERE, PY, os.path.join(HERE, "watch.py"), envs, "default.target"))
        _systemctl(True, "daemon-reload")
        r = _systemctl(True, "enable", "--now", UNIT)
        if r.returncode == 0:
            return "user", ""
        errs.append((r.stderr or r.stdout).strip()[:200])
        os.remove(p)
    except Exception as e:
        errs.append(str(e))
    return "", "；".join(errs)


def install_cron():
    if not shutil.which("crontab"):
        return False
    line_a = "* * * * * cd %s && %s watch.py up >/dev/null 2>&1 # wb-watch" % (HERE, PY)
    line_b = "@reboot cd %s && %s watch.py up >/dev/null 2>&1 # wb-watch" % (HERE, PY)
    cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True).stdout
    keep = [l for l in cur.splitlines() if "# wb-watch" not in l]
    new = "\n".join(keep + [line_a, line_b]) + "\n"
    return subprocess.run(["crontab", "-"], input=new, text=True, capture_output=True).returncode == 0


def setup():
    ok = True
    print(("✓" if sys.version_info >= (3, 8) else "✗") + " Python %d.%d" % sys.version_info[:2])
    if not wb.BASE or not wb.TOKEN or "<" in wb.TOKEN:
        print("✗ wb.env 没填好 WB_URL / WB_AGENT_TOKEN（问用户要：工作台 → Agent → 接入与调试 → 复制安装话）")
        sys.exit(1)
    code, r = wb.api("GET", "/api/agent/queue", timeout=20)
    if code == 0:
        print("✗ 连不上工作台 %s：%s" % (wb.BASE, r.get("error")))
        sys.exit(1)
    if code == 401:
        print("✗ 令牌不对（401）：问用户在接入与调试页重新复制安装话")
        sys.exit(1)
    if code != 200:
        print("✗ 工作台 %s 回了 %s（403 多半是 Cloudflare 拦截，把输出发给用户）：%s" % (wb.BASE, code, json.dumps(r, ensure_ascii=False)[:200]))
        sys.exit(1)
    print("✓ 工作台 %s 通了，令牌有效" % wb.BASE)
    kind, err = install_systemd()
    if kind:
        print("✓ 已装 systemd 服务（%s 级）%s：挂了 5 秒自动拉起、开机自启" % ({"system": "系统", "user": "用户"}[kind], UNIT))
    else:
        print("! systemd 装不上（%s）" % (err or "未知"))
        if install_cron():
            print("✓ 已装 crontab 保活（每分钟 + 开机各跑一次 watch.py up）")
        else:
            print("! 也没有 crontab：只能靠平台 hook 每 10 秒保活")
    up()
    time.sleep(2)
    print(("✓ 值班在跑" if running() else "✗ 值班没起来，看 watch.log"))
    ok = ok and running()
    print("\n下一步：在你的平台建一个每 10 秒的定时 hook，命令是：")
    print("python3 %s hook" % os.path.join(HERE, "watch.py"))
    print("（没输出就什么都不做；有输出就是一条任务 JSON，照 SKILL.md 处理。平台自带的定时任务会叫 AI、费 token，别拿它保活。）")
    sys.exit(0 if ok else 1)


def hook():
    up()
    for path in pending():
        tid = os.path.basename(path)[:-5]
        if tid.startswith("update-"):
            sys.stdout.write(open(path, encoding="utf-8").read())
            rm(tid)
            return
        if stale(path):
            rm(tid)
            continue
        shown, acted = side(tid, "shown"), side(tid, "acted")
        if not os.path.exists(shown):
            open(shown, "w").close()
            sys.stdout.write(open(path, encoding="utf-8").read())
            return
        if not os.path.exists(acted) and time.time() - os.path.getmtime(shown) > GIVEBACK:
            wb.api("POST", "/api/agent/release/" + tid, {"why": "叫醒 %d 秒没处理" % GIVEBACK})
            log("[hook] %s 叫醒后没处理，已交还" % tid[:8])
            rm(tid)
        return


def update(quiet=False):
    code, data = wb.api("GET", "/api/agent/skill", timeout=60, raw=True)
    if code != 200:
        wb.die("拉 skill 失败：%s %s" % (code, data))
    import io, tarfile
    bak = os.path.join(HERE, ".bak", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(bak, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile() or m.name.startswith("/") or ".." in m.name.split("/"):
                continue
            dst = os.path.join(HERE, m.name)
            if os.path.exists(dst):
                os.makedirs(os.path.dirname(os.path.join(bak, m.name)), exist_ok=True)
                shutil.copy2(dst, os.path.join(bak, m.name))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst + ".tmp", "wb") as f:
                f.write(tar.extractfile(m).read())
            os.replace(dst + ".tmp", dst)
    olds = sorted(glob.glob(os.path.join(HERE, ".bak", "*")))
    for o in olds[:-3]:
        shutil.rmtree(o, ignore_errors=True)
    try:
        os.remove(os.path.join(HERE, ".skill_behind"))
    except FileNotFoundError:
        pass
    if quiet:
        return
    print("已更新到 %s（旧文件在 .bak/）。重读 SKILL.md。" % wb.build())
    if unit_kind():
        _systemctl(unit_kind() == "user", "restart", UNIT)
    else:
        print("值班空闲时会自动换成新代码。")


def main():
    a = sys.argv[1:]
    cmd = a[0] if a else ""
    if cmd == "":
        run()
    elif cmd == "setup":
        setup()
    elif cmd == "hook":
        hook()
    elif cmd == "up":
        up()
    elif cmd == "update":
        update()
    elif cmd == "next":
        p = pending()
        if p:
            sys.stdout.write(open(p[0], encoding="utf-8").read())
    elif cmd == "done" and len(a) > 1:
        rm(a[1])
    elif cmd == "release" and len(a) > 1:
        code, r = wb.api("POST", "/api/agent/release/" + a[1], {"why": " ".join(a[2:])[:200]})
        rm(a[1])
        print("已交还" if code == 200 else "交还失败（可能已被收回）：%s" % r)
    elif cmd == "url":
        if len(a) < 2:
            print("当前地址：%s\n换地址：python3 watch.py url https://新地址" % wb.BASE)
            return
        nu = wb.norm_url(a[1])
        if not nu:
            wb.die("地址要以 http:// 或 https:// 开头")
        ok, why = wb.probe(nu)
        if not ok and "--force" not in a:
            wb.die("新地址连不通：%s。确认地址对了再试；确定要先写上就加 --force" % why)
        old = wb.BASE
        wb.set_url(nu)
        print("✓ 已改 wb.env：%s → %s%s" % (old, nu, "" if ok else "（未验证）"))
        if running():
            print("值班会在 1 分钟内自己换到新地址（不用重启）。")
        else:
            up()
            print("值班已拉起。" if running() else "值班没在跑：执行 python3 watch.py setup")
    elif cmd == "status":
        code, r = wb.api("GET", "/api/agent/queue")
        print(json.dumps({"url": wb.BASE, "inst": wb.inst()[:8], "build": wb.build(), "running": running(),
                          "service": unit_kind() or "无", "inbox": [os.path.basename(x)[:8] for x in pending()],
                          "server": r if code == 200 else {"error": code}}, ensure_ascii=False, indent=1))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
