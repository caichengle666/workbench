"""「今天 / 现在」以用户设备（手机 / PC 浏览器）系统时间为准（2026-12-06）。

用户原话：「不要固定 直接读取用户手机pc 的系统时间 这样最准确」。
- 上报：POST /api/device-tz {tz, offset}（登录 + X-WB + 同源），存 data/device_tz.json；GET 读回。
- 解析：IANA 名（zoneinfo）→ 上报的分钟偏移 → Asia/Shanghai（UTC+8）；偏移只认 -840..840。
- 服务端：util.user_now() / user_today()；首页首屏、待办到点提醒、日程 / 黄历 / 待办能力的 today 都跟着走。
- 浏览器：Playwright timezone_id 模拟设备时区 + page.clock 和 util._utcnow 一起平移时钟，验证北京凌晨与白天。
"""
import sys as _sys
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
_WB_TEST_STATE = _tempfile.mkdtemp(prefix="wb-test-state-")
_os.environ["WB_STATE_DIR"] = _WB_TEST_STATE
_atexit.register(_shutil.rmtree, _WB_TEST_STATE, True)

import datetime
import http.client
import json
import os
import re
import threading
import time
import unittest
from datetime import timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock

import app
from wbcore import calhub, todo_agent, todos, util

try:
    from zoneinfo import ZoneInfo
    ZoneInfo("America/Phoenix")
except Exception:   # 没 tzdata 的环境：用固定偏移算期望值（这几个时区都没有夏令时）
    ZoneInfo = None

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

FIXED = {"America/Phoenix": -420, "Asia/Shanghai": 480, "Pacific/Kiritimati": 840, "UTC": 0}
BJ_NIGHT = "2026-12-05T17:30:00"   # 北京 12-06 01:30（凌晨）
BJ_DAY = "2026-12-06T04:00:00"     # 北京 12-06 12:00（白天）
BJ_EVENING = "2026-12-06T12:00:00"   # 北京 12-06 20:00；UTC+14 已经是 12-07 02:00
MONTH_EDGE = "2026-12-01T03:00:00"   # 北京 12-01 11:00；Phoenix 还是 11-30 20:00（跨月）


def tzobj(name):
    if ZoneInfo is not None:
        return ZoneInfo(name)
    return timezone(timedelta(minutes=FIXED[name]))


class FakeUtc:
    """从 iso（UTC）开始、按真实流逝往前走的时钟，替换 util._utcnow。"""
    def __init__(self, iso):
        self.target = datetime.datetime.fromisoformat(iso).replace(tzinfo=timezone.utc)
        self.t0 = time.time()

    def __call__(self):
        return self.target + timedelta(seconds=time.time() - self.t0)

    def local(self, tz):
        return self().astimezone(tzobj(tz))


def clear_tz():
    try:
        os.remove(util.device_tz_file())
    except FileNotFoundError:
        pass


class DeviceTzUnitTest(unittest.TestCase):
    def setUp(self):
        clear_tz()
        self.addCleanup(clear_tz)

    def test_default_is_shanghai(self):
        fake = FakeUtc(BJ_NIGHT)
        with mock.patch.object(util, "_utcnow", fake), mock.patch.dict(os.environ, {"TZ": ""}):
            st = util.user_tz_state()
            self.assertEqual((st["source"], st["label"], st["reported"]), ("default", "Asia/Shanghai", None))
            self.assertEqual(st["offset"], 480)
            self.assertEqual(util.user_today(), "2026-12-06")
            self.assertEqual(util.user_now().hour, 1)
            self.assertEqual(util.user_tz_display(), "北京时间")
        self.assertEqual(util.bj_today(), (datetime.datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat())   # 旧函数还在、还是固定北京

    @unittest.skipUnless(ZoneInfo is not None, "缺 zoneinfo / tzdata")
    def test_default_follows_tz_env(self):
        """开源版：没上报时默认时区跟部署的 TZ 环境变量（compose.yaml / .env 的 TZ）；POSIX 串、认不得的名字退回 Asia/Shanghai。"""
        fake = FakeUtc(BJ_NIGHT)   # UTC 2026-12-05 17:30 = 凤凰城 10:30
        with mock.patch.object(util, "_utcnow", fake):
            with mock.patch.dict(os.environ, {"TZ": "America/Phoenix"}):
                st = util.user_tz_state()
                self.assertEqual((st["source"], st["tz"], st["label"], st["offset"]), ("default", "America/Phoenix", "America/Phoenix", -420))
                self.assertEqual(st["today"], "2026-12-05")
                self.assertEqual(util.user_today(), "2026-12-05")
                self.assertEqual(util.user_tz_display(), "America/Phoenix")
                self.assertIsNone(util.user_tz_env(), "没上报：子进程仍沿用服务进程 TZ")
            with mock.patch.dict(os.environ, {"TZ": ":Europe/Berlin"}):
                self.assertEqual(util.default_tz_name(), "Europe/Berlin")
            for bad in ("CST-8", "No/Such_Zone", "/etc/localtime", ""):
                with mock.patch.dict(os.environ, {"TZ": bad}):
                    self.assertEqual(util.default_tz_name(), "Asia/Shanghai", bad)
                    self.assertEqual(util.user_today(), "2026-12-06", bad)
            util.device_tz_save("Pacific/Kiritimati", 840)   # 上报过就以设备为准，TZ 环境变量不管
            with mock.patch.dict(os.environ, {"TZ": "America/Phoenix"}):
                self.assertEqual(util.user_tz_state()["source"], "zone")
                self.assertEqual(util.user_today(), "2026-12-06")

    def test_save_and_resolve_zone_offset_and_utc14(self):
        fake = FakeUtc(BJ_NIGHT)
        with mock.patch.object(util, "_utcnow", fake):
            changed, rec = util.device_tz_save("America/Phoenix", -420)
            self.assertTrue(changed)
            self.assertEqual((rec["tz"], rec["offset"]), ("America/Phoenix", -420))
            self.assertFalse(util.device_tz_save("America/Phoenix", -420)[0], "一样的不重写")
            self.assertEqual(util.user_today(), "2026-12-05")
            self.assertEqual(util.user_now().hour, 10)
            if ZoneInfo is not None:
                self.assertEqual(util.user_tz_state()["source"], "zone")
                self.assertEqual(util.user_tz_display(), "America/Phoenix")
            util.device_tz_save("Pacific/Kiritimati", 840)
            self.assertEqual(util.user_today(), "2026-12-06")
            self.assertEqual(util.user_now().hour, 7)
            util.device_tz_save("", 840)   # 浏览器取不到 IANA 名：只有偏移
            st = util.user_tz_state()
            self.assertEqual((st["source"], st["label"], st["offset"]), ("offset", "UTC+14:00", 840))
            self.assertEqual(util.user_now().hour, 7)
            util.device_tz_save("Asia/Shanghai", 480)
            self.assertEqual(util.user_today(), "2026-12-06")
            self.assertEqual(util.user_tz_display(), "北京时间")
        with open(util.device_tz_file(), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["tz"], "Asia/Shanghai")
        self.assertEqual(os.stat(util.device_tz_file()).st_mode & 0o777, 0o600)

    def test_zone_name_unresolvable_falls_back_to_offset_then_default(self):
        fake = FakeUtc(BJ_DAY)
        with mock.patch.object(util, "_utcnow", fake):
            util.device_tz_save("Mars/Olympus_Mons", -300)   # 形状合格、zoneinfo 不认识
            st = util.user_tz_state()
            self.assertEqual((st["source"], st["label"], st["tz"]), ("offset", "UTC-05:00", ""))
            self.assertEqual(util.user_now().hour, 23)
            self.assertEqual(util.user_today(), "2026-12-05")
            # 模拟 Python 3.9 缺 tzdata：任何名字都解析不了 → 用上报的偏移
            util.device_tz_save("America/Phoenix", -420)
            with mock.patch.object(util, "zone_for", lambda name: None):
                self.assertEqual(util.user_tz_resolve()[1], "offset")
                self.assertEqual(util.user_now().hour, 21)
                self.assertEqual(util.user_tz_label(), "UTC-07:00")
            # 文件坏了 / 字段不对 → 当没上报，北京
            with open(util.device_tz_file(), "w", encoding="utf-8") as f:
                f.write("{坏")
            self.assertEqual(util.user_tz_resolve()[1], "default")
            self.assertEqual(util.user_now().hour, 12)
            with open(util.device_tz_file(), "w", encoding="utf-8") as f:
                json.dump({"tz": "../etc", "offset": 99999}, f)
            self.assertIsNone(util.device_tz_load())
            self.assertEqual(util.user_today(), "2026-12-06")
            # 缺 tzdata 又没上报：默认也得是 UTC+8
            clear_tz()
            with mock.patch.object(util, "zone_for", lambda name: None):
                self.assertEqual(util.user_now().hour, 12)
                self.assertEqual(util.user_tz_state()["offset"], 480)

    def test_utc_guard_unit(self):
        """防指纹（Firefox resistFingerprinting / Tor）报 UTC：已存非 UTC 时区不覆盖；没存过照常保存。"""
        for name in ("UTC", "Etc/UTC", "Etc/GMT", "GMT", "Etc/UCT", "Universal", "Zulu", "etc/utc", "Etc/GMT+0", "GMT0"):
            self.assertTrue(util.is_utc_like(name, 0), name)
        self.assertTrue(util.is_utc_like("", 0))
        self.assertTrue(util.is_utc_like(None, 0))
        for name, off in (("", 480), ("Europe/London", 0), ("Asia/Shanghai", 480), ("Etc/GMT-8", 480), ("Africa/Abidjan", 0)):
            self.assertFalse(util.is_utc_like(name, off), (name, off))
        util.device_tz_save("Asia/Shanghai", 480)
        for tz in ("UTC", "Etc/GMT", "", "Etc/UTC", "Zulu"):
            changed, rec, ign = util.device_tz_report(tz, 0)
            self.assertEqual((changed, ign), (False, "utc_guard"), tz)
            self.assertEqual((rec["tz"], rec["offset"]), ("Asia/Shanghai", 480))
            self.assertEqual(util.device_tz_load()["tz"], "Asia/Shanghai", "不覆盖")
        with self.assertRaises(ValueError):   # 校验仍在防护之前
            util.device_tz_report("UTC", 900)
        changed, rec, ign = util.device_tz_report("America/Phoenix", -420)   # 其他时区照常覆盖
        self.assertEqual((changed, ign, rec["tz"]), (True, "", "America/Phoenix"))
        changed, rec, ign = util.device_tz_report("Europe/London", 0)   # 真实地区名偏移 0 不算 UTC 类
        self.assertEqual((changed, ign, util.device_tz_load()["tz"]), (True, "", "Europe/London"))
        clear_tz()
        changed, rec, ign = util.device_tz_report("UTC", 0)   # 没存过：照常保存
        self.assertEqual((changed, ign, util.device_tz_load()["tz"]), (True, "", "UTC"))
        changed, rec, ign = util.device_tz_report("Etc/GMT", 0)   # 已存的本身是 UTC 类：UTC 类之间照常更新
        self.assertEqual((changed, ign, util.device_tz_load()["tz"]), (True, "", "Etc/GMT"))
        clear_tz()
        changed, rec, ign = util.device_tz_report("", 0)
        self.assertEqual((changed, ign, util.device_tz_load()["offset"]), (True, "", 0))
        changed, rec, ign = util.device_tz_report("Asia/Shanghai", 480)   # 已存 UTC 类（偏移 0）→ 报真实时区照常覆盖
        self.assertEqual((changed, ign, util.device_tz_load()["tz"]), (True, "", "Asia/Shanghai"))

    def test_offset_bounds_and_bad_values(self):
        for off in (-840, 840, 0, 330, -570):
            util.device_tz_save("", off)
        for off in (-841, 841, 100000, True, False, 1.5, "480", None, [480]):
            with self.assertRaises(ValueError, msg=repr(off)):
                util.device_tz_save("Asia/Shanghai", off)
        for name in ("../../etc/passwd", "Asia/Shang hai", "a" * 70, "/Asia", "Asia//X", "<script>", 12):
            with self.assertRaises(ValueError, msg=repr(name)):
                util.device_tz_save(name, 480)
        self.assertEqual(util.device_tz_load()["offset"], -570, "不合格的不写")

    def test_plugin_child_tz_and_cron_clock(self):
        from wbcore.plugins import host
        with mock.patch.dict(os.environ, {"TZ": ""}):
            self.assertIsNone(util.user_tz_env())
            self.assertEqual(host._child_env("/tmp")["TZ"], "Asia/Shanghai", "没上报照旧")
            util.device_tz_save("America/Phoenix", -420)
            self.assertEqual(host._child_env("/tmp")["TZ"], "America/Phoenix")
            util.device_tz_save("", 840)
            self.assertEqual(host._child_env("/tmp")["TZ"], "<+1400>-14:00")
            util.device_tz_save("", -330)
            self.assertEqual(util.user_tz_env(), "<-0530>+05:30")
        # cron 用设备时区的「现在」：凤凰城 09:00 = UTC 16:00
        util.device_tz_save("America/Phoenix", -420)
        with mock.patch.object(util, "_utcnow", FakeUtc("2026-12-05T16:00:10")):
            self.assertTrue(host.cron_due("0 9 * * *", util.user_now().timetuple()))
            self.assertFalse(host.cron_due("0 0 * * *", util.user_now().timetuple()))

    def test_todo_reminder_uses_device_tz(self):
        clear_tz()
        with todos._file_lock(exclusive=True):
            todos._write_unlocked([])
        util.device_tz_save("America/Phoenix", -420)
        item = todos.todo_save({"title": "凤凰城上午九点", "due_date": "2026-12-05", "reminder_at": "2026-12-05T09:00"})
        sent = []

        def notify(text, key):
            sent.append(text)
            return True
        # 凤凰城 08:59（北京 23:59）：还没到
        with mock.patch.object(util, "_utcnow", FakeUtc("2026-12-05T15:59:00")):
            self.assertEqual(todos.dispatch_todo_reminders(notify), 0)
        # 北京 09:00 早过了，但设备时区凤凰城才 09:01 → 现在才发
        with mock.patch.object(util, "_utcnow", FakeUtc("2026-12-05T16:01:00")):
            self.assertEqual(todos.dispatch_todo_reminders(notify), 1)
        self.assertIn("提醒时间：2026-12-05 09:00（%s）" % util.user_tz_display(), sent[0])
        row = [r for r in todos.todos_load() if r["id"] == item["id"]][0]
        self.assertEqual(row["reminder_sent_at"], int(datetime.datetime(2026, 12, 5, 16, 1, tzinfo=timezone.utc).timestamp()))

    def test_agent_capabilities_report_device_today(self):
        util.device_tz_save("America/Phoenix", -420)
        with mock.patch.object(util, "_utcnow", FakeUtc(BJ_NIGHT)):
            code, out = calhub.tool_almanac({}, None)
            self.assertEqual((code, out["today"]), (200, "2026-12-05"))
            self.assertIn("timezone", out)
            code, out = calhub.tool_list({}, None)
            self.assertEqual(out["today"], "2026-12-05")
            code, out = todo_agent.tool_list({}, mock.Mock(agent="muse", caller="agent:muse"))
            self.assertEqual(out["today"], "2026-12-05")
            # 当天凌晨（凤凰城）建的算今天
            self.assertGreater(todos._today_start_ts(), 0)
            self.assertEqual(todos._today_start_ts(),
                             int(datetime.datetime(2026, 12, 5, 7, 0, tzinfo=timezone.utc).timestamp()))


class _Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.AUTH["is_default"] = False
        cls.token = "device-tz-test-session"
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_port
        cls.base = "http://127.0.0.1:%d" % cls.port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)
        app._SESSIONS.pop(cls.token, None)

    def setUp(self):
        clear_tz()
        self.addCleanup(clear_tz)
        with todos._file_lock(exclusive=True):
            todos._write_unlocked([])

    def req(self, method, path, body=None, auth=True, xwb=True, headers=None, raw=None):
        h = {"Connection": "close"}
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if xwb:
            h["X-WB"] = "1"
        if body is not None or raw is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = r.read()
        c.close()
        try:
            return r.status, json.loads(out)
        except Exception:
            return r.status, out.decode("utf-8", "replace")



class DeviceTzHttpTest(_Server):
    def test_report_api_auth_and_validation(self):
        self.assertEqual(self.req("POST", "/api/device-tz", {"tz": "UTC", "offset": 0}, auth=False)[0], 401)
        self.assertEqual(self.req("GET", "/api/device-tz", auth=False)[0], 401)
        self.assertEqual(self.req("POST", "/api/device-tz", {"tz": "UTC", "offset": 0}, xwb=False)[0], 403)
        self.assertEqual(self.req("GET", "/api/device-tz", xwb=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/device-tz", {"tz": "UTC", "offset": 0}, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.req("POST", "/api/device-tz", {"tz": "UTC", "offset": 0}, headers={"Origin": "https://evil.example"})[0], 403)
        for bad in ({"tz": "UTC"}, {"tz": "UTC", "offset": 900}, {"tz": "UTC", "offset": -841}, {"tz": "UTC", "offset": "0"},
                    {"tz": "UTC", "offset": True}, {"tz": "../x", "offset": 0}, {"tz": "UTC", "offset": 0, "x": 1}, [1]):
            st, out = self.req("POST", "/api/device-tz", bad)
            self.assertEqual(st, 400, (bad, out))
        self.assertIsNone(util.device_tz_load(), "不合格的一个都没存")
        self.assertEqual(self.req("POST", "/api/device-tz", raw=b'{"tz":"' + b"A" * 2000 + b'","offset":0}')[0], 413)
        st, out = self.req("POST", "/api/device-tz", {"tz": "America/Phoenix", "offset": -420},
                           headers={"Origin": self.base, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(st, 200, out)
        self.assertTrue(out["changed"])
        self.assertEqual(out["reported"]["tz"], "America/Phoenix")
        self.assertEqual(self.req("POST", "/api/device-tz", {"tz": "America/Phoenix", "offset": -420})[1]["changed"], False)
        st, out = self.req("GET", "/api/device-tz")
        self.assertEqual((st, out["ok"], out["label"], out["offset"]), (200, True, "America/Phoenix", -420))
        self.assertEqual(util.device_tz_load()["tz"], "America/Phoenix")
        # Agent 令牌（Bearer、无 cookie）不能报
        self.assertEqual(self.req("POST", "/api/device-tz", {"tz": "UTC", "offset": 0}, auth=False,
                                  headers={"Authorization": "Bearer x"})[0], 401)

    def test_utc_guard_http(self):
        """POST 报 UTC 类：已存 Asia/Shanghai → 200 + ignored=utc_guard，不覆盖；空 → 保存；Etc/GMT、偏移 0 同样；别的时区照常覆盖。"""
        clear_tz()
        self.addCleanup(clear_tz)
        st, out = self.req("POST", "/api/device-tz", {"tz": "UTC", "offset": 0})
        self.assertEqual(st, 200, out)
        self.assertTrue(out["changed"])
        self.assertNotIn("ignored", out)
        self.assertEqual(util.device_tz_load()["tz"], "UTC", "没存过时 UTC 也存")
        st, out = self.req("POST", "/api/device-tz", {"tz": "Asia/Shanghai", "offset": 480})
        self.assertEqual((st, out["changed"]), (200, True))
        self.assertNotIn("ignored", out)
        for body in ({"tz": "UTC", "offset": 0}, {"tz": "Etc/GMT", "offset": 0}, {"tz": "", "offset": 0}, {"tz": "Etc/UTC", "offset": 0}):
            st, out = self.req("POST", "/api/device-tz", body)
            self.assertEqual(st, 200, (body, out))
            self.assertEqual((out["ok"], out["changed"], out.get("ignored")), (True, False, "utc_guard"), body)
            self.assertEqual((out["reported"]["tz"], out["offset"], out["label"]), ("Asia/Shanghai", 480, "Asia/Shanghai"))
            self.assertEqual(util.device_tz_load()["tz"], "Asia/Shanghai")
        self.assertEqual(self.req("POST", "/api/device-tz", {"tz": "UTC", "offset": 900})[0], 400, "校验在防护之前")
        st, out = self.req("POST", "/api/device-tz", {"tz": "America/Phoenix", "offset": -420})
        self.assertEqual((st, out["changed"], out.get("ignored")), (200, True, None))
        self.assertEqual(util.device_tz_load()["tz"], "America/Phoenix")
        clear_tz()
        st, out = self.req("POST", "/api/device-tz", {"tz": "", "offset": 0})
        self.assertEqual((st, out["changed"], out.get("ignored")), (200, True, None))
        self.assertEqual(util.device_tz_load()["offset"], 0)

    def home(self):
        st, html = self.req("GET", "/?mode=home&_wb_player_frame=1", xwb=False)
        self.assertEqual(st, 200)
        m = re.search(r"window\.__CAL=(\{.*?\});</script>", html)
        meta = re.search(r'<meta name="wb-tz" content="([^"]*)">', html)
        self.assertTrue(m and meta, "首页要有 __CAL 和 wb-tz")
        return html, json.loads(m.group(1)), meta.group(1).split("|")

    def test_home_ssr_today_follows_reported_tz(self):
        cases = [("America/Phoenix", -420, BJ_NIGHT), ("America/Phoenix", -420, BJ_DAY), ("Asia/Shanghai", 480, BJ_NIGHT),
                 ("Asia/Shanghai", 480, BJ_DAY), ("Pacific/Kiritimati", 840, BJ_EVENING), ("", 840, BJ_EVENING),
                 ("America/Phoenix", -420, MONTH_EDGE)]
        for tz, off, at in cases:
            with self.subTest(tz=tz, off=off, at=at):
                clear_tz()
                fake = FakeUtc(at)
                expect = fake.local(tz or "Pacific/Kiritimati").date()
                with mock.patch.object(util, "_utcnow", fake):
                    self.assertEqual(self.req("POST", "/api/device-tz", {"tz": tz, "offset": off})[0], 200)
                    html, cal, meta = self.home()
                self.assertEqual(cal["today"], expect.isoformat())
                self.assertEqual((cal["month"]["y"], cal["month"]["m"]), (expect.year, expect.month))
                self.assertEqual(meta[0], str(off))
                self.assertEqual(meta[1], tz)
                self.assertEqual(meta[2], expect.isoformat())
                self.assertEqual(meta[3], "1")
                self.assertIn("%d月%d日 周%s" % (expect.month, expect.day, "一二三四五六日"[expect.weekday()]), html)   # 顶栏
                self.assertIn('class="today cal-pick" data-d="%d"' % expect.day, html)
                boot = json.loads(re.search(r'<script type="application/json" id="cdBoot">(.*?)</script>', html).group(1))
                self.assertEqual(boot["today"], expect.isoformat())

    def test_no_report_home_is_beijing(self):
        fake = FakeUtc(BJ_NIGHT)
        with mock.patch.object(util, "_utcnow", fake):
            html, cal, meta = self.home()
        self.assertEqual(cal["today"], "2026-12-06")
        self.assertEqual(meta, ["480", "", "2026-12-06", "1"])
        self.assertIn("本机时间", html)
        self.assertNotIn("按北京时间解释", html)


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class DeviceTzBrowserTest(_Server):
    """浏览器用 timezone_id 当「设备时区」，page.clock 和服务端 util._utcnow 平移到同一时刻。"""

    def run_device(self, tz, at, pre=None):
        clear_tz()
        if pre:   # 服务器已经记着别的设备的时区
            util.device_tz_save(*pre)
        fake = FakeUtc(at)
        local = fake.local(tz)
        expect = local.date()
        pre_day = fake.local(pre[0] if pre else "Asia/Shanghai").date().isoformat()   # 服务器出首屏时用的「今天」
        title = "设备当天的事 %s %s" % (tz, at)
        todos.todo_save({"title": title, "due_date": expect.isoformat()})
        tomorrow = expect + timedelta(days=1)
        self.assertEqual(self.req("POST", "/api/countdowns/save", {"hidden": [], "items": [
            {"name": "设备今天", "date": expect.isoformat()}, {"name": "设备明天", "date": tomorrow.isoformat()}]})[0], 200)
        with mock.patch.object(util, "_utcnow", fake), sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            try:
                ctx = browser.new_context(viewport={"width": 1280, "height": 900}, timezone_id=tz)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
                page = ctx.new_page()
                page.clock.install(time=fake())
                page.goto(self.base + "/?mode=home&_wb_player_frame=1", wait_until="domcontentloaded")
                end = time.time() + 15
                while time.time() < end and (util.device_tz_load() or {}).get("tz") != tz:
                    time.sleep(0.1)
                rec = util.device_tz_load()
                self.assertEqual((rec["tz"], rec["offset"]), (tz, int(local.utcoffset().total_seconds() // 60)), "设备时区要报上来")
                # 首屏是按旧时区（服务器上次记的）画的、和本机今天不同 → 报完重载一次；等页面稳定（meta 的今天 = 本机今天）
                ssr_old = pre_day
                end = time.time() + 15
                meta_day = None
                while time.time() < end:
                    try:
                        page.wait_for_load_state("domcontentloaded")
                        meta_day = page.evaluate("document.querySelector('meta[name=\"wb-tz\"]').content.split('|')[2]")
                        if meta_day == expect.isoformat() or meta_day == ssr_old == expect.isoformat():
                            break
                    except Exception:
                        pass
                    time.sleep(0.1)
                if ssr_old != expect.isoformat():
                    self.assertEqual(meta_day, expect.isoformat(), "首屏日期不对时应重载一次")
                page.wait_for_function("!!window.WBC", timeout=15000)   # 机器忙时重载后的新页面可能还没跑到 wb-common.js
                self.assertEqual(page.evaluate("WBC.ymd()"), expect.isoformat())
                if not page.locator("#calTable").is_visible():
                    page.locator("#moreH").click(timeout=5000)
                page.wait_for_function(
                    "(function(){var t=document.querySelector('#calTable td.today');var h=document.getElementById('calTitle');"
                    "return !!t&&t.getAttribute('data-d')===%r&&!!h&&h.textContent===%r;})()"
                    % (str(expect.day), "%d年%d月" % (expect.year, expect.month)), timeout=15000)
                self.assertEqual(page.locator("#calTable td.today").count(), 1)
                # 倒计时按本机今天算
                page.wait_for_function("document.getElementById('cdRows').textContent.indexOf('设备今天就是今天')>=0", timeout=10000)
                self.assertIn("设备明天1天", page.locator("#cdRows").inner_text().replace("\n", "").replace(" ", ""))
                # 弹窗：点「今天」那格，当天待办弹窗日期 = 设备今天，事项在里面
                page.locator("#calTable td.today").click()
                page.wait_for_function("document.getElementById('calTodoDate').textContent.trim()===%r" % expect.isoformat(), timeout=10000)
                self.assertTrue(page.locator("#calDayTodoDialog").evaluate("el => el.open"))
                page.locator("#calTodoList").get_by_text(title).wait_for(timeout=10000)
                page.keyboard.press("Escape")
                # 再打开一次：服务器已知设备时区，首屏（SSR）就是设备的今天
                page.reload(wait_until="domcontentloaded")
                meta = page.evaluate("document.querySelector('meta[name=\"wb-tz\"]').content").split("|")
                self.assertEqual(meta[1:3], [tz, expect.isoformat()])
                self.assertEqual(page.evaluate("window.__CAL.today"), expect.isoformat())
                self.assertIn("%d月%d日" % (expect.month, expect.day), page.locator("header.topbar").inner_text())
                page.screenshot(path="/tmp/devtz-%s-%s.png" % (tz.replace("/", "_"), at[:13]))
            finally:
                browser.close()
        return expect

    def test_browser_phoenix_beijing_night_and_day(self):
        self.assertEqual(self.run_device("America/Phoenix", BJ_NIGHT).isoformat(), "2026-12-05")   # 北京凌晨，凤凰城前一天上午
        self.assertEqual(self.run_device("America/Phoenix", BJ_DAY).isoformat(), "2026-12-05")     # 北京中午，凤凰城前一天晚上

    def test_browser_shanghai_night_and_day(self):
        self.assertEqual(self.run_device("Asia/Shanghai", BJ_NIGHT).isoformat(), "2026-12-06")
        self.assertEqual(self.run_device("Asia/Shanghai", BJ_DAY).isoformat(), "2026-12-06")

    def test_browser_utc14_and_device_switch(self):
        self.assertEqual(self.run_device("Pacific/Kiritimati", BJ_EVENING).isoformat(), "2026-12-07")   # 比北京早一天
        # 另一台设备（北京）之前报过：以最近上报为准，这台打开后改成它的时区
        self.assertEqual(self.run_device("Pacific/Kiritimati", BJ_NIGHT, pre=("Asia/Shanghai", 480)).isoformat(), "2026-12-06")

    def test_browser_month_edge(self):
        self.assertEqual(self.run_device("America/Phoenix", MONTH_EDGE).isoformat(), "2026-11-30")


if __name__ == "__main__":
    unittest.main()
