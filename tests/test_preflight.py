#!/usr/bin/env python3
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = str(REPO_ROOT)
MODULE = os.path.join(HERE, "wbcore", "preflight.py")


LEGACY_FIXTURE = {
    "marks": ["legacy_token", "history/prices.json"],
    "env": ["WB_LEGACY_KEY"],
    "instance": {"title": "旧实例", "short_name": "旧实例", "packs": ["alpha", "beta", "gamma"],
                 "quick_links": [], "services": []},
}


class PreflightTest(unittest.TestCase):
    def clean_env(self):
        env = os.environ.copy()
        for key in list(env):
            if key.startswith("WB_"):
                env.pop(key)
        return env

    def make_root(self):
        root = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(root.name, "packs"))
        for pid in ("alpha", "beta", "gamma"):
            pack = os.path.join(root.name, "packs", pid)
            os.makedirs(pack)
            with open(os.path.join(pack, "pack.py"), "w", encoding="utf-8") as stream:
                stream.write("# fixture\n")
        # 开源版不带老部署样板：这里写一份测试用的（迁移机制本身仍在 wbcore/config.py、wbcore/preflight.py）
        self.write_json(os.path.join(root.name, "packs", "legacy_instance.json"), LEGACY_FIXTURE)
        return root

    def load(self, root, environ=None):
        from importlib.util import spec_from_file_location, module_from_spec
        spec = spec_from_file_location("preflight_standalone", MODULE)
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.inspect(root, {} if environ is None else environ)

    def strict(self, root, environ=None):
        from importlib.util import spec_from_file_location, module_from_spec
        spec = spec_from_file_location("preflight_strict_standalone", MODULE)
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.inspect_compatibility(root, {} if environ is None else environ)

    def write_json(self, path, value):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)

    def read_bytes(self, path):
        with open(path, "rb") as stream:
            return stream.read()

    def manifest(self, pid, **extra):
        value = {"id": pid, "name": "配置插件", "desc": "测试用", "version": "1.0", "api_version": 2}
        value.update(extra)
        return value

    def test_missing_generic_has_no_signals_and_does_not_write(self):
        root = self.make_root()
        try:
            before = sorted(os.listdir(root.name))
            result = self.load(root.name, {})
            self.assertEqual(result["status"], "generic")
            self.assertEqual(result["signals"], {"marks": [], "env": []})
            self.assertFalse(os.path.exists(os.path.join(root.name, "workbench.json")))
            self.assertEqual(before, sorted(os.listdir(root.name)))
        finally:
            root.cleanup()

    def test_mark_and_environment_signals_report_names_only(self):
        root = self.make_root()
        try:
            os.makedirs(os.path.join(root.name, "history"))
            with open(os.path.join(root.name, "history", "prices.json"), "w") as stream:
                stream.write("unchanged")
            result = self.load(root.name, {"WB_LEGACY_KEY": "secret-value"})
            self.assertEqual(result["status"], "legacy")
            self.assertEqual(result["signals"], {"marks": ["history/prices.json"], "env": ["WB_LEGACY_KEY"]})
            self.assertNotIn("secret-value", json.dumps(result))
        finally:
            root.cleanup()

    def test_wb_state_dir_redirects_runtime_preflight_data(self):
        root = self.make_root()
        state = tempfile.TemporaryDirectory()
        try:
            self.write_json(os.path.join(state.name, "workbench.json"),
                            {"title": "Mounted instance", "packs": ["alpha", "beta", "gamma"]})
            plugin = os.path.join(state.name, "plugins", "settings_only")
            os.makedirs(plugin)
            self.write_json(os.path.join(plugin, "manifest.json"), self.manifest(
                "settings_only", settings=[{"name": "endpoint", "type": "text"}], menu=False))
            self.write_json(os.path.join(state.name, "data", "plugins_state.json"),
                            {"enabled": {"settings_only": {"version": "1.0"}}})

            env = {"WB_STATE_DIR": state.name}
            first_start = self.load(root.name, env)
            self.assertEqual(first_start["status"], "configured")
            result = self.strict(root.name, env)
            self.assertTrue(result["ok"], result["blockers"])
            self.assertEqual(result["plugins"]["compatible"], ["settings_only"])
            self.assertTrue(result["runtime_state_present"])
            self.assertFalse(os.path.exists(os.path.join(root.name, "workbench.json")))
        finally:
            state.cleanup()
            root.cleanup()

    def test_configured_and_malformed(self):
        root = self.make_root()
        try:
            path = os.path.join(root.name, "workbench.json")
            with open(path, "wb") as stream:
                stream.write(b'{"title":"keep", "_from":"generic"}\n')
            with open(path, "rb") as stream:
                before = stream.read()
            result = self.load(root.name, {"WB_LEGACY_KEY": "secret"})
            self.assertEqual(result["status"], "configured")
            with open(path, "rb") as stream:
                self.assertEqual(stream.read(), before)
            with open(path, "wb") as stream:
                stream.write(b"not json")
            with open(path, "rb") as stream:
                before = stream.read()
            result = self.load(root.name, {"WB_LEGACY_KEY": "secret"})
            self.assertEqual(result["status"], "malformed")
            self.assertIn("明确报错", result["action"])
            self.assertNotIn("通用默认配置启动", result["action"])
            with open(path, "rb") as stream:
                self.assertEqual(stream.read(), before)
        finally:
            root.cleanup()

    def test_cli_json_and_human_report(self):
        root = self.make_root()
        try:
            with open(os.path.join(root.name, "legacy_token"), "w") as stream:
                stream.write("token")
            output = subprocess.check_output([sys.executable, MODULE, "--root", root.name, "--json"],
                                             text=True, env=self.clean_env())
            result = json.loads(output)
            self.assertEqual(result["status"], "legacy")
            self.assertEqual(result["signals"]["marks"], ["legacy_token"])
            text = subprocess.check_output([sys.executable, MODULE, "--root", root.name],
                                           text=True, env=self.clean_env())
            self.assertIn("legacy_token", text)
            self.assertIn("只读", text)
        finally:
            root.cleanup()

    def test_strict_allows_approved_example_retirement_and_preserves_instance_data(self):
        root = self.make_root()
        try:
            config_path = os.path.join(root.name, "workbench.json")
            self.write_json(config_path, {"_from": "legacy", "title": "工作台",
                                          "packs": ["alpha", "beta", "gamma"],
                                          "city": {"name": "北京", "lat": 39.9, "lon": 116.4}})
            state_path = os.path.join(root.name, "data", "plugins_state.json")
            self.write_json(state_path, {"enabled": {"example": {"version": "1.0"}},
                                         "packs": {"alpha": True, "beta": True, "gamma": True}})
            sample = os.path.join(root.name, "plugins", "example")
            os.makedirs(sample)
            self.write_json(os.path.join(sample, "manifest.json"), self.manifest("example"))
            with open(os.path.join(sample, "plugin.py"), "w", encoding="utf-8") as stream:
                stream.write("# approved for retirement\n")
            data_path = os.path.join(root.name, "data", "plugins", "example", "store.json")
            self.write_json(data_path, {"keep": "untouched"})
            before_config = self.read_bytes(config_path)
            before_data = self.read_bytes(data_path)

            result = self.strict(root.name)
            self.assertTrue(result["ok"], result["blockers"])
            self.assertEqual(result["config"]["status"], "valid")
            self.assertEqual(result["plugins"]["retired"], ["example"])
            self.assertEqual(result["plugins"]["retired_active"], ["example"])
            self.assertIn("data/plugins/example", result["retirement_note"])
            self.assertEqual(self.read_bytes(config_path), before_config)
            self.assertEqual(self.read_bytes(data_path), before_data)
        finally:
            root.cleanup()

    def test_strict_blocks_invalid_config_without_modifying_it(self):
        root = self.make_root()
        try:
            path = os.path.join(root.name, "workbench.json")
            with open(path, "wb") as stream:
                stream.write(b'{"title":"valid-looking", "brief_hour":24}\n')
            before = self.read_bytes(path)
            result = self.strict(root.name)
            self.assertFalse(result["ok"])
            self.assertEqual(result["config"]["status"], "invalid")
            self.assertTrue(any("brief_hour" in item for item in result["blockers"]))
            self.assertEqual(self.read_bytes(path), before)
        finally:
            root.cleanup()

    def test_strict_malformed_packs_is_reported_instead_of_crashing(self):
        root = self.make_root()
        try:
            self.write_json(os.path.join(root.name, "workbench.json"), {"packs": [{"unexpected": "object"}]})
            result = self.strict(root.name)
            self.assertFalse(result["ok"])
            self.assertEqual(result["config"]["status"], "invalid")
        finally:
            root.cleanup()

    def test_strict_allows_manifest_only_plugin_but_blocks_other_python_code(self):
        root = self.make_root()
        try:
            self.write_json(os.path.join(root.name, "workbench.json"), {"packs": ["alpha", "beta", "gamma"]})
            plugin = os.path.join(root.name, "plugins", "settings_only")
            os.makedirs(plugin)
            self.write_json(os.path.join(plugin, "manifest.json"), self.manifest(
                "settings_only", settings=[{"name": "endpoint", "type": "text"}], menu=False))
            self.write_json(os.path.join(root.name, "data", "plugins_state.json"),
                            {"enabled": {"settings_only": {"version": "1.0"}}})
            result = self.strict(root.name)
            self.assertTrue(result["ok"], result["blockers"])
            self.assertEqual(result["plugins"]["compatible"], ["settings_only"])

            unexpected = os.path.join(root.name, "plugins", "unexpected")
            os.makedirs(unexpected)
            self.write_json(os.path.join(unexpected, "manifest.json"), self.manifest("unexpected"))
            with open(os.path.join(unexpected, "plugin.py"), "w", encoding="utf-8") as stream:
                stream.write("# code plugins run in a child process since 2026-11-25\n")
            result = self.strict(root.name)
            self.assertTrue(result["ok"], result["blockers"])
            self.assertEqual(result["plugins"]["compatible"], ["settings_only", "unexpected"])
            with open(os.path.join(unexpected, "plugin.py"), "w", encoding="utf-8") as stream:
                stream.write("def handle(ctx, a, p)\n")
            result = self.strict(root.name)
            self.assertFalse(result["ok"])
            self.assertTrue(any("plugins/unexpected" in item and "语法错误" in item
                                for item in result["blockers"]))
        finally:
            root.cleanup()

    def test_strict_blocks_invalid_ask_in_plugin_manifest(self):
        root = self.make_root()
        try:
            self.write_json(os.path.join(root.name, "workbench.json"), {"packs": ["alpha", "beta", "gamma"]})
            plugin = os.path.join(root.name, "plugins", "ask_test")
            os.makedirs(plugin)
            self.write_json(os.path.join(root.name, "data", "plugins_state.json"),
                            {"enabled": {"ask_test": {"version": "1.0"}}})
            manifest_path = os.path.join(plugin, "manifest.json")
            for cap in (
                {"name": "ask_test.send", "mode": "write", "desc": "发送", "ask": "foo"},
                {"name": "ask_test.read", "mode": "read", "desc": "只读", "ask": "send"},
            ):
                self.write_json(manifest_path, self.manifest("ask_test", provides=[cap]))
                result = self.strict(root.name)
                self.assertFalse(result["ok"], result)
                self.assertTrue(any("ask" in item and "ask_test" in item for item in result["blockers"]),
                                result["blockers"])
        finally:
            root.cleanup()

    def test_strict_cli_exits_nonzero_for_blocker(self):
        root = self.make_root()
        try:
            self.write_json(os.path.join(root.name, "workbench.json"), {"title": ""})
            result = subprocess.run([sys.executable, MODULE, "--strict", "--root", root.name],
                                    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    env=self.clean_env())
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("阻止部署", result.stdout)
        finally:
            root.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
