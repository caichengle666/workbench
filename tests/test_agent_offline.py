"""Agent 掉线判定：用过值班长轮询的 Agent 断线后几分钟内变灰，不再等 45 分钟。"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import json
import os
import shutil
import tempfile
import time
import unittest
from datetime import datetime

_STATE = tempfile.mkdtemp(prefix="wb-offline-")
os.environ["WB_STATE_DIR"] = _STATE

import app  # noqa: E402,F401
from wbcore import agent as ag  # noqa: E402


class FakeAQ:
    def __init__(self, status=None, online=None):
        self._s, self._o = status or {}, online or []

    def status(self):
        return self._s

    def online(self):
        return self._o


class AgentOfflineTest(unittest.TestCase):
    def setUp(self):
        self.bus = tempfile.mkdtemp(prefix="wb-bus-")
        self.orig = (ag.AQ, ag.BUS_DIR, ag.agent_live)
        ag.BUS_DIR = self.bus
        ag.agent_live = lambda aid: False
        self.aid = [a[0] for a in ag.CHAT_AGENTS if a[0] not in ("muse", "muse-1")][0]

    def tearDown(self):
        ag.AQ, ag.BUS_DIR, ag.agent_live = self.orig
        shutil.rmtree(self.bus, ignore_errors=True)

    def _json(self, ago):
        os.makedirs(os.path.join(self.bus, self.aid), exist_ok=True)
        ts = datetime.fromtimestamp(time.time() - ago).astimezone().isoformat(timespec="seconds")
        with open(os.path.join(self.bus, self.aid, "status.json"), "w", encoding="utf-8") as f:
            json.dump({"last_seen": ts, "via": "stream"}, f)

    def _st(self):
        return next(a for a in ag.chat_agent_status() if a["id"] == self.aid)

    def test_duty_agent_dropped_is_offline_quickly(self):
        self._json(600)  # 10 分钟前的心跳，以前要 45 分钟才算离线
        ag.AQ = FakeAQ({self.aid: {"last_seen": int(time.time() - 600)}}, [])
        st = self._st()
        self.assertEqual(st["status"], "offline")
        self.assertIn("上次在线", st["statusText"])

    def test_duty_agent_online_is_live(self):
        ag.AQ = FakeAQ({self.aid: {"last_seen": int(time.time())}}, [{"agent": self.aid}])
        self.assertEqual(self._st()["status"], "live")

    def test_recent_heartbeat_not_offline(self):
        self._json(30)
        ag.AQ = FakeAQ({self.aid: {"last_seen": int(time.time() - 400)}}, [])
        self.assertNotEqual(self._st()["status"], "offline")

    def test_stale_status_json_offline_after_3min(self):
        self._json(200)
        ag.AQ = FakeAQ({}, [])
        self.assertEqual(self._st()["status"], "offline")

    def test_never_seen_agent_unchanged(self):
        ag.AQ = FakeAQ({}, [])
        self.assertEqual(self._st()["status"], "offline")  # 没有 status.json → 未见心跳


def tearDownModule():
    shutil.rmtree(_STATE, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
