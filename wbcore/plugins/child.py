"""插件子进程：内核每次调用自定义插件时用 `python3 -I wbcore/plugins/child.py` 起一个，跑完就退出。

不要 import 工作台的任何模块（这里是独立进程，看不到工作台的内存、会话和密钥）。
协议（一行一个 JSON，UTF-8）：
  内核 → 子进程 第 1 行：{"pid", "path", "data_dir", "entry": "handle"|"run", "action": 能力全名, "params": 参数}
  子进程 → 内核：{"rpc": "store.get", "args": [...]}   内核回 {"result": ...} 或 {"error": "..."}
  子进程 → 内核 最后一行：{"done": 返回值} 或 {"fail": "类型：说明", "tb": "最后几行 traceback"}
ctx.call / ctx.emit 也是 rpc：内核按 plugin:<id> 身份转给能力注册表 / 事件总线（权限、超时、频率限制都在内核那边）。
插件里的 print() 被转到 stderr（内核收进插件日志），不会弄乱协议。
"""
import importlib.util
import json
import os
import sys
import traceback

_IN = sys.stdin
_OUT = None


def _send(obj):
    _OUT.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")
    _OUT.flush()


def _rpc(method, *args):
    _send({"rpc": method, "args": list(args)})
    line = _IN.readline()
    if not line:
        os._exit(3)   # 内核没了（超时被杀/工作台重启），直接退出
    r = json.loads(line)
    if "error" in r:
        raise RuntimeError(r["error"])
    return r.get("result")


class _Store(object):
    def get(self, key, default=None):
        v = _rpc("store.get", str(key))
        return default if v is None else v

    def set(self, key, value):
        json.dumps(value, ensure_ascii=False)   # 不能转 JSON 的值在插件这边就报错
        _rpc("store.set", str(key), value)

    def delete(self, key):
        _rpc("store.delete", str(key))

    def keys(self):
        return _rpc("store.keys") or []


class Ctx(object):
    """和内核 pluginhost.Ctx 同名同参；每个方法都转给内核去办。"""

    def __init__(self, pid):
        self.id = pid
        self.api_version = 2
        self.store = _Store()

    def log(self, msg):
        _rpc("log", str(msg))

    def setting(self, name):
        return _rpc("setting", str(name))

    def data(self, name):
        return _rpc("data", str(name))

    def notify(self, text, agent=None):
        return bool(_rpc("notify", str(text or ""), agent))

    def http_get(self, url, timeout=10, headers=None):
        return _rpc("http_get", str(url), timeout, headers or {})

    def call(self, name, args=None):
        """按能力名调用别的能力，返回 dict（失败是 {"ok": False, "error", "msg"}），都带 "status"。"""
        return _rpc("call", str(name), args if isinstance(args, dict) else {})

    def emit(self, name, payload=None, dedupe_key=None):
        """发 manifest emits 里声明的事件；返回事件 id，被拒返回 None。"""
        return _rpc("emit", str(name), payload if isinstance(payload, dict) else {}, dedupe_key)


def main():
    global _OUT
    for f in (sys.stdin, sys.stderr):
        try:
            f.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    _OUT = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)            # 插件就算直接写 fd 1 也只会进日志
    sys.stdout = sys.stderr
    try:
        req = json.loads(_IN.readline())
        pid, path = req["pid"], req["path"]
        os.makedirs(req["data_dir"], exist_ok=True)
        os.chdir(req["data_dir"])
        sys.path.insert(0, path)   # 插件目录里的辅助模块可以直接 import
        spec = importlib.util.spec_from_file_location("wbplugin_" + pid, os.path.join(path, "plugin.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, req["entry"], None)
        if not callable(fn):
            raise AttributeError("plugin.py 里没有 %s()" % req["entry"])
        ctx = Ctx(pid)
        r = fn(ctx, req.get("action"), req.get("params") or {}) if req["entry"] == "handle" else fn(ctx)
        _send({"done": r})
    except BaseException as ex:   # noqa: B902  SystemExit 等也要报回去
        tb = traceback.format_exc().strip().splitlines()[-6:]
        name = type(ex).__name__
        if isinstance(ex, SystemExit):
            msg = "插件调用了退出（%s）" % (ex.code,)
        else:
            msg = str(ex)[:300]
        try:
            _send({"fail": "%s：%s" % (name, msg), "tb": "\n".join(tb)[-1500:]})
        except Exception:
            pass


if __name__ == "__main__":
    main()
