"""测试包。

扩展包（docs/PLUGIN_DEV.md §21）的测试用仓库里的中性示例扩展包 docs/examples/ext-demo/：
这里提供打包 / 安装的小工具，测试自己决定装到哪里（不会自动给每个测试进程装）。
"""
import hashlib as _hashlib
import importlib.util as _ilu
import io as _io
import json as _json
import os as _os
import zipfile as _zipfile

REPO_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
EXT_DEMO = _os.path.join(REPO_ROOT, "docs", "examples", "ext-demo")


def ext_demo_build():
    """docs/examples/ext-demo/build.py 当模块用（目录名带 -，不能直接 import）。"""
    spec = _ilu.spec_from_file_location("ext_demo_build", _os.path.join(EXT_DEMO, "build.py"))
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def ext_demo_zip(version=None, mutate=None):
    """示例扩展包 zip 的字节（和 build.py 打出来的一样）；mutate(data) 可以改文件内容（路径 -> 字节）后重新算清单。"""
    b = ext_demo_build()
    bundle, data = b.build_bundle(version)
    if mutate:
        mutate(data)
        bundle["files"] = [{"path": p, "size": len(v), "sha256": _hashlib.sha256(v).hexdigest()} for p, v in sorted(data.items())]
    buf = _io.BytesIO()
    with _zipfile.ZipFile(buf, "w", _zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bundle.json", _json.dumps(bundle, ensure_ascii=False))
        for p in sorted(data):
            zf.writestr(p, data[p])
    return buf.getvalue()


def install_ext_demo(dest):
    """把示例扩展包直接装进扩展包目录 dest（和 `build.py --install` 一样）。返回 bundle。"""
    b = ext_demo_build()
    bundle, data = b.build_bundle()
    b.install_dir(bundle, data, dest)
    return bundle


# ---- 浏览器用例的「北京时区」（2026-12-06）----
# 同日稍后（分支 device-tz）：「今天」改成以用户设备时区为准（wbcore/util.py user_today / user_now，没上报 = 默认时区：TZ 环境变量，没设 = Asia/Shanghai），
# 首页日历不再用进程本地 date.today()，所以进程 TZ 已经不影响结果；beijing_local_tz() 留着不删（无害，旧用例还套着）。
# 浏览器用例仍传 timezone_id=BROWSER_TZ：设备报 Asia/Shanghai，和 bj_today() 一致。多时区用例见 tests/test_device_tz.py。
# 生产服务以 TZ=Asia/Shanghai 运行（systemd / compose），首页日历「今天」用的是进程本地日期 date.today()；
# 待办 / 倒计时等用固定 UTC+8 的 wbcore.util.bj_today()。生产里两者恒相同，但沙箱 / CI 进程是 UTC，
# 北京 0~8 点日历的「今天」比 bj_today() 早一天，浏览器用例就找不到当天的待办。
# 浏览器用例用 BEIJING_TZ 包住：进程本地时区临时设为北京（模拟生产服务），浏览器上下文传
# timezone_id=BROWSER_TZ（模拟用户手机）。用 POSIX 写法 "CST-8"，没有 tzdata 也生效。
import contextlib as _contextlib
import time as _time

BROWSER_TZ = "Asia/Shanghai"


class _BeijingLocalTZ(_contextlib.ContextDecorator):
    def __enter__(self):
        self._old = _os.environ.get("TZ")
        _os.environ["TZ"] = "CST-8"
        _time.tzset()
        return self

    def __exit__(self, *exc):
        if self._old is None:
            _os.environ.pop("TZ", None)
        else:
            _os.environ["TZ"] = self._old
        _time.tzset()
        return False


def beijing_local_tz():
    """上下文管理器 / 装饰器：期间进程本地时区为北京（UTC+8），结束后恢复。"""
    return _BeijingLocalTZ()
