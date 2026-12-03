#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公共：读 wb.env、带身份头调工作台接口、算本机 skill 指纹。纯标准库。"""
import hashlib, json, os, socket, sys, uuid, urllib.request, urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.join(HERE, "inbox")
FILES = os.path.join(INBOX, "files")


def env():
    d = {}
    try:
        for line in open(os.path.join(HERE, "wb.env"), encoding="utf-8"):
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    for k in ("WB_URL", "WB_AGENT_TOKEN"):
        if os.environ.get(k):
            d[k] = os.environ[k]
    return d


CFG = env()
BASE = (CFG.get("WB_URL") or "").rstrip("/")
TOKEN = CFG.get("WB_AGENT_TOKEN") or ""


def file_url():
    """wb.env 里此刻写的 WB_URL（值班据此发现地址被改了）。"""
    try:
        for line in open(os.path.join(HERE, "wb.env"), encoding="utf-8"):
            line = line.strip()
            if line.startswith("WB_URL="):
                return line.split("=", 1)[1].strip().strip('"').strip("'").rstrip("/")
    except FileNotFoundError:
        pass
    return ""


def norm_url(u):
    u = (u or "").strip().rstrip("/")
    return u if u.startswith(("http://", "https://")) and " " not in u else ""


def probe(url):
    """用本机令牌试新地址：(True, "") 或 (False, 原因)。"""
    req = urllib.request.Request(url + "/api/agent/queue", headers=headers())
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read().decode("utf-8") or "{}")
            return (True, "") if d.get("ok") else (False, "返回 %s" % str(d)[:100])
    except urllib.error.HTTPError as e:
        return False, "HTTP %d%s" % (e.code, "（令牌不认，是不是连到了别的工作台）" if e.code == 401 else "")
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def set_url(url):
    """改 wb.env 的 WB_URL（其他行原样保留，权限 600）。"""
    global BASE
    path = os.path.join(HERE, "wb.env")
    lines, done = [], False
    try:
        for line in open(path, encoding="utf-8"):
            if line.strip().startswith("WB_URL="):
                line, done = "WB_URL=%s\n" % url, True
            lines.append(line if line.endswith("\n") else line + "\n")
    except FileNotFoundError:
        pass
    if not done:
        lines.insert(0, "WB_URL=%s\n" % url)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.replace(tmp, path)
    BASE = url


_INST = []


def inst():
    """本机实例号：第一次生成后存 .inst（O_EXCL 防并发各生成一个）。"""
    if _INST:
        return _INST[0]
    p = os.path.join(HERE, ".inst")
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, uuid.uuid4().hex.encode())
        os.close(fd)
    except FileExistsError:
        pass
    for _ in range(20):
        v = open(p).read().strip()
        if v:
            _INST.append(v)
            return v
        import time
        time.sleep(0.05)
    return v


def build():
    """和工作台 skill_pack 同一算法：本目录所有 .py/.md（不含 inbox、隐藏文件）按相对路径排序后算 sha256 前 12 位。"""
    fs = []
    for root, dirs, files in os.walk(HERE):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("inbox", "__pycache__")]
        for f in files:
            if f.endswith((".py", ".md")) and not f.startswith("."):
                fs.append(os.path.relpath(os.path.join(root, f), HERE))
    h = hashlib.sha256()
    for f in sorted(fs):
        h.update(f.encode() + b"\0" + open(os.path.join(HERE, f), "rb").read() + b"\0")
    return h.hexdigest()[:12]


def headers(extra=None):
    h = {"Authorization": "Bearer " + TOKEN, "X-Agent-Id": inst(), "X-Build": build(),
         "X-Host": socket.gethostname()[:40], "Content-Type": "application/json",
         # Cloudflare 会拦 Python 默认的 Python-urllib 标识（403），用自己的
         "User-Agent": "workbench-watch/" + (build() or "dev")}
    h.update(extra or {})
    return h


def _urllib(method, path, data, timeout, raw):
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            b = r.read()
            return r.status, (b if raw else json.loads(b.decode("utf-8") or "{}"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except Exception:
            return e.code, {"error": "http %d" % e.code}
    except Exception as e:
        return 0, {"error": "%s: %s" % (type(e).__name__, e)}


def _curl(method, path, data, timeout, raw):
    """有的沙箱出口（如 Muse 的代理）会随机掐 urllib 的连接，curl 走同一出口却稳；urllib 失败时换它再来一次。"""
    import shutil, subprocess, tempfile
    if not shutil.which("curl"):
        return 0, {"error": "no curl"}
    args = ["curl", "-sS", "--compressed", "-m", str(int(timeout) + 5), "-X", method, "-o", "-", "-w", "\n%{http_code}"]
    hdr = headers()
    for k, v in hdr.items():
        args += ["-H", "%s: %s" % (k, v)]
    tf = None
    if data is not None:
        tf = tempfile.NamedTemporaryFile(delete=False)
        tf.write(data); tf.close()
        args += ["--data-binary", "@" + tf.name]
    try:
        r = subprocess.run(args + [BASE + path], capture_output=True, timeout=timeout + 10)
        out = r.stdout
        k = out.rfind(b"\n")
        code = int(out[k + 1:] or 0) if k >= 0 else 0
        b = out[:k] if k >= 0 else b""
        if code == 0:
            return 0, {"error": "curl: " + r.stderr.decode("utf-8", "ignore")[:200]}
        if raw and code == 200:
            return code, b
        try:
            return code, json.loads(b.decode("utf-8") or "{}")
        except Exception:
            return code, {"error": "http %d" % code}
    except Exception as e:
        return 0, {"error": "curl %s: %s" % (type(e).__name__, e)}
    finally:
        if tf:
            try:
                os.unlink(tf.name)
            except Exception:
                pass


def api(method, path, body=None, timeout=20, raw=False):
    """返回 (http 状态码, json 或 bytes)。连不上返回 (0, {"error": ...})。
    urllib 连不上（被掐、超时）或被出口挡（非工作台的 403）时换 curl 再试一次；交回结论这类请求工作台按任务号去重，重发安全。"""
    data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8") if method == "POST" else None
    code, r = _urllib(method, path, data, timeout, raw)
    if code == 0 or (code == 403 and not (isinstance(r, dict) and "ok" in r)):
        c2, r2 = _curl(method, path, data, timeout, raw)
        if c2:
            return c2, r2
    return code, r


def fetch_files(msgs):
    """把消息里的图片/文件下载到 inbox/files/，给每条加 local（本地路径列表）。"""
    import re
    os.makedirs(FILES, exist_ok=True)
    for m in msgs or []:
        names = re.findall(r"/api/chat/file/([0-9a-f]{32}\.[a-z0-9]+)", json.dumps(m))
        loc = []
        for n in names:
            p = os.path.join(FILES, n)
            if not os.path.exists(p):
                code, data = api("GET", "/api/agent/file/" + n, timeout=60, raw=True)
                if code == 200:
                    with open(p, "wb") as f:
                        f.write(data)
                else:
                    continue
            loc.append(p)
        if loc:
            m["local"] = loc
    return msgs


def die(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)
