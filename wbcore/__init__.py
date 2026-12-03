"""工作台内核的功能模块。插件平台（插件包挂载、用户插件、能力、事件、联动）在子包 wbcore/plugins/。

模块之间互相引用时，「导入时就要用」的名字写在文件顶部，其余写在文件末尾。
这里固定加载顺序：先加载没有依赖的基础模块，再加载 chat（agent、uploads 等在顶部就要用 chat 的名字）。
不要随意调整顺序；新增模块时跑一遍 `python3 -c "import app"` 和回归脚本。
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)   # webui、lunar_python、agentq 在仓库根目录

from wbcore import config  # noqa: E402,F401
from wbcore.plugins import packs  # noqa: E402,F401  第一方插件包挂载点（packs/）
from wbcore import util, cncal, auth, chat, agent, uploads, apikeys, player, background, notes, work_records, todos, mindmap, weather, remote, alerts, webpush, system  # noqa: E402,F401
from wbcore.plugins import host, drafts, agent_tools  # noqa: E402,F401  用户插件、Agent 草稿、Agent 工具
from wbcore import sysconf, views_home, views_pages, views_shell, views_assets, handler  # noqa: E402,F401

MODULES = (config, packs, util, cncal, auth, chat, agent, uploads, apikeys, player, background, notes, work_records, todos, mindmap, weather, remote, alerts, webpush, system, host, drafts, agent_tools, sysconf, views_home, views_pages, views_shell, views_assets, handler)

# 内置插件包（packs/：邮箱、文件、随手记、思维导图…）在内核全部导入后再加载；出错的包只标它自己
from wbcore.plugins import handoff  # noqa: E402,F401  「交给 Agent」通用能力
from wbcore import calhub  # noqa: E402,F401  日程汇总
from wbcore import search  # noqa: E402,F401  全局搜索（search.query、search.source.*，2026-11-30）
# 能力注册表：内核能力（calendar.*、todos.*、data.work_records）在包加载前登记，包不能抢占这些名字
from wbcore import todo_agent  # noqa: E402,F401
from wbcore.music import caps as _music_caps  # noqa: E402,F401  music.search / playlists / recent / now_playing（只读）
from wbcore.plugins import capabilities  # noqa: E402,F401
# 事件总线 + 联动规则：内核事件（work_record.saved、calendar.due、todos.completed）在包加载前声明
from wbcore.plugins import events, rules  # noqa: E402,F401
from wbcore import backup  # noqa: E402,F401  一键备份与恢复（能力 backup.list / backup.create 在包加载前登记）
packs.load_packs()
# 旧 app.API_KEYS 是五列静态清单。由所有 pack 的登记项生成兼容快照，不随当前启用状态变化。
apikeys.API_KEYS = [tuple(row[:5]) for row in apikeys.api_keys(all_packs=True)]
