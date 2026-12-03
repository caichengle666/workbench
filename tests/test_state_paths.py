"""容器运行数据目录重定向回归测试。"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 运行数据一律写临时目录，必须在 import app / wbcore 之前设好，测试不往仓库根目录写 auth.json、chat/ 等（L6）
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
_WB_TEST_STATE = _tempfile.mkdtemp(prefix="wb-test-state-")
_os.environ["WB_STATE_DIR"] = _WB_TEST_STATE
_atexit.register(_shutil.rmtree, _WB_TEST_STATE, True)
import json
import os
import subprocess
import sys
import shutil
import tempfile
import time
import unittest


ROOT = str(REPO_ROOT)
STARTED = time.time()


class StatePathsTest(unittest.TestCase):
    def test_runtime_paths_follow_state_dir_but_code_stays_in_repository(self):
        with tempfile.TemporaryDirectory(prefix="wb-state-paths-") as state:
            env = os.environ.copy()
            env["WB_STATE_DIR"] = state
            env["WB_PASSWORD"] = "Test-pass-123"
            code = r'''
import json, os
import wbcore
from wbcore import agent, apikeys, auth, background, chat, cncal, config, mindmap, notes, player, todos, weather, work_records
from wbcore.plugins import packs as ext, host as pluginhost, drafts as plugindraft
paths = {
    "state": config.STATE_DIR,
    "instance": config.INSTANCE_FILE,
    "cache": config.CACHE_DIR,
    "auth": auth.AUTH_FILE,
    "sessions": auth.SESS_FILE,
    "agent_tokens": chat.AGENT_TOKENS_FILE,
    "chat": chat.CHAT_DIR,
    "agent_bus": chat.BUS_DIR,
    "public_url": agent.PUBLIC_URL_FILE,
    "background": background.BG_DIR,
    "notes": notes.NOTES_FILE,
    "todos": todos.TODOS_FILE,
    "work_records": work_records.WORK_RECORDS_FILE,
    "mindmap": mindmap.MINDMAP_FILE,
    "weather_key": weather.QW_KEY_FILE,
    "navidrome": player.NAVIDROME_FILE,
    "countdowns": cncal._cd_file(),
    "pack_state": ext._state_file(),
    "pack_settings": ext._settings_file(),
    "user_plugins": pluginhost._plugins_dir(),
    "plugin_data": pluginhost._data_root(),
    "plugin_enable_state": pluginhost._state_file(),
    "plugin_settings": pluginhost._pdata("sample", "settings.json"),
    "plugin_store": pluginhost._pdata("sample", "store.json"),
    "plugin_draft_code": plugindraft._root(),
    "plugin_draft_tasks": plugindraft._tasks_file(),
    "plugin_draft_data": plugindraft._ddir("sample"),
    "plugin_versions": plugindraft._vdir("sample"),
    "plugin_trash": plugindraft._trash_root(),
    "key_file": os.path.join(config.STATE_DIR, "notes_wx_secret"),
    "pack_code": ext.packs_dir(),
}
print(json.dumps(paths))
'''
            result = subprocess.run(
                [sys.executable, "-c", code], cwd=ROOT, env=env,
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            paths = json.loads(result.stdout.strip().splitlines()[-1])
            for name, path in paths.items():
                if name == "pack_code":
                    self.assertEqual(path, os.path.join(ROOT, "packs"))
                else:
                    self.assertTrue(path == state or path.startswith(state + os.sep), (name, path, state))
            self.assertTrue(os.path.isfile(os.path.join(state, "auth.json")))
            self.assertTrue(os.path.isfile(os.path.join(state, "workbench.json")))

    def test_custom_plugin_paths_keep_legacy_layout_when_state_root_is_repository(self):
        code = r'''
import json, os
from wbcore import config
from wbcore.plugins import packs as ext, host as pluginhost, drafts as plugindraft
pluginhost.BASE = config.BASE
paths = {
    "state": pluginhost._state_root(),
    "plugins": pluginhost._plugins_dir(),
    "plugin_data": pluginhost._data_root(),
    "draft_code": plugindraft._root(),
    "draft_data": plugindraft._ddir("sample"),
    "packs": ext.packs_dir(),
}
print(json.dumps(paths))
'''
        # 不设 WB_STATE_DIR 时运行数据落在代码根目录：在临时代码副本里验证，不往真仓库根目录写 auth.json 等（L6）
        with tempfile.TemporaryDirectory(prefix="wb-legacy-root-") as tmp:
            root = os.path.join(tmp, "repo")
            runtime = {".git", "__pycache__", "state", "data", "chat", "cache", "history", "bg_archive", "agent-bus",
                       "plugins", "plugins_draft", "auth.json", "sessions.json", "agent_tokens.json", "workbench.json"}
            shutil.copytree(ROOT, root, ignore=lambda d, names: [n for n in names if d == ROOT and n in runtime
                                                                 or n == "__pycache__"])
            env = os.environ.copy()
            env.pop("WB_STATE_DIR", None)
            result = subprocess.run([sys.executable, "-c", code], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            paths = json.loads(result.stdout.strip().splitlines()[-1])
            self.assertEqual(paths["state"], root)
            self.assertEqual(paths["plugins"], os.path.join(root, "plugins"))
            self.assertEqual(paths["plugin_data"], os.path.join(root, "data"))
            self.assertEqual(paths["draft_code"], os.path.join(root, "plugins_draft"))
            self.assertEqual(paths["draft_data"], os.path.join(root, "data", "plugins_draft", "sample"))
            self.assertEqual(paths["packs"], os.path.join(root, "packs"))
            self.assertTrue(os.path.isfile(os.path.join(root, "auth.json")))
        for name in ("auth.json", "workbench.json", "agent_tokens.json"):
            self.assertFalse(os.path.exists(os.path.join(ROOT, name)) and os.path.getmtime(os.path.join(ROOT, name)) > STARTED,
                             "测试不应往仓库根目录写 %s" % name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
