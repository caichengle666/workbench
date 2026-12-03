# 客户拜访（最小示例插件）

插件 API v2 的完整最小写法：一个 read 能力（`visit_log.list`）、一个 write 能力（`visit_log.add`，可当联动动作）、
一个事件（`visit_log.added`）、一个日程来源（跟进日期上首页日历，当天 9 点推手机）、一张首页卡片、一个页面。

- 安装：把本目录打成 ZIP（根目录直接是 `manifest.json`），插件页「上传 ZIP 并校验」→ 试跑 → 标记 ready → 启用。
- Agent 介入：`visit_log.list` / `visit_log.add` 自动出现在 Agent 工具清单；`add` 会改数据且目前不能撤销，所以 Agent 每次调用都要用户确认。插件间不能直接调用别人的写能力（403 `cross_write`）；需要串联时交给 Agent 或联动规则。
- 联动：插件页「联动」里可以配「当 visit_log.added 且 customer 包含 X → 建待办 / 发手机通知 / 交给 Agent」。
- 测试：`python3 -m unittest -v tests.test_plugin_example`（仓库根目录）。

写法说明见 `docs/PLUGIN_DEV.md` §1–§4。
