"""实例配置损坏保护与 app.API_KEYS 兼容导出的回归测试。"""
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
import os
import tempfile
import unittest

import app
from wbcore import apikeys, config


class InstanceConfigTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="wb-config-test-")
        self.old_path = config.INSTANCE_FILE
        config.INSTANCE_FILE = os.path.join(self.temp.name, "workbench.json")

    def tearDown(self):
        config.INSTANCE_FILE = self.old_path
        self.temp.cleanup()

    def assert_rejected_without_mutation(self, content, expected):
        with open(config.INSTANCE_FILE, "wb") as stream:
            stream.write(content)
        with open(config.INSTANCE_FILE, "rb") as stream:
            before = stream.read()
        with self.assertRaises(config.InstanceConfigError) as caught:
            config._load_instance()
        self.assertIn(expected, str(caught.exception))
        self.assertIn("原文件已保留", str(caught.exception))
        with open(config.INSTANCE_FILE, "rb") as stream:
            self.assertEqual(stream.read(), before)

    def test_malformed_json_is_not_silently_replaced_by_generic_defaults(self):
        self.assert_rejected_without_mutation(b'{"title": ', "读取失败")

    def test_non_object_root_is_diagnosed_and_preserved(self):
        self.assert_rejected_without_mutation(b'["not", "an object"]', "根节点")
        self.assert_rejected_without_mutation(b'null', "根节点")

    def test_invalid_known_field_is_diagnosed_and_preserved(self):
        self.assert_rejected_without_mutation(b'{"packs": "notes"}', "packs")

    def test_valid_config_keeps_existing_behavior(self):
        with open(config.INSTANCE_FILE, "w", encoding="utf-8") as stream:
            stream.write('{"title":"自定义工作台","packs":[],"quick_links":[]}')
        instance, existed = config._load_instance()
        self.assertTrue(existed)
        self.assertEqual(instance["title"], "自定义工作台")
        self.assertEqual(instance["packs"], [])

    def test_app_api_keys_keeps_legacy_five_column_shape(self):
        self.assertEqual(app.API_KEYS, apikeys.API_KEYS)
        self.assertTrue(app.API_KEYS)
        self.assertTrue(all(isinstance(row, tuple) and len(row) == 5 for row in app.API_KEYS))
        ids = {row[0] for row in app.API_KEYS}
        from packs.notes import wechat
        self.assertTrue({wechat.APPID_KEY, wechat.SECRET_KEY}.issubset(ids))


if __name__ == "__main__":
    unittest.main(verbosity=2)
