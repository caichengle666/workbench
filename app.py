#!/usr/bin/env python3
"""工作台（Workbench）· 自部署的个人/小团队工作台（零依赖，只用 Python 标准库）

入口文件。功能代码在 wbcore/ 各模块里。

最初基于 Altanyuan/xinwen-workbench（GPL-2.0），现已大幅重写。内核是通用的：天气、日历（农历/节气/节假日）、倒计时、
随手记、工作记录、播放器、Agent 聊天/群聊/值班、系统状态。可选功能是内置插件包（packs/：邮箱、文件、随手记、
思维导图），在「插件」页启用；也可以写自己的插件（见 docs/PLUGIN_DEV.md）。
标题、快捷入口、天气城市、默认启用哪些包在 workbench.json（第一次启动自动生成通用版）。

用法:  python3 app.py 18080
口令:  首次启动用 WB_PASSWORD 环境变量设口令；没设时默认 changeme，登录后会被强制先改口令。
"""
import os
import sys
import threading
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # 同目录模块（wbcore、webui、lunar_python、agentq）
import wbcore  # noqa: E402

# 兼容：旧脚本/测试 `import app; app.xxx` 仍能拿到原来的名字（只读用；要改模块里的值请改 wbcore.<模块>.<名字>）
for _m in wbcore.MODULES + tuple(wbcore.packs.PACK_MODULES):   # 插件包（packs/）里的名字也导出
    globals().update({_k: _v for _k, _v in vars(_m).items() if not _k.startswith("__")})
del _m

from wbcore.config import APP_TITLE, LISTEN_HOST  # noqa: E402
from wbcore.chat import agent_tokens  # noqa: E402
from wbcore.agent import AQ, chat_watch_start  # noqa: E402
from wbcore.alerts import _agentq_loop, refresh_start, task_brief  # noqa: E402
from wbcore.weather import wx_watch_start  # noqa: E402
from wbcore.views_assets import prime_assets  # noqa: E402
from wbcore.handler import Handler  # noqa: E402
from wbcore.plugins import host as pluginhost  # noqa: E402

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18080
    agent_tokens()
    prime_assets()
    wx_watch_start()
    chat_watch_start()
    refresh_start()
    AQ.extra = task_brief
    pluginhost.start()   # 只加载用户启用过的插件；出错的插件只标它自己，不挡启动
    wbcore.backup.start()   # 定时自动备份（重启后补跑错过的那一次）
    threading.Thread(target=_agentq_loop, daemon=True, name="agentq").start()
    print(f"[workbench] {APP_TITLE} 已启动：http://{LISTEN_HOST}:{port}", flush=True)
    ThreadingHTTPServer((LISTEN_HOST, port), Handler).serve_forever()
