"""update.sh 编译失败回退测试：完全在临时目录中使用假的 git/Python 命令。"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = str(REPO_ROOT)


class UpdateScriptTest(unittest.TestCase):
    def test_agent_listen_compile_failure_rolls_back_before_restart(self):
        with tempfile.TemporaryDirectory(prefix="wb-update-test-") as root:
            os.makedirs(os.path.join(root, ".git"))
            for rel in ("wbcore/config.py", "packs/__init__.py", "packs/notes/core.py", "dispatch/agent_listen.py"):
                path = os.path.join(root, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as stream:
                    stream.write("# test file\n")
            for name in ("app.py", "webui.py", "agentq.py"):
                with open(os.path.join(root, name), "w", encoding="utf-8") as stream:
                    stream.write("# test file\n")
            shutil.copy2(os.path.join(HERE, "update.sh"), os.path.join(root, "update.sh"))

            bindir = os.path.join(root, "bin")
            os.makedirs(bindir)
            git_calls = os.path.join(root, "git-calls.txt")
            fake_git = os.path.join(bindir, "git")
            with open(fake_git, "w", encoding="utf-8") as stream:
                stream.write("""#!/bin/sh
printf '%s\\n' "$*" >> "$GIT_CALLS"
case "$1" in
  rev-parse) [ "$2" = HEAD ] && echo old || echo new ;;
  log) case "$*" in *"--format='%h %s'"*) echo 'old test' ;; *"--format=    %h %s"*) echo '    new test' ;; esac ;;
  fetch|status|checkout|reset|-c) exit 0 ;;
  *) exit 0 ;;
esac
""")
            os.chmod(fake_git, 0o755)

            fake_python = os.path.join(root, "fake-python")
            with open(fake_python, "w", encoding="utf-8") as stream:
                stream.write("""#!/bin/sh
if [ "$1" = "-c" ]; then exit 0; fi
if [ "$1" = "-m" ] && [ "$2" = "py_compile" ]; then
  for arg in "$@"; do
    if [ "$arg" = "dispatch/agent_listen.py" ]; then echo 'synthetic syntax error' >&2; exit 1; fi
  done
fi
exit 0
""")
            os.chmod(fake_python, 0o755)
            env = dict(os.environ)
            env.update({"PATH": bindir + os.pathsep + "/usr/bin:/bin", "GIT_CALLS": git_calls,
                        "WB_PYTHON": fake_python, "WB_SERVICE": "not-installed", "WB_BRANCH": "main"})
            result = subprocess.run(["sh", "update.sh"], cwd=root, env=env, text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)

            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("dispatch/agent_listen.py 语法检查没过", result.stdout)
            self.assertNotIn("重启服务", result.stdout)
            self.assertNotIn("重启进程", result.stdout)
            with open(git_calls, encoding="utf-8") as stream:
                calls = stream.read()
            self.assertIn("reset --quiet --hard old", calls)
            self.assertNotIn("systemctl restart", calls)

    def test_strict_preflight_failure_rolls_back_before_compile_or_restart(self):
        with tempfile.TemporaryDirectory(prefix="wb-update-preflight-test-") as root:
            os.makedirs(os.path.join(root, ".git"))
            for rel in ("wbcore/preflight.py", "packs/__init__.py"):
                path = os.path.join(root, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as stream:
                    stream.write("# test file\n")
            for name in ("app.py", "webui.py", "agentq.py"):
                with open(os.path.join(root, name), "w", encoding="utf-8") as stream:
                    stream.write("# test file\n")
            shutil.copy2(os.path.join(HERE, "update.sh"), os.path.join(root, "update.sh"))
            bindir = os.path.join(root, "bin")
            os.makedirs(bindir)
            git_calls = os.path.join(root, "git-calls.txt")
            fake_git = os.path.join(bindir, "git")
            with open(fake_git, "w", encoding="utf-8") as stream:
                stream.write("""#!/bin/sh
printf '%s\\n' "$*" >> "$GIT_CALLS"
case "$1" in
  rev-parse) [ "$2" = HEAD ] && echo old || echo new ;;
  log) case "$*" in *"--format='%h %s'"*) echo 'old test' ;; *"--format=    %h %s"*) echo '    new test' ;; esac ;;
  fetch|status|checkout|reset|-c) exit 0 ;;
  *) exit 0 ;;
esac
""")
            os.chmod(fake_git, 0o755)
            fake_python = os.path.join(root, "fake-python")
            with open(fake_python, "w", encoding="utf-8") as stream:
                stream.write("""#!/bin/sh
if [ "$1" = "wbcore/preflight.py" ]; then
  echo 'synthetic compatibility blocker'
  exit 1
fi
exit 0
""")
            os.chmod(fake_python, 0o755)
            env = dict(os.environ)
            env.update({"PATH": bindir + os.pathsep + "/usr/bin:/bin", "GIT_CALLS": git_calls,
                        "WB_PYTHON": fake_python, "WB_SERVICE": "not-installed", "WB_BRANCH": "main"})
            result = subprocess.run(["sh", "update.sh"], cwd=root, env=env, text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("synthetic compatibility blocker", result.stdout)
            self.assertIn("严格兼容预检未通过", result.stdout)
            self.assertNotIn("语法检查没过", result.stdout)
            self.assertNotIn("重启服务", result.stdout)
            self.assertNotIn("重启进程", result.stdout)
            with open(git_calls, encoding="utf-8") as stream:
                calls = stream.read()
            self.assertIn("reset --quiet --hard old", calls)
            self.assertNotIn("systemctl restart", calls)


if __name__ == "__main__":
    unittest.main(verbosity=2)
