# 插件开发指南（给 Agent 和人）

> **插件互通（2026-11-28）**：第一期「能力注册表」已做（`wbcore/plugins/capabilities.py`，见 §11）——插件之间、插件和 Agent 之间只按**能力名**打通，不写死提供方。**第二期「事件总线 + 联动页」已做**（`wbcore/plugins/events.py`、`wbcore/plugins/rules.py`，见 §14）——插件发事件，用户在插件页「联动」配「当[事件]且[条件] → 做[动作]」。**第三期「用户插件并入同一协议」已做（2026-11-29）**：用户插件（`plugins/`）用插件 API v2，在 manifest 里声明能力 `provides`、事件 `emits`、日程来源 `calendar`，插件里 `ctx.call` / `ctx.emit`，页面里 `WB.call` / `WB.emit`；旧的 `actions` 和「允许 Agent 写入」已删除（见 §2–§4、§10）。示例 `docs/examples/visit_log/`。

> **2026-11-25 决定：**个人自用、暂不做 SaaS，插件运行从宽——Python 插件在独立子进程里执行（可杀、可联网、只用标准库），启用后的页面插件按可信同源加载，草稿在沙箱 iframe 预览；高风险确认、只读包永远只读不变（「Agent 写入开关」2026-11-29 换成能力授权「所有 Agent → 能力」）。设计决定和真实边界见 §0.3。以上已全部实现（见下表）。

> **状态（2026-11-26）：插件运行、Agent 草稿区与试跑、Agent 调插件、聊天卡片、首页卡片、配置型数据源、页面插件、版本回滚都已实现（见下表）。** 个人自用、从宽：防出错、能停，不防恶意代码；子进程和同源页面都不是安全边界。
>
> 写好不等于上线：上线要用户在「插件」页或聊天里的交付卡片点「启用」。

## 工作台中心思想：互通 + Agent 全面介入（需求方，2026-11-28）

> 需求原话：「插件与插件之间 有时候不是封闭的 是可以相互的 agent 的全部介入的 这种模式的 工作台的 这样才是我的中心思想 开发插件的文件可以让开发者知道怎么利用 让ai 功能渗透到大部分角落」。

**原则**：
1. **插件不是封闭的孤岛**。自己的数据和能力能开放的就开放（只读数据源、只读工具、日程），别人的能直接用就别重做。
2. **插件之间按能力名互相用，不写死**：自己能开放的登记成「能力」（`r.capability("notes.search", …)`），要用别人的就按名字调（`capabilities.call("pack:我", "notes.search", {...})`），不写对方是谁、不 import 别的包、不自己调 `127.0.0.1` 接口。对方没装或停用时拿到明确的 404 / 409，自己降级。
3. **Agent 能介入每个插件**：每个插件都要回答 §2.5 的几问——从哪里交给 Agent、开放哪些工具、结果怎么写回、数据能不能给别的插件/日程/Agent 用。
4. **写操作要人点头**（2026-12-02 二期改写，见 §11.5）：会改数据的能力标 `mode="write"`。Agent 调**能撤销的**（登记了撤销钩子 `undo=`）在用户的总开关「让 Agent 直接动手」开着时直接做、记进「Agent 最近做了什么」、用户 7 天内能撤销；撤销不了的、对外发送 / 删除 / 恢复备份 / 花钱（`ask=`）、`risk="high"`、总开关关着时，每次在工作台弹 3D 确认窗「Agent 想要 X」[拒绝] [允许这一次]；**插件之间不能直接调别人会改数据的能力**（403 `cross_write`，改发事件交给联动规则或 Agent）；**发邮件这类发出去收不回的，Agent 只开放「建 / 改草稿」，发送只在页面上由用户确认（见 §11.5「先草稿、后用户确认」，邮箱回信是参考实现）**；全部调用记审计。

**现有全部打通点**（「包」= 第一方 `packs/`，「插件」= 用户/Agent 写的 `plugins/`）：

| 打通点 | 是什么 | 怎么用（最小示例） | 文档 |
|---|---|---|---|
| 交给 Agent | 用户在一个对象上点按钮，把「指令 + 对象」交给选定的 Agent 或群 | 插件页面：`WB.askAgent({objects: [{type: "quote", id: "q-1", name: "报价"}], templates: [["分析", "请分析走势"]]})`；包：`WBHandoff.open({plugin: "<id>", objects})`，后端校验/补全 `r.handoff(lambda conv, objs: {"objects": objs, "extra": "", "after": None})` | §13 |
| **能力（核心）** | 一个有名字的操作：`todos.create`、`calendar.list`、`notes.search`、`data.notes`…。插件之间、插件和 Agent 之间的唯一打通方式；登记一次，自动成为 Agent 工具 | 包登记：`r.capability("notes.search", fn, mode="read", schema={"q": {"type": "string", "required": True, "max": 200}}, desc="搜随手记")`，`fn(args, ctx) -> dict`；调：`code, out = capabilities.call("pack:mail", "notes.search", {"q": "报价"})`；Agent：`POST /api/agent/plugins/call {"capability": "notes.search", "params": {...}}`；列表：`GET /api/capabilities`（浏览器）/ `GET /api/agent/plugins/tools`（Agent） | §11 |
| 只读数据 `data.<name>` | 约定名的 read 能力，用户插件 `ctx.data(name)`、Agent `GET /api/agent/data?name=` 读的都是它 | `r.capability("data.ledger", lambda a, c: {"ok": True, "data": cache()})`；不写代码的外部数据用 manifest `source`（自动有只读能力 `<id>.source`） | §11、§2.2、§4 |
| 日程 `calendar.source.<id>` | 约定名的 read 能力：首页日历汇总所有带日期的东西，Agent 用 `calendar.list` 看，`notify` 的当天 9 点推手机 | `r.capability("calendar.source.overhaul", fn, label="装置检修", meta={"color": "#2563eb"}, agent=False)`，`fn({"from","to"}, ctx) -> [日程项]`；`GET /api/calendar/events?from=&to=` | §12 |
| Agent 建待办 | Agent 在用户让它记待办/提醒时直接建日历待办，首页标「Agent 建」，推手机，到点提醒沿用待办原有的 | 内核能力 `todos.create` / `todos.update`（write，只能改自己建的；有日期 / 改了日期时返回带那天黄历 `almanac {date, yi, ji}`，撞「忌」Agent 提醒一句、照样建，2026-12-04）/ `todos.list`（read）；黄历本身 `calendar.almanac`（read，§12）；每个 Agent 每天 30 条；数据带 `created_by: "agent:<id>"`。待办只记 Agent 建的：包调 `todos.create` 返回 403（2026-12-02 起由内核拦：插件间写 `cross_write`），包自己有日期的东西用日程 | DEVELOP.md「日历待办」、SKILL.md「待办」 |
| 事件与联动 | 插件声明并发出「发生了什么」，用户在插件页「联动」配规则：当[事件]且[条件] → 做[动作]（建待办、发手机通知、交给 Agent…）；Agent 只能提议规则 | 包：`r.event("visits.added", schema={…}, desc="…")` + `events.emit("pack:visits", "visits.added", {…}, dedupe_key=…)`；让自己的 write 能力能当动作：`r.capability(…, mode="write", meta={"rule_action": True})`；页面 `/?mode=plugins&view=_rules`；Agent `rules.catalog` / `rules.propose` | §14 |
| 首页卡片 | 插件的只读能力直接上首页；**开发新插件默认设计一张**，用户在首页「编辑首页」里开关、排序 | manifest `"cards": [{"id": "recent", "title": "最近拜访", "capability": "visit_log.card", "type": "list", "every": 300}]`；包：`r.home("card", key="recent", title="最近拜访", data=fn, url="/?mode=visits")`，`fn()` 返回标准卡片数据 | **§18**、§2.1 |
| 撤销（Agent 操作记录） | Agent / 联动规则成功调用 write 能力，内核记一条，首页「Agent 最近做了什么」里 7 天内一键撤销；对象之后被用户改过的不覆盖（2026-12-02 一期，只增，权限不变） | 包：`r.capability("visits.add", fn, mode="write", undo=undo_fn)`，`fn` 成功后 `ctx.journal("visit", id, name=…, summary=…, undo={"id": id, "fp": util.fingerprint(row)})` | **§19** |
| 聊天卡片 | 聊天里带按钮的卡片（登录态 + `X-WB: 1` + 同源 POST；`POST /api/chat/card` 处理按钮） | 目前只有内核两种：插件草稿「做 / 启用」和高风险确认。插件拿到它的方式是给能力标 `risk: "high"`——Agent 调用时自动在会话里出确认卡片；想发普通消息用 `ctx.notify("…")`（包用 `wbcore.alerts.notify_post`） | §6–§7、§10 |
| 手机通知 | Web Push 到手机/电脑 | 不用直接调：发件人是「工作台」的聊天消息会自动推（`ctx.notify("价格到了")`、包的 `notify_post`），日程项标 `notify: True` 当天 9 点推；包确需直推可 `wbcore.webpush.send(title, body, url, tag)` | DEVELOP.md 改动记录「手机/电脑系统通知（Web Push）」、§12 |
| 导航 | 侧栏/手机底栏一级入口，用户在插件页各插件卡片上的「手机底栏 / PC 侧栏」开关自己决定放哪 | 包：`r.nav("ledger", "/?mode=ledger", "账本概览", "账本", order=30)`；插件：manifest `menu`（只决定插件页分段里的名字）；子页 `WB.tabs`。插件不要改导航固定设置 | §2.4、DEVELOP.md「导航固定」 |
| 公开分享 | 不登录也能看的链接（带不可猜 token） | 包：`r.public_get("/n/", fn, prefix=True)`，包自己验 token、只认白名单子路径、加安全响应头 | §0.2「公开分享的挂载点」 |
| 定时与提醒 | 定时跑、提醒循环、每早简报一段 | 插件：manifest `schedule` + `run(ctx)`；包：`r.refresh(fn)`、`r.tick(fn)`、`r.brief(fn)`（简报也会附在派给 Agent 的任务里） | §2、§0.2 |

## 0. 现在能用什么

| 能力 | 状态 |
|---|---|
| `plugins/<id>/manifest.json`，侧栏「插件」页启用/停用与配置型页面 | ✅ 已实现 |
| manifest 校验（插件 API v2：`provides` / `emits` / `calendar`，名字前缀、保留 id、未知字段都查；旧 `actions` 报错并说明怎么改）；`plugin.py` 只查语法和入口（provides / calendar 要有 `handle`，schedule 要有 `run`），AST 规则命中只列「提示」 | ✅（v2：2026-11-29） |
| AST 检查只提供诊断信息，不作为安全边界或执行许可 | ✅ |
| 能力 / 日程来源 / `schedule` 的运行：每次调用起独立子进程（`python3 -I wbcore/plugins/child.py`，环境变量清空，工作目录是 `data/plugins/<id>/`），`ctx` 方法（含 `ctx.call` / `ctx.emit`）经管道由内核代办；超时整组 kill（能力默认 15 秒、`provides[].timeout` 最多 120；定时默认 60 秒、`timeout: {"run": 秒}` 最多 600）；同一插件同时最多 4 个能力子进程；`print` 进插件日志；连续 5 次出错自动停用 | ✅ 2026-11-25（v2：2026-11-29） |
| 第一方 `packs/` 内置包、旧业务 API 与配置 | ✅ 继续运行 |
| 扩展包：插件页「安装扩展包」上传 zip，装到状态目录 `packs_ext/`，和内置包同一套 `register(r)`、完整权限；升级 / 卸载 / 回退走回收站；Agent 不能装 | ✅ 2026-12-04（`wbcore/plugins/packs_ext.py`，见 §21；示例 `docs/examples/ext-demo/`） |
| `settings`（text / number / secret），管理页填写；secret 不回传 | ✅ |
| 侧栏菜单和配置页：启用后显示声明的菜单/设置；单个插件页自动列出能力（可「试一下」）、事件与日程、结果和日志；停用后隐藏 | ✅ |
| 限时与失败计数：超时整组 kill，连续失败 5 次自动停用 | ✅ |
| `plugins_draft/` 草稿区、`/api/agent/exec` 子进程试跑、Agent 读写文件 API、插件页「Agent 草稿」（做 / 取消 / 启用） | ✅ 2026-11-25（`wbcore/plugins/drafts.py`，见 §6、§7） |
| Agent 调插件（`/api/agent/plugins/tools`、`call`、`confirm`、`/api/agent/data`）：工具清单 = 能力注册表；read 直接调；能撤销的 write 直接做（总开关关着时问），撤销不了的 / `ask` / `risk: "high"` 每次弹窗确认（只读包永远只读）；调用记 `data/plugin_calls.log` | ✅ 2026-11-25（v2：2026-11-29，`wbcore/plugins/agent_tools.py`，见 §10） |
| `cards` 首页卡片（list / table / metric / text，调本插件的 read 能力，按 `every` 刷新） | ✅ 2026-11-25（见 §2.1）；2026-11-30 起有标准数据格式和「编辑首页」开关 / 排序（见 §18） |
| `source` 配置型数据源（json / rss / csv，不写代码），自动生成只读能力 `<id>.source` | ✅ 2026-11-25（`wbcore/plugins/source.py`，见 §2.2） |
| 页面插件 `page/index.html`：启用后同源 iframe（`/plugin-ui/<id>/`，`WB.call()` / `WB.emit()` 按能力名调用、发事件，身份是服务端签的页面令牌）；草稿在沙箱 iframe 预览（只许 read） | ✅ 2026-11-25（`wbcore/plugins/page.py`，见 §2.3） |
| 聊天卡片：草稿「做 / 启用」、高风险确认都能直接在聊天里点 | ✅ 2026-11-25 |
| 版本：启用新版前自动备份旧版（最多 10 份），插件页「旧版本」一键退回 | ✅ 2026-11-25 |
| 删除：插件页每个插件都有「删除」，启用中的会先停用再删（服务端只接受停用的）；`plugins/` 里的插件代码进回收站（`data/plugin_trash/`，最多 20 项）可恢复，数据默认留在原处，勾选才一起进回收站；随仓库发布的包（`packs/`：邮箱、文件、随手记、思维导图）删除时代码文件不动，只记进 `data/plugins_state.json` 的 `packs_removed`，从此不加载、不显示、不能直接启用，仓库更新也不会让它回来，数据原地保留，回收站里「恢复」后是停用状态 | ✅ 2026-11-25（`/api/plugin-admin/uninstall`、`restore`） | 回收站里每项还有「彻底删除」（`POST /api/plugin-admin/purge`，name 同 restore；插件代码和一起放进来的数据从磁盘删掉；包记进 `packs_purged`，不再出现、不能恢复，代码随仓库不动）。
| `GET /api/agent/capabilities` | ✅ |
| 「交给 Agent」通用能力：后端 `wbcore.handoff.handoff()` / `POST /api/handoff`，前端 3D 弹窗 `WBHandoff.open`，页面插件 `WB.askAgent(...)`；第一方包可 `r.handoff(fn)` 校验/补充对象 | ✅ 2026-11-27（见 §13） |
| 第一方包挂载点 `stream_post`（大请求体流式读）、`public_get`（带签名不要 cookie）、`agent_get`（Agent 令牌） | ✅ 2026-11-27（见 §0.2，第一个用的是 `packs/files/` 文件快传） |
| 能力注册表 `r.capability(...)` + `capabilities.call(...)`：按能力名调用、schema 校验、要不要问用户（§11.5）、插件间写 403、审计；自动成为 Agent 工具 | ✅ 2026-11-28（`wbcore/plugins/capabilities.py`，见 §11；替换并删除了 `r.tool`、`r.data`、`r.provide`、`ext.call`、`ext.call_tool`、`r.calendar`） |
| 日程：能力 `calendar.source.<id>` 登记日程来源，首页日历、`GET /api/calendar/events`、能力 `calendar.list`、每天 9 点手机通知统一汇总 | ✅ 2026-11-28（`wbcore/calhub.py`，见 §12） |
| `public_get(..., prefix=True)` 按路径前缀挂公开页（不要登录） | ✅ 2026-11-27（见 §0.2「公开分享的挂载点」，第一个用的是 `packs/notes/` 随手记 `/n/<token>`） |

`plugins/example` 小待办示例已从本地代码中删除。插件回归测试（`tests/test_plugins.py`、`tests/test_plugin_draft.py`、`tests/test_plugin_ext.py`）在临时目录生成独立 fixture。

### 0.1 四类目标能力与当前支持状态

四类都属于目标契约范围，但不代表四类用户插件运行时都已开放。widgets 和事件自动化是类别内的使用形式，不是额外类别。

| 目标类别 | 当前已实现 | 尚未实现 / 未获准 |
|---|---|---|
| **配置页面插件** | manifest-only：菜单、设置（text / number / secret）、`source` 通用数据源（json / rss / csv + 字段映射）、首页 `cards` | 更复杂的配置 schema（下拉、日期等字段类型） |
| **交互页面插件（含小组件）** | 第一方 `packs/mindmap/`；用户插件 `page/index.html`（启用后同源 iframe + `WB.call`，草稿沙箱预览）；首页卡片 `cards` | 页面插件资源只认 page/ 下白名单扩展名；同源页面是「可信」的，不是隔离边界 |
| **Python 后端插件（含事件自动化）** | `plugin.py` 在独立子进程里执行，能力（`provides`）/ 日程来源 / `ctx`（含 `ctx.call`、`ctx.emit`）/ `schedule` 可用；事件进联动规则；Agent 草稿区试跑 | 订阅别人的事件（只能由用户在「联动」配规则，规则动作可以是本插件 `rule_action` 能力）；子进程不是安全边界 |
| **外部集成插件** | 仓库内已有受信任第一方 `mail`、`files`、`notes`、`mindmap` 包；部署方自己的集成可以做成扩展包（§21） | 通用仓库外 provider 插件运行时、固定的 provider/schema/secret/网络契约；第一方包不代表第三方集成已开放 |

主题/外观可作为配置或交互呈现能力评估，不另增第五类。Agent 编写是开发和审核流程，不是插件类别或额外权限等级。

### 0.2 当前代码信任边界：用户插件与第一方包

| | 我的插件（`plugins/<id>/`） | 内置插件包（`packs/<id>/`） |
|---|---|---|
| 谁写 | 用户、Agent | 随工作台发布、经过评审的代码（现有：`mindmap` 思维导图，以及 `files` 文件快传、`notes` 随手记、`mail` 邮箱等） |
| 能做什么 | manifest 配置（菜单、设置、`source` 数据源、首页 `cards`、`page/` 页面）+ 可选 `plugin.py`（`provides` 能力、`emits` 事件、`calendar` 日程、`schedule`，经 `ctx` 取数存数、调别人的能力、发消息和事件） | 直接用内核模块；挂侧栏页面、首页卡片、顶栏小标、接口、后台取数、提醒、简报段、参数（`r.setting`）、密钥（`r.api_key`）、系统状态；参数和密钥都显示在它自己的插件页里 |
| 检查 | 语法+入口检查；AST 命中只提示；独立子进程、超时强杀、5 次失败自动停用 | 随仓受信任代码；导入或登记出错只标这个包，页面片段出错只空出那一块 |
| 启用 | 插件页点「启用」 | 插件页点「启用」；未显式设置时按 `workbench.json` 的 `packs`。思维导图另有受控旧数据兼容：旧 `data/mindmap.json`（或迁移后的 `data/mindmaps/`）存在且没有显式停用时默认保留启用；新装默认关闭。manifest 的 `legacy_data_marker` 可以是一个路径或路径列表 |

> **H1 短期提醒**：用户插件和 Agent 试跑的草稿代码都在服务器上直接运行，不受系统设置里的 Agent 总开关约束；该开关不提供代码隔离。设置页也显示了相同提示，见 `docs/DEVELOP.md`「Agent 总开关与待确认」。只启用你信任的插件。

本文其余部分讲「我的插件」。内置插件包的挂载点见 `wbcore/plugins/packs.py` 顶部说明。下面是一个读外部数据的示例包（`ledger`，只读）的写法；完整可跑的写法参考 `packs/files/pack.py`、`packs/notes/pack.py`，测试夹具里的示例包见 `tests/test_packs.py` 的 `DEMO_FILES`：

```python
def register(r):
    r.nav("ledger", "/?mode=ledger", "账本概览", "账本", order=30)    # 侧栏一级入口 + 手机底栏（不挂子菜单，见 2.4）
    r.page("ledger", lambda q: views.ledger_html(), "账本概览", refresh=core.ledger_data)
    r.home("card", key="summary", title="账本", data=views.card_data)  # 首页标准卡片（见 §18）
    r.get("/api/ledger", lambda h, u, q: h.send_json(core.ledger_data()))
    r.refresh(core.ledger_data, order=20)                            # 后台每分钟一轮
    r.brief(views.brief_ledger, order=10)                            # 每早简报 + 派给 Agent 的数据摘要
    r.api_key("ledger_key", "WB_LEDGER_KEY", "账本 API Key", "账本概览", "账本系统 → 设置 → API",
              test_url=lambda: core.base() + "/api/summary", refresh=(core.ledger_data,))
    r.setting("ledger_base", "账本地址", default="https://ledger.example.com", type="url", env="WB_LEDGER_BASE")
    r.service("账本", lambda: core.base() + "/healthz", order=10)    # 系统状态里探测
    r.source("ledger", "账本", order=30)                              # 系统状态里的数据源
    r.capability("data.ledger", lambda a, c: {"ok": True, "data": peek("ledger")})   # 能力：插件 ctx.data("ledger")、Agent 都读它（见 §11）
```

这个包的 manifest 写了 `"read_only": true`：只能登记 read 能力，登记 write 直接报错。

**扩展包（2026-12-04）**：只适合某个部署自己用的整包功能（行业专用页面、对接内部系统等）不必放进 `packs/`、也不必进公开仓库和镜像——按同样的写法做成「扩展包」，打成 zip 后在插件页「安装扩展包」装到状态目录 `packs_ext/`。和内置包同一套 `register(r)`、同一个进程、完整权限，只有用户能装（Agent 不能），见 §21 和示例 `docs/examples/ext-demo/`。

2026-11-27 起包还能登记（只增，旧挂载点不变；写法见 `packs/files/pack.py`）：

```python
    r.stream_post("/api/files/upload/chunk", fn)      # fn(handler, u, length, aid)：读请求体之前交给包，包自己从 handler.rfile 流式读；
                                                      # 内核先查登录 + X-WB + 同源（/api/agent/ 开头的查 Bearer，aid=Agent 编号）
    r.public_get("/api/files/signed", fn)             # fn(handler, u, q)：不经登录检查，包必须自己验签
    r.public_get("/n/", fn, prefix=True)              # 按前缀挂公开地址（随手记分享页 /n/<token>…），见下面「公开分享的挂载点」
    r.agent_get("/api/agent/files/raw", fn)           # fn(handler, u, q, aid)：Bearer 令牌已验
    r.handoff(fn)                                     # 「交给 Agent」时校验/补充对象，见 §13
    # 2026-11-28：Agent 工具、只读数据、日程来源、包之间互调，全部是「能力」，见 §11、§12：
    r.capability("files.list", fn, schema={...}, desc="…")            # fn(args, ctx) -> dict 或 (状态码, dict)
    # code, out = capabilities.call("pack:mail", "notes.search", {"q": "报价"})   # 404 no_provider / 409 停用 / 403 cross_write（read 不会）/ 504 / 508
```

**公开分享的挂载点（2026-11-27，随手记）**：`r.public_get(path, fn, prefix=True)` 把以 `path` 开头的所有 GET 交给包（如 `/n/<token>`、`/n/<token>/img/<id>`），不经登录。`path` 必须以 `/` 开头和结尾、至少 3 个字符，不能占用内核前缀（`ext.RESERVED_PREFIXES`：`/api/`、`/static/`、`/assets/`、`/plugin-ui/`、`/chat`、`/login` 等，登记时就报错）；精确地址优先于前缀；只在包启用时生效，停用后这些地址回到「要登录」。包必须自己做：token 不可猜（≥128 位随机）且可作废、只认白名单子路径（其余 404）、响应带 `X-Content-Type-Options: nosniff`、`X-Robots-Tag: noindex`、`Referrer-Policy: no-referrer`、带 nonce 的 CSP、`Cache-Control: no-store`（作废后立即生效），页面里不出现工作台名称、地址或其他接口。参考 `packs/notes/public.py`。

包之间要用对方的东西按能力名调：`capabilities.call("pack:ledger", "notes.search", {"q": "报价"})`，对方没装是 404、停用是 409，自己降级；不要直接 import 别的包。

### 0.3 设计决定与真实边界（需求方已确认；原 PLUGIN_PLAN / PLUGIN_RUNTIME_CONTRACT_DRAFT / PLUGIN_AGENT_DEV 里仍有效的部分）

**已确认（硬边界）**
- **技术路线**：Python 标准库模块化单体，不迁 Node/TypeScript、不拆微服务；按完整版本整体验收后一次切换。开源：内核干净，行业 / 公司专用的业务插件是可选包，域名和密钥不写进代码。
- **2026-11-25 需求方 P0 决定（个人自用从宽）**：单一所有者自部署、暂不做 SaaS / 多租户。用户 Python 插件在独立子进程里执行（`python3 -I wbcore/plugins/child.py`，环境变量清空、工作目录是自己的数据目录、超时整组 kill、连续 5 次出错自动停用）——这是**故障控制**，不是安全沙箱：子进程和工作台是同一个系统用户，能直接联网、能读这个用户能读的文件。启用后的页面插件按**可信同源 iframe** 加载；草稿页面在 CSP sandbox iframe 里预览（不同源、拿不到登录态、`connect-src 'none'`）。
- **开放给别人用之前必须先做隔离**：一旦要分享插件、多人共用、装第三方代码或公开分发，先给用户插件子进程加 OS 级隔离（bwrap / nsjail：只读根、只挂自己的数据目录、限 CPU/内存/进程数、按需断网），页面插件换独立 origin + 严格 postMessage 能力桥；在这之前不对外部代码做任何安全承诺。
- **Agent 写入范围（2026-11-25）**：可写工作记录、随手记、日历事项；可在用户明确选定的私聊 / 群聊上下文里写；可写工作台记录；可读写 Agent 自己插件的数据。删除、对外发送、花钱、访问外部服务标 `risk="high"`，每次确认；只读包永远只读。
- **Agent 写插件的两步确认**：Agent 提议 → 用户点「做」才能写 `plugins_draft/<id>/` → 自测 → 交付 → 用户点「启用」才上线（§6、§7）。Agent 不能写 `plugins/`、不能自己启用或重载。用户同意「做草稿」不等于授权上线插件写业务数据。
- **安装入口（ZIP v1，2026-11-26）**：插件页上传和 Agent 上传（`X-Plugin-Task`）走同一条 `upload.stage_zip → plugins_draft/<id>/ → 校验 → 预览/试跑 → ready → 用户启用`；只收 ZIP（限额见 §6），不装依赖，第一方包 id 不能上传。
- **密钥**：不进 manifest、前端、日志、能力参数和确认卡片；插件设置里的 secret 存在 `data/plugins/<id>/settings.json`（0600，不加密），页面不回显。
- **数据**：停用、删除默认保留用户数据；代码回滚不回滚数据；插件代码、草稿、版本、回收站、数据都在运行态目录（`WB_STATE_DIR`），镜像只放代码。

**还没定（不要靠示例或临时代码替需求方定）**：配置来源的优先级与生效时机；插件数据的 schema 迁移、并发事务和保留期；cron 的补跑与跨进程语义；可靠交付（outbox）只在有「不能丢」的业务事实且事务边界清楚时才评估；审计保留期限与导出；单插件 / 全局并发与 OS 资源上限（随隔离一起做）。

### 第一方思维导图包

`packs/mindmap/` 是随工作台仓库发布并经过评审的第一方交互页面包，包含页面、Agent 建议编排、API handlers 和静态资源；它通过 `pack.py` 的 `register(r)` 注册旧页面/API/资源地址，并在管理页归入「我的插件」分组以便独立启用/停用。插件页可独立启停；停用后菜单、PWA 快捷方式、页面、API 和静态资源均不再由服务提供；重新启用会使用原来的数据，停用/启用不删除或重置导图文件。数据 schema、文件锁、原子写入及 revision 检查仍由 `wbcore/mindmap.py` 的受限存储服务负责。

**多张导图（2026-11-30）**：存储改成每张一份 `data/mindmaps/<id>.json`（id `[0-9a-z][0-9a-z_-]{0,31}`，最多 200 张），旧 `data/mindmap.json` 第一次访问时迁移成 `main`、原文件改名 `mindmap.json.migrated` 留备份；删除先进导图自己的「最近删除」（`data/mindmaps/.trash/`），彻底删除才真删。页面顶部「我的导图」切换（3D 弹窗 + chip 筛选「全部导图 / 最近删除」，不跳页），地址带 `?map=<id>`。旧接口都加可选 `?id=`（不带 = `main`）。能力：`mindmap.list`（read，真实列表）、`mindmap.read {id}`（read）、`mindmap.create {title, nodes?}`（write、可撤销：删除会移入「最近删除」；Agent 先跟用户确认要创建的内容，再按总开关决定直接执行或逐次确认；跨包 / 插件直接写返回 403 `cross_write`，改由 Agent 或联动规则承接；只新建，不改已有导图）。详见 `docs/DEVELOP.md`「多张导图」。

**从文字生成（2026-11-30）**：`mindmap.create` 多一个可选参数 `tree`——层级树 `{"text": 中心主题, "note": 备注（可省）, "children": [同样的节点…]}`，最多 120 个节点、6 层（中心算第 1 层），每个 text ≤180 字；超出的部分服务端裁掉（先保上层，同级重复合并，不认识的字段丢掉），返回多 `dropped: {count, reasons}`；自动左右展开排版、节点不重叠。给 tree 时 `title` 可省（默认 tree.text）；只给 `nodes` 时 `title` 仍必填（旧调用不变）；`tree` 和 `nodes` 不能同时给。仍是 write、可撤销；Agent 先确认导图内容，再按总开关执行；插件间跨 write 返回 403 `cross_write`，交由 Agent 或联动规则；审计照常。页面上的「从文字生成」（`/api/mindmap/gen/*`，先预览再新建）见 `docs/DEVELOP.md`「从文字生成导图」。

### 第一方文件快传包：剪贴板分段（2026-11-29）

`packs/files/` 除了传文件，还有「剪贴板」分段（`/?mode=files&view=clip`）：文字和截图在手机 / 电脑之间互发。代码：存储 `packs/files/clip.py`，接口 / 通知 / 能力 / 事件 `packs/files/clipweb.py`，页面 `packs/files/static/files-clip.js`（ES5 + WBC，和 `files.js` 通过 `window.FQ` 共用弹窗）。

- **存储**：`data/files/clip/clip.json`（`{version, rev, items}`，进程锁 + `clip.lock` 文件锁 + 原子写，0600；坏了改名 `clip.json.bad-<时间>` 再当空的，坏条目单独丢掉）；图片在 `data/files/clip/img/<id>.<ext>`，缩略图 `thumbs/`。图片**不进快传的文件列表**，不占快传的保留 / 清理。每条 `id, kind(text|image), text, ext, size, w, h, device, by, created, pinned, seq`。
- **限制**：文字 ≤64KB（UTF-8 字节，去控制字符，保留换行 / Tab）；图片 ≤10MB，只收 PNG / JPEG / WebP / GIF——请求头 `Content-Type` 要在白名单里，**内容按魔数认**（认不出 415，声明 png 实际 jpeg 按 jpeg 存）。未置顶最多 50 条，超出删最旧的未置顶（连同图片）；置顶不计入、最多 50 条。设置 `files_clip_keep_days`（默认 7，0–365，0 = 不过期，置顶不过期）、`files_clip_notify`（1 / 0，默认 1），在快传「设置」弹窗或插件页改。tick 顺带清过期和没有记录的图片。
- **来源设备**：浏览器发的按 UA 粗分（iPhone / iPad / Android / Windows / Mac / Linux / 浏览器）；Agent 发的「Agent · 名字」，联动规则发的「联动规则」，插件发的「插件 · 名字」。
- **接口**（全部要登录；GET 列表和所有 POST 要 `X-WB: 1`；POST 查 `Origin` 和 `Sec-Fetch-Site` 同源）：`GET /api/files/clip?since=<rev>`（`rev` 每次增删改 +1；since 等于当前 rev 时 `changed:false`、不回列表）；`POST /api/files/clip`（`stream_post`：`application/json {text}` 请求体 ≤512KB，或 `image/*` 原始字节 ≤10MB 流式写盘；可选头 `X-WB-Push: <本机推送地址>`）；`GET /api/files/clip/img?id=[&thumb=1][&dl=1]`（复用快传 `core.serve`：nosniff、CSP sandbox、Range）；`POST /api/files/clip/pin {id, pinned}`、`/api/files/clip/delete {id}`、`/api/files/clip/clear {}`（清空未置顶）。路由是精确匹配，所以单条操作把 id 放在请求体里，不放路径。
- **通知**：新建一条（浏览器 / Agent / 联动 / 插件都算）在后台线程里 `webpush.send("剪贴板", "<设备> · 文字前 60 字 | [图片]", "/?mode=files&view=clip", tag="wb-clip")`，不阻塞请求。推送订阅本身没有设备标识，所以页面把本机 `pushManager.getSubscription().endpoint` 放在 `X-WB-Push` 头里，`webpush.send(..., exclude=地址)`（新增参数，只增）跳过发送设备自己；读不到就全部推送。`files_clip_notify=0` 不推。
- **能力**（provider `files`）：`clip.latest`（read，`{limit≤20}`，新的在前；文字给全文，图片只给 `mime/size/w/h`）；`clip.push`（write，`{text}` ≤64KB，`meta={"rule_action": True}`，`undo=` 删掉那一条：联动规则能把内容推到剪贴板；Agent 直接调（能撤销，§11.5）；别的包 / 插件调 403 `cross_write`；只能发文字）。
- **事件** `clip.added`：`{id, kind, text(前 500 字，图片为空), device, created}`，`dedupe_key=id`；写盘之后 emit，出错不影响请求。规则里用 `clip.push` 当动作时注意别绕圈（总线超过 3 层会丢，但最好加条件，例如只转 `device == "iPhone"` 的）。
- **页面**：网页**不能自动监听系统剪贴板**——电脑上在框里 Ctrl/⌘+V 后点「发送」（Ctrl/⌘+Enter 也行）；「粘贴并发送」调 `navigator.clipboard.read()` / `readText()`（浏览器会要权限，失败提示手动粘贴并聚焦文本框）。粘贴时剪贴板里有文字就当文字（Excel / Word 复制会顺带一张图），只有图片才直接发图片；拖图片进来直接发。「复制」：文字 `clipboard.writeText`，失败退回隐藏 textarea + `execCommand("copy")`；图片 `ClipboardItem`（非 PNG 先用 canvas 转 PNG；Safari 要求在点击当下建 ClipboardItem，所以内容给 Promise），不支持时提示点「下载」或点开长按保存。页面可见且在本分段时每 5 秒按 `since` 检查，隐藏时停，切回立即查一次。

`packs/` 与 `plugins/` 是不同信任边界：第一方包是随仓审阅的代码，在工作台进程内运行；这不构成任意外部代码的沙箱或授权。用户自定义 `plugins/<id>/plugin.py` 不在工作台进程里导入，只在独立子进程里执行（见 §0.3）；不能通过新增一方包路径来规避这条边界。


---

## 1. 一个插件长什么样

```
plugins_draft/<id>/     ← 开发中（Agent 只能写这里）
  manifest.json         ← 必须：说明书（不执行代码就能读，用户启用前看的就是它）
  plugin.py             ← 可选：需要写逻辑时才有；只写 manifest 的叫「配置型插件」，最安全，优先用
  README.md             ← 可选

plugins/<id>/           ← 用户点「启用」后由内核复制过来，Agent 不能直接写
data/plugins/<id>/      ← 插件运行数据，由内核管理，和代码分开（代码回滚不会动数据）
```

`<id>`：小写英文、数字、下划线，2–32 个字符，以字母开头，例如 `price_alert`。目录名就是 id，全局唯一。

---

## 2. manifest.json

插件 API **v2**（2026-11-29 第三期）：插件对外的东西只有三种，全部写在 manifest 里，启用时内核登记、停用 / 删除时自动注销——
**能力**（`provides`，进能力注册表，别的插件、Agent、首页卡片、页面都按能力名调）、**事件**（`emits`，进事件总线，用户在「联动」里配规则）、**日程来源**（`calendar`，进首页日历汇总）。
以示例插件「客户拜访」`docs/examples/visit_log/` 为准（能直接打成 ZIP 上传）：

```json
{
  "id": "visit_log",
  "name": "客户拜访",
  "desc": "记客户拜访和下次跟进日期：跟进日上首页日历，记一次拜访会发事件，可以配联动",
  "version": "1.0.0",
  "api_version": 2,
  "provides": [
    {"name": "visit_log.list", "mode": "read", "desc": "列出最近的客户拜访（可按客户名筛选）",
     "schema": {"customer": {"type": "string", "max": 60, "desc": "客户名，包含即可，可省"},
                "limit": {"type": "integer", "min": 1, "max": 200, "desc": "最多几条，默认 50"}}},
    {"name": "visit_log.add", "mode": "write", "desc": "记一次客户拜访（可带下次跟进日期）", "rule_action": true,
     "schema": {"customer": {"type": "string", "required": true, "max": 60, "desc": "客户名"},
                "note": {"type": "string", "max": 500, "desc": "聊了什么"},
                "next_date": {"type": "string", "max": 10, "desc": "下次跟进日期 YYYY-MM-DD，可省"}}}
  ],
  "emits": [
    {"name": "visit_log.added", "desc": "记了一次客户拜访",
     "schema": {"id": {"type": "string", "required": true}, "customer": {"type": "string", "required": true},
                "note": {"type": "string"}, "next_date": {"type": "string"}},
     "sample": {"id": "v-1", "customer": "华东客户", "note": "谈了报价", "next_date": "2026-12-05"}}
  ],
  "calendar": {"label": "客户跟进", "color": "#2563eb"},
  "cards": [{"id": "recent", "title": "最近拜访", "capability": "visit_log.list", "type": "table", "every": 300, "params": {"limit": 8}}],
  "menu": {"title": "拜访", "order": 60}
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 同目录名。不能用内核 / 内置插件的领域名（`todos`、`calendar`、`notes`、`files`、`mindmap`、`mail`、`agent`、`rules`、`data`…，完整名单见 `wbcore/plugins/host.py` `RESERVED_IDS`），也不能和别人已登记的能力 / 事件前缀撞名 |
| `name` / `desc` | 是 | 给用户看的名字和一句话说明（用人话，不写技术词） |
| `version` | 是 | 每次修改递增，内核按版本留档，可回滚 |
| `api_version` | 是 | 写 `2`。写 1 或还留着旧的 `actions` 都校验不过（插件显示「出错」，提示怎么改；不影响工作台和别的插件启动） |
| `provides` | 否 | 能力列表（最多 30 个），见下表 |
| `emits` | 否 | 事件列表（最多 20 个），见下表；插件里用 `ctx.emit` 发（§4），页面用 `WB.emit`（§2.3） |
| `calendar` | 否 | `{"label": "日历里显示的来源名", "color": "#rrggbb"}`（都可省）。写了就有日程来源 `calendar.source.<id>`，内核调 `handle(ctx, "calendar.source.<id>", {"from", "to"})`（§3），结果进首页日历和 Agent 的 `calendar.list`；日程项格式见 §12 |
| `schedule` | 否 | 5 段 cron（分 时 日 月 周）；插件启用后由当前 cron 调度调用 `run(ctx)`，不是持久化任务队列：按用户设备时区（§22；没上报 = 北京时间）每分钟检查一次，单进程、尽力而为，错过的时点不补跑，上一次还没跑完就跳过这一次 |
| `timeout` | 否 | `{"run": 秒}`：定时任务 `run(ctx)` 的时限（1–600，默认 60）。能力的时限写在 `provides[].timeout` |
| `source` | 否 | 配置型数据源（不写代码），自动有只读能力 `<id>.source`，见 2.2 |
| `menu` | 否 | 插件页顶部分段里的入口（侧栏只有一级的「插件」，不给每个插件挂子菜单，见 2.4）。不写 = 用 `name` 当名字；`{"title": "拜访", "order": 60}` 改名字（≤12 字）和顺序（小的在前，默认 50）；`false` = 不出现在分段里 |
| `cards` / `settings` | 否 | 首页卡片（2.1）、设置项（text / number / secret，`ctx.setting(name)` 读） |

**`provides[]`（一个能力）**——只认这些字段，写了别的会报「不认识的字段」：

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | 是 | 能力全名，**必须以「`<插件 id>.`」开头**（`visit_log.add`），小写、点分 2–4 段；插件只能提供自己名下的能力，不能冒充内核或别的插件；同一个 manifest 里不能重名 |
| `desc` | 是 | 一句话说明（≤300 字），Agent 靠它判断什么时候用 |
| `mode` | 是 | `read`（只读）/ `write`（会改数据）。会改数据就写 write：别的插件不能直接调它（403 `cross_write`）；用户插件的 write 目前没有撤销钩子，Agent 每次调都会弹窗问用户（§11.5） |
| `risk` | 否 | `normal`（默认）/ `high`：删除、对外发送、花钱、访问外部服务写 high——Agent 每次调都在会话里出确认卡片，别的插件和页面不能发起，插件页「试一下」先弹确认 |
| `ask` | 否 | 只给 `write`：`send` / `delete` / `restore` / `spend`；Agent 每次调用都要用户确认，不受撤销钩子和总开关影响。第一方用 `r.capability(..., ask=...)`，用户插件在 `provides[]` 写此字段；不能用作联动规则动作 |
| `schema` | 否 | 参数说明，写法同 §11.3（`string / integer / number / boolean / array / object`，`required`、`max`、`min`、`enum`、`desc`）。内核按它校验和转换，`handle` 收到的 `args` 已经合格 |
| `rule_action` | 否 | `true` = 能当联动规则的动作（只限 `mode: write` 且 `risk: normal`）。规则调用时 caller 是 `rule:<规则 id>`，用户保存规则 = 同意它的动作 |
| `agent` | 否 | `false` = 不出现在 Agent 工具清单（默认出现） |
| `timeout` | 否 | 这个能力的时限，1–120 秒（默认 15），到点整组 kill 子进程 |
| `label` | 否 | 插件页 / Agent 清单里显示的来源名（≤40 字，默认插件名） |

**`emits[]`（一个事件）**：`name`（必须以「`<插件 id>.`」开头，点分 2–3 段）、`desc`（必填）、`schema`（payload 字段，`string / integer / number / boolean / array`）、`sample`（示例 payload，要过 schema，联动页「试运行」默认用它）、`label`。事件的投递语义、规则写法见 §14。

`schedule` 到点由内核在子进程里调 `run(ctx)`。Cron 的日期规则按常见 Cron 语义：分、时、月必须匹配；日和星期两项都受限时取 OR；其中一项为 `*` 时，由另一项决定。

**插件页怎么显示结果**（`handle` 返回的 dict，自动排版，不用写 HTML）：`msg` 显示成一行提示（`ok: false` 时标红）；值是「对象数组」的键排成表格（列取前 10 个键，最多 300 行）；「普通数组」排成编号列表；其余键排成两列「名称 / 值」；底下可展开看原始 JSON。所以想让用户看清楚，就返回 `{"msg": "共 3 条", "items": [{"品名": "样品 A", "价格": 7800}, ...]}` 这种形状。

**停用、删除、升级时自动收尾**：停用（含连续出错 5 次自动停用）→ 能力、事件、日程来源全部注销；引用它们（当触发事件或动作）的联动规则标「失效」并暂停，规则本身保留；重新启用后规则**不会自动恢复**，用户在联动页检查后手动「启用」。删除 → 同停用（2026-12-02 起不再动 `data/cap_grants.json`，那份旧授权只留底不再读）。升级（草稿启用新版、退回旧版）→ 只把新版不再提供的能力 / 事件对应的规则标失效。

---

### 2.1 首页卡片 `cards`

```json
"cards": [{"title": "最近拜访", "capability": "visit_log.list", "type": "table", "every": 300, "size": "half", "params": {"limit": 8}}]
```

- 最多 4 张；`capability` 只能是本插件 `provides` 里 `mode: read` 的能力（或 `<id>.source`）；`params` 按它的 schema 传。旧写法 `"action": "list"` 校验不过。`type`：`list`（取结果里第一个数组，每条显示 title/name/标题 + desc/time/摘要，有 link 就能点）、`table`（前 8 行、前 5 列）、`metric`（`value` / `unit` / `label` / `delta`）、`text`（`text` 或 `msg`）。
- `every` 30–86400 秒，页面看不见时不刷新；出错按 1→2→4…最多 30 分钟退避，已显示的数据保留。
- 只有已启用的插件上首页；标题点进去是插件自己的页面。
- **完整规范（数据格式、字数上限、空和出错、同源链接、手机尺寸、示例、设计检查清单）见 §18**；可选 `id`（1–24 个小写字母 / 数字 / 下划线）让「编辑首页」稳定记住这张卡。

### 2.2 配置型数据源 `source`（不写代码）

```json
"source": {"type": "json", "url": "https://example.com/api?key={token}", "path": "data.items",
           "fields": {"名称": "name", "现价": "price.now"}, "max": 50, "every": 600},
"settings": [{"name": "token", "label": "接口令牌", "type": "secret"}]
```

- `type`：`json`（`path` 点号取层，数字是下标）、`rss`（RSS/Atom → 标题/链接/时间/摘要；带 DOCTYPE/ENTITY 的不解析）、`csv`（第一行是表头）。
- `{设置项名}` 用插件设置里的值替换（URL 编码），密钥放设置，不写进 manifest；没填会提示先填。
- 自动有只读能力 `<id>.source`（不能再自己在 provides 里声明同名能力），首页卡片、Agent、别的插件都能用。缓存 `every` 秒；源出错时返回上次数据并标 `stale`，失败后 60 秒内不重试；改了设置缓存作废。
- **Agent 确认限制（当前实现缺口）**：`source` 会自动成为 Agent 可调用的只读能力，但目前不能配置 `risk: "high"`，所以 Agent 调用它不会逐次确认。当前也没有单独关闭 `source` 的 Agent 可见性开关；启用外部 `source` 就会把未逐次确认的外部读取能力提供给 Agent，这与权限约定不符。运行时补齐确认前，不要启用需要 Agent 访问的外部 `source`；这项限制仅写在文档里，当前代码不会阻止此配置。
- 访问规则和 `ctx.http_get` 一样：只 http/https、不访问内网地址、不跟重定向、响应最大 2MB、结果最大 256KB。

### 2.3 页面插件 `page/`

```
plugins/<id>/page/index.html   ← 入口（可再放 .js .css .png .svg 等，最多 4 层目录，单文件 2MB）
```

```html
<script src="/plugin-sdk.js"></script>
<script>
WB.call("list", {limit: 20}).then(function (r) { /* r 就是 handle 返回的 dict */ });
WB.call("add", {customer: "华东客户"});                 // 短名 = 自己的能力 visit_log.add
WB.call("notes.search", {q: "报价"});                   // 全名 = 别人开放的 read 能力（别人的 write 一律 403 cross_write，改发事件）
WB.emit("added", {id: "v-1", customer: "华东客户"});     // 发自己在 emits 里声明的 visit_log.added
</script>
```

- `WB.call(能力名, 参数)` / `WB.emit(事件名, payload, dedupeKey)` 都返回 Promise；失败 reject 一个 `Error`，带 `status`（HTTP 状态码）和 `error`（如 `cross_write`）。
- **身份**：服务端返回页面 HTML 时注入 `<meta name="wb-plugin-token">`（HMAC(插件 id + 当前登录会话)，换会话、服务重启都失效，刷新页面就有新的），SDK 把它放在 `X-WB-Plugin` 头里调 `POST /api/plugin-page/call|emit`。服务端**只按令牌**认调用方 `plugin:<id>`，请求体里自报的插件 id 一律不认；伪造 / 过期 / 别的会话的令牌返回 403。权限和插件后端一样：read 直接调，write 调别人的要授权（调自己的不用），high 不能从页面发起。
- 启用后：在「插件」页顶部分段点插件名，页面顶部用 iframe 加载 `/plugin-ui/<id>/index.html`（同源、要登录，高度自动跟内容）。按决定这是**可信**页面，能读到同源的其他页面；令牌防的是误用和伪造请求体，不是隔离边界。
- 草稿：插件页「预览页面」在沙箱 iframe 里打开（响应头 CSP `sandbox`、`connect-src 'none'`，拿不到登录态）；`WB.call` 经工作台页面转到草稿试跑，**只能调本插件草稿的 read 能力**（write 返回 403，去草稿卡片上「试跑」），数据在 `data/plugins_draft/<id>/`；`WB.emit` 在预览里直接拒绝。预览地址带签名，任务结束或进程重启后失效。

### 2.3.1 前端公共库 WBC（2026-11-28）

**是什么**：`static/wb-common.js`，挂全局 `window.WBC`，ES5、无依赖。工作台外壳页（所有 `render_shell` 出的页面，含第一方包页面，它们都在播放器宿主的同源 iframe 里）在 `<head>` 里同步加载一次，所以包的脚本、`webui.py` 内联脚本可以直接用。播放器宿主顶层页 2026-12-02 起也加载一次（实时更新的唯一连接由它开，§20）；聊天页 `chat.html`、指挥中心、随手记公开分享页 `/n/<token>` **不加载**（公开页是独立页面，`notes-code.js` 自带最小 `esc`）。和页面插件 SDK 的 `window.WB` 是两个东西：`WB` 是页面插件 SDK（`WB.call`/`WB.emit`/`WB.askAgent`/`WB.tabs`），`WBC` 是通用小工具，名字不冲突；`WB.askAgent` 在插件页里需要加载交给 Agent 弹窗时，会先补加载 `wb-common.js`。

| 函数 | 说明 |
|---|---|
| `WBC.esc(s)` / `WBC.escAttr(s)` | 转义 `& < > " '`，`null/undefined` → `""`；文本和属性值都用它 |
| `WBC.toast(text, {id, cls, ms, err})` | 轻提示；给 `cls` 就用页面自己的样式（`cls show` / `cls show err`），不给用内置样式；默认 2.6 秒 |
| `WBC.api(method, url, body, opts)` | `fetch` 封装，自动带 `X-WB: 1` 和 `credentials: same-origin`，有 body 才带 JSON 头；返回 Promise<JSON>。非 2xx / 不是 JSON / 断网 → reject `Error`，带 `status`（断网 0）、`message`（优先服务端 `msg`）、`data`。`opts.strict`：JSON 的 `ok!==true` 也 reject；`opts.soft`：从不 reject（能解析就给 JSON，否则 `{ok:false,msg,status}`）；`opts.fail`/`opts.net` 改默认文字；`opts.cache` |
| `WBC.post(url, body, opts)` | `api("POST", url, body \|\| {}, opts)` |
| `WBC.xhr(method, url, body, cb, {raw, ctype, net})` | 回调式，返回 XHR（要 `abort()` 时用）；`cb(json 或 {ok:false,msg}, status)` |
| `WBC.two(n)` / `WBC.ymd(d)` / `WBC.hm(d)` | 补零两位 / `YYYY-MM-DD` / `HH:MM`（本机时区，`d` 省略=现在）。页面上的「今天」就用 `WBC.ymd()`（= 设备系统时间，2026-12-06） |
| `WBC.devTz()` | （2026-12-06）`{tz: IANA 名或 "", offset: 分钟，东为正}`；页面载入时 WBC 自动把它报给服务器，插件不用管 |
| `WBC.onData(types, fn)` | （2026-12-02）别处改了数据时回调，见 §20。返回取消函数 |
| `WBC.clientId()` | 本标签页的 id（同源写请求自动带请求头 `X-WB-Client`，见 §20） |
| `WBC.staleBar(host, opts)` / `WBC.byText(changes)` | 「这条刚被 X 改过 · 载入最新」提示条 / 谁改的，见 §20.4 |

**怎么用**：第一方包和内核页面直接 `WBC.xxx`，不要再自己写 `esc`/`api`/`toast`/`post`；想少改代码可以留一个薄别名（`function esc(s){return WBC.esc(s)}`）。改了 `wb-common.js` 要同步 `views_assets.WB_COMMON_VER` 和 `pluginui.SDK_JS` 里的 `CV`。

**页面插件能不能用**：能，但要自己引：`<script src="/static/wb-common.js?v=20261206tz1"></script>`（`/static/` 公开）。正式页面同源、有登录态，`WBC.api` 可以调工作台接口；草稿预览在沙箱里（`connect-src 'none'`、没登录态），`esc`/`toast`/日期能用，`WBC.api` 一定失败——调能力始终用 `WB.call`。

### 2.4 导航规矩（全站统一，插件也照这个来）

- **侧栏只放一级入口**，不挂子菜单。插件不能往侧栏加东西；`menu` 只决定它在「插件」页顶部分段里叫什么、排第几。
- **切换子页面**（同一功能下的几个页面，比如「概览 / 明细 / 设置」）放在自己页面最顶上，用分段切换：
  ```html
  <script src="/plugin-sdk.js"></script>
  <div id="tabs"></div>
  <script>WB.tabs("#tabs", [["sum","概览"],["list","明细"]], "sum", function (k) { /* 切换内容 */ });</script>
  ```
  也可以直接写 `<nav class="seg-tabs"><a class="on" href="?v=sum">概览</a><a href="?v=list">明细</a></nav>`，SDK 会给它和工作台一样的样式（跟随浅/深主题，手机上等宽铺满）。不要自己另做一套侧栏、抽屉菜单或标签样式。
- **筛选同一份列表**（全部 / 重要、按类别、按主题）用页面顶部的一排筛选标签，不算子页，也不进侧栏。
- **播放器 iframe 中的 GET 表单**：工作台主内容会放在播放器宿主的 iframe 中。同源普通链接点击由外层导航代码补上 `_wb_player_frame=1`，但原生 GET 表单提交、脚本直接导航或脚本提交表单不保证经过该处理。凡是在工作台根路径 `/` 提交页面并希望留在当前工作台 iframe 的表单，都必须显式保留这个查询参数；不要依赖浏览器的 `Sec-Fetch-Dest` 请求头，反向代理可能会移除它。
  ```html
  <form method="get" action="/">
    <input type="hidden" name="_wb_player_frame" value="1">
    <!-- 继续保留本表单自己的 mode、筛选值等 hidden/input 字段 -->
  </form>
  ```
  缺少该参数时，服务端可能返回播放器宿主页，导致播放器在现有播放器 iframe 里再嵌套一层。页面插件优先用 `WB.tabs`、`WB.call` 和页面内状态切换，不要用根路径 GET 表单把整套工作台加载进插件 iframe。
- 内置插件包同理：`r.nav(...)` 只登记一级入口，`sub=` 参数已停用（传了也不显示，启动日志会提示）；子页用 `from wbcore.util import seg_tabs` 生成同样的分段。

### 2.5 Agent 介入（方向，2026-11-27：大部分插件都要让 Agent 介入，提高办公效率）

设计插件时必须先回答下面三问，写进插件的 README 或 manifest 的 `description`；某一问的答案是「不需要」，要写一句理由：

1. **从哪里交给 Agent**：用户在哪个对象上（一行记录、一个文件、一张卡片、一段选中内容）点「交给 Agent」。统一用平台弹窗 `WB.askAgent({...})`（第一方包用 `WBHandoff.open`），带上对象的 type/id/name/summary 和 2–5 条本插件的常用指令模板；不要自己另做发消息的入口（见 §13）。
2. **Agent 能调什么**：开放哪些能力（读取、查询、生成）——登记 `r.capability(...)` 就自动成为 Agent 工具，`GET /api/agent/plugins/tools` 能看到；会改数据的标 `mode="write"`，删除、对外发送、花钱等标 `risk="high"`（见 §11）。
3. **结果怎么回来**：Agent 的产出写回到插件里（新版本、新记录、草稿、批注），不要只停在聊天里；写回后通知用户（工作台消息，会走手机推送）。原数据默认保留，覆盖或删除要用户确认。

参考实现：第一方「文件快传」包 `packs/files/`（交给 Agent → `files.*` 能力 → `files.save_version` 写回成新版本 → 通知）。

另外检查两条（2026-11-28）：

- **本插件的数据或能力能不能给别的插件、日程、Agent 用**：能开放的登记成能力（只读数据 `data.<name>`、查询/操作 `<领域>.<动作>`、日程 `calendar.source.<id>`，见 §11）；也想想能不能直接按能力名用别人已经开放的（登录后的 `GET /api/capabilities` 可查能力清单；旧插件授权页已移除，旧地址会跳转到系统设置）。不开放的写一句理由。
- **有日期的数据考虑接入日程**。插件里有提醒日期、到期日、交期、检修日这类数据的，登记 `calendar.source.<id>` 能力接进首页日历（见 §12），Agent 用 `calendar.list` 就能一起看到，需要提醒的标 `notify` 当天 9 点推到手机；没有日期数据或不适合进日历的写一句理由。

## 3. plugin.py

只用 **Python 标准库**（部署环境不保证有 `requests`，也不许 `pip install`）。兼容 Python 3.9：f-string 的 `{}` 里不要写反斜杠。示例 `docs/examples/visit_log/plugin.py`：

```python
def handle(ctx, name, args):
    """name 是能力全名（provides 里的 name；日程来源是 calendar.source.<插件 id>），args 已按 schema 校验过。返回 dict。"""
    if name == "visit_log.list":
        return _list(ctx, args)
    if name == "visit_log.add":
        return _add(ctx, args)          # 里面 ctx.store.set(...) 后 ctx.emit("visit_log.added", {...}, dedupe_key=item["id"])
    if name == "calendar.source.visit_log":
        return _calendar(ctx, args)     # args {"from", "to"}（YYYY-MM-DD）→ 返回日程项列表（§12）
    return {"ok": False, "msg": "不认识的能力 %s" % name}


def run(ctx):
    """可选。manifest 里有 schedule 才会被定时调用。"""
    pass
```

- 声明了 `provides` 或 `calendar` 就必须有 `handle`；写了 `schedule` 就必须有 `run`。
- 能力返回 dict（能转 JSON，≤256KB；没写 `ok` 自动补 `ok: true`）；日程来源返回日程项列表（或 `{"events": [...]}`）。
- 不要在模块顶层做联网、读文件、死循环之类的事；只定义函数。
- 出错就让异常抛出来或返回 `{"ok": False, "msg": "..."}`；抛异常、超时、进程崩溃都记日志并计一次失败，连续 5 次自动停用（停用时规则失效，见 §2 末尾）。
- 每次调用起一个独立子进程（`python3 -I wbcore/plugins/child.py`，环境变量清空，工作目录是 `data/plugins/<id>/`）；超时整组 kill（孙进程一起），崩溃、`sys.exit`、死循环都带不走工作台。同一插件同时最多 4 个能力子进程，多了返回 429。

---

## 4. ctx：插件能用的东西

插件**只通过 `ctx`** 拿数据和做事，不要自己发 HTTP 去调工作台的 `/api/...`（那些要登录，插件调不通），也不要 `import app`。

| 用法 | 作用 |
|---|---|
| `ctx.id` / `ctx.api_version` | 插件 id、内核 API 版本（现在是 2） |
| `ctx.call(name, args)` | **按能力名调用**（本插件、内核、第一方包、别的用户插件的都行），以 `plugin:<id>` 身份走能力注册表，返回 dict，**不抛异常**：成功是能力的结果，失败是 `{"ok": False, "error", "msg"}`；都带 `"status"`（HTTP 状态码）。read 直接调；write 只能调自己的，调别人的一律 403 `cross_write`（改发事件 `ctx.emit`，交给联动规则或 Agent）；high 插件不能发起（403 `needs_confirm`）；没人提供 404、提供方停用 409、超时 504、嵌套超过 3 层 508。限流：一次运行最多 50 次、同一插件每分钟 120 次，超了 429。时限不超过本次调用剩下的时间 |
| `ctx.emit(name, payload, dedupe_key=None)` | 发本插件在 `emits` 里声明的事件，返回事件 id；没声明、别人的事件、payload 不合格、每分钟超过 60 次都返回 `None` 并记日志（不抛异常）。`dedupe_key` 是「同一个对象」的键，规则冷却按它算（§14.2） |
| `ctx.data("work_records")` / `ctx.data("notes")` / `ctx.data("<包>")` | 工作记录 / 随手记摘要 / 插件包登记的只读数据（只读副本），没有数据返回 `None`；就是 `ctx.call("data.<名>")` 的结果里的 `data` |
| `ctx.store.get(key, default)` / `set(key, value)` / `delete(key)` / `keys()` | 插件自己的持久数据，存在 `data/plugins/<id>/store.json`；值必须能转 JSON，总共 ≤ 1MB；`get` 给的是副本 |
| `ctx.setting(name)` | 读用户在插件页填的设置；没填返回 `None` |
| `ctx.notify(text, agent=None)` | 在提醒聊天里发一条「【插件·名字】…」（会推手机）；`agent` 填已有 Agent id 则发到它的聊天；每小时最多 20 条；返回是否发出 |
| `ctx.http_get(url, timeout=10, headers=None)` | 访问外部 http/https 网址，返回 `{"ok", "status", "text", "json", "error"?}`，**不抛异常**；超时 ≤ 20 秒、响应 ≤ 2MB；不能访问本机和内网（跳转也查） |
| `ctx.log(msg)` | 写 `data/plugins/<id>/plugin.log`，插件页能看到最近 20 条；含 token/key/password 的值会被打码，但仍别写密钥 |

`ctx.data(name)` 读的是能力注册表里的 `data.<name>`（提供方没启用或没有数据返回 `None`，调用记审计）；字段就是工作台现有缓存的原样结构（如 `{"ok", "data": [...], ...}`），读之前先判 `None`。
写插件前先看 `GET /api/agent/plugins/tools`有哪些能力可以直接 `ctx.call`，别重做：比如搜随手记用 `notes.search`、看导图用 `mindmap.list` / `mindmap.read`（多张导图，按 id 读）、新建导图交给 Agent 或联动规则（`mindmap.create` 是 write，插件不能直接调）。

## 5. 静态诊断与安全边界

- 这些 AST 规则仅作为代码诊断，不是沙箱，不足以阻止绕过，也不能保证运行时安全。
- `plugin.py` 不在工作台进程里导入，只在子进程里执行；子进程可以直接联网、读写自己的数据目录（个人自用从宽）。下面的规则命中只在插件页列「提示」，不挡启用；仅供参考。
- 不能 import：`subprocess`、`ctypes`、`multiprocessing`、`socket`、`shutil`、`pty`、`signal`、`importlib`、`builtins`、`app`、`wbcore`；不能相对导入。
- 不能调用：`eval`、`exec`、`compile`、`__import__`、`open`、`breakpoint`、`input`、`globals`、`setattr`、`delattr`；不能用 `os.system/popen/remove/rename/environ/...` 这类改系统的方法；不能访问 `__xxx__` 属性。
- 字符串里不能出现工作台密钥文件名（`auth.json`、`sessions.json`、`agent_tokens.json`、`navidrome.json`、`qweather_key`）。
- 运行数据只用 `ctx.store`；不硬编码密码、token；不 import 别的插件。
- `handle` 必须返回 dict（能转 JSON，≤ 256KB；日程来源返回列表）；声明了 `provides` 或 `calendar` 就要有 `handle`，声明了 `schedule` 就要有 `run`。

**运行边界：**自定义 `plugin.py` 当前会在独立子进程执行；超时会强制结束该子进程，AST 规则只提供诊断提示，不挡启用，也不是安全隔离。子进程与工作台使用相同 OS 用户，可以直接联网并访问该用户有权读取的文件；只上传信任来源的代码。此边界与第一方 `packs/` 的进程内受信任代码不同。

## 6. 测试（写完必须自己测）

当前推荐安装方式：在「插件」页选择 ZIP 并点「上传 ZIP 并校验」。ZIP 根目录直接放 `manifest.json`（不能额外套一层目录），可选 `plugin.py`、`README.md` 和 `page/` 页面资源。服务端会限制文件大小/类型、拒绝路径穿越、符号链接和特殊文件，并按 **v2 协议**校验 manifest（`provides` / `emits` / `calendar`、名字前缀、保留 id、未知字段；旧 `actions` 直接报错并说明怎么改）、入口和代码；上传只会创建草稿，不写正式 `plugins/`，不执行或启用代码。带页面的草稿可先预览；声明了 `provides` / `calendar` / `schedule` 的草稿须试跑成功，然后点「标记为 ready」，最后仍需用户单独点「启用」。没有需要执行的 Python 入口时，静态校验通过即可 ready。

上传限制：压缩包最多 8MiB；解压后最多 8MiB、50 个文件、单文件最多 2MiB（`manifest.json`、`plugin.py` 和 `README.md` 分别按其现有上限）；只接受根目录 `manifest.json`、`plugin.py`、`README.md` 与 `page/` 下已支持的静态资源。带 `page/` 时必须有 `page/index.html`。第一方 `packs/` 包（如 mindmap）不能通过用户插件 ZIP 上传，必须随项目代码发布；要上传安装整包功能请做成扩展包（§21，插件页「安装扩展包」，和用户插件 ZIP 是两个入口）。

上传并非安全沙箱：静态扫描和子进程试跑都不能隔离任意恶意代码。只上传信任来源的代码；Python 代码在工作台服务端的独立子进程运行，但仍与服务使用同一 OS 用户；预览页通过 sandbox iframe 隔离，但启用后的页面按可信同源代码处理。

Agent 写的插件（`wbcore/plugins/drafts.py`）在草稿区试跑，**不会**加载进正在运行的工作台。所有接口带 `Authorization: Bearer <Agent 令牌>`：

```
POST /api/agent/plugin/propose  {"plugin": "visit_log", "title": "客户拜访", "desc": "做什么、怎么用", "conv": "会话或群 id（可省）"}
GET  /api/agent/plugin/tasks                     # 看任务状态：proposed 等用户点「做」/ approved 开发中 / ready 等启用 / enabled / cancelled
GET  /api/agent/capabilities                     # 已有插件和能力、ctx.data 能取的数据名、限制
GET  /api/agent/plugins/tools                    # 能力注册表全量：写之前看哪些能力能直接 ctx.call
GET  /api/agent/dev-doc                          # 本文
GET  /api/agent/fs/list?path=plugins_draft/visit_log/
GET  /api/agent/fs/read?path=plugins_draft/visit_log/plugin.py   # 也能读 plugins/；docs 只允许 docs/PLUGIN_*.md
POST /api/agent/fs/write   {"path": "plugins_draft/visit_log/plugin.py", "content": "..."}   # 只能写自己获批、开发中的草稿
POST /api/agent/fs/delete  {"path": "plugins_draft/visit_log/old.py"}
POST /api/agent/plugin/upload  <原始 ZIP 请求体>    # Content-Type: application/zip；必须带 X-Plugin-Task: <已获批任务 ID>
POST /api/agent/exec       {"plugin": "visit_log", "capability": "visit_log.add", "args": {"customer": "华东客户"}}   # capability 可写短名 "add"
POST /api/agent/exec       {"plugin": "visit_log", "capability": "calendar.source.visit_log", "args": {"from": "2026-12-01", "to": "2026-12-31"}}
POST /api/agent/exec       {"plugin": "visit_log", "run": true}
POST /api/agent/plugin/ready  {"plugin": "visit_log", "summary": "用人话说功能、用法、自测结果"}
```

- Agent ZIP 上传须用当前 Bearer token 提交获批任务 ID 对应的包；token 所属 Agent 必须与任务创建者一致，manifest 的 `id` 必须与获批任务一致。Agent 上传和 UI 上传都进入同一 `plugins_draft/<id>/`、静态校验、预览/试跑与用户启用流程；Agent API 不提供启用权限。
- ZIP 限制：压缩与解压总量各最多 8MiB、最多 50 个文件、单文件最多 2MiB；拒绝加密包、重复路径、符号链接、特殊文件、绝对路径、`..` 和不支持的文件类型。目录结构须直接以 manifest 为根，不接受外层项目目录。manifest 的 `id` 不能是随仓库发布的包，也不能是已退役的 id（`example`）；插件页上传时任务说明取 manifest 的 `desc`，没有再取 `description`。同一 id 的上一个任务已启用或已取消时，可以再次上传（新版本替换旧草稿）。
- 写入/删除权限：只有任务所属的 Agent 能写/删 `plugins_draft/<id>/`；用户在插件页上传的草稿（`source: "ui_upload"`）任何 Agent 都不能写/删，返回 403。每次写入或删除后，之前的试跑通过记录（`tested_ok`）作废，要重新试跑。
- 既有 Agent 文件写入限制：单文件 256KB、一个草稿最多 50 个文件、扩展名 `.py .json .md .txt .css .js .html .csv .svg`、最多 3 层目录、同一 Agent 10 秒内最多写 20 次；全部写入和试跑记在 `data/plugin_drafts.log`。
- 试跑：和正式插件一样在独立子进程里跑（限时 30 秒），参数按草稿 manifest 的 schema 校验；`store` 写到 `data/plugins_draft/<id>/`（和正式数据分开）；`notify` 不真发、收在结果的 `notify` 里；**`ctx.emit` 不真发、收在结果的 `emitted` 里**；**`ctx.call` 只能调 read 能力**（write / high 返回 403 `draft_readonly`，草稿不能改真实数据）；`log` 和 `print` 收在 `logs` 里；设置先读草稿自己的，没有就读已上线版本的。返回 `{ok, stage, result | error, problems, warnings, logs, notify, emitted, ms}`。旧参数 `{action, params}` 不再认。
- 交付：声明了 `provides` / `calendar` / `schedule` 的代码草稿，改完之后至少试跑成功一次才能 `ready`；纯配置/页面或没有需执行入口的包，静态校验通过即可 ready。`ready` 之后再改文件会自动退回「开发中」，需重新测试（若仍需执行入口）并交付。

至少测：每个能力的正常输入、空输入、格式错误；日程来源给一个日期范围；数据源返回 `None`；`ctx.call` 的对方没装（404）、停用（409）或拒绝（403）时怎么降级。仓库里的完整端到端测试可参考 `tests/test_plugin_example.py`（visit_log：上传 → 试跑 → 启用 → 调用 → emit 触发联动 → 日程 → 卡片 → 页面令牌 → Agent 调 write 弹窗确认 → 停用后规则失效）。

## 7. 交付流程

1. `propose` 提需求 → 会话里出提示，用户在「插件」页「Agent 草稿」或聊天卡片点「做」（不点不能写）。用户点「做」后，工作台以用户身份在会话里发一句「开工」，叫醒你。
2. 升级已有插件时，点「做」会先把上线版本拷进草稿，在它基础上改。
3. 你可在获批后通过 `fs/write` 编写草稿，也可用 `POST /api/agent/plugin/upload` 一次提交 ZIP；两条路径都写入 `plugins_draft/<id>/`。按需要在草稿区试跑 → `ready` 交付。
4. 用户在插件页或交付卡片点「启用」→ 内核检查 → 旧版本备份到 `data/plugin_versions/<id>/<时间>/` → 复制到 `plugins/<id>/` → 启用（登记能力 / 事件 / 日程来源；升级时只把新版不再提供的能力 / 事件对应的联动规则标失效）。草稿试跑数据不会复制到正式数据；新插件使用独立的正式数据目录，升级时沿用已有正式数据。点「不要了」（取消）→ 草稿目录移到 `data/plugin_draft_archive/<时间>-<id>-<任务号>/`（不删，最多留 20 份）；启用成功后草稿也同样移走。所以同一 id 之后可以重新 `propose` 或在插件页重新上传。
5. 上线后草稿移到备份；以后再改，重新 `propose`（点「做」时从上线版本拷一份进草稿）。
6. 上线后：Agent 调你的 write 能力会弹窗问用户（用户插件还没有撤销钩子）；别的插件不能直接调你的 write；规则由用户在「联动」里配，Agent 不能自己启用规则（只能 `rules.propose` 提议）。本流程不提供通用多 Agent 开发编排、任意 Python 代码执行或 Agent 自行启用/停用/reload。

---

## 8. 完整示例：客户拜访（`docs/examples/visit_log/`）

一个 read 能力、一个可当联动动作的 write 能力、一个事件、一个日程来源、一张首页卡片、一个页面。manifest 见 §2，完整代码：

```python
import re
import time
import uuid

DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


def _items(ctx):
    items = ctx.store.get("items", [])
    return items if isinstance(items, list) else []


def _list(ctx, args):
    q = (args.get("customer") or "").strip()
    rows = [x for x in _items(ctx) if not q or q in x.get("customer", "")]
    limit = args.get("limit") or 50
    return {"ok": True, "msg": "共 %d 条" % len(rows), "items": list(reversed(rows))[:limit]}


def _add(ctx, args):
    nd = (args.get("next_date") or "").strip()
    if nd and not DATE_RE.match(nd):
        return {"ok": False, "msg": "下次跟进日期要写成 YYYY-MM-DD"}
    item = {"id": "v-" + uuid.uuid4().hex[:10], "customer": args["customer"].strip(), "note": (args.get("note") or "").strip(),
            "date": time.strftime("%Y-%m-%d"), "next_date": nd}
    items = _items(ctx)
    items.append(item)
    ctx.store.set("items", items[-500:])
    ctx.emit("visit_log.added", {"id": item["id"], "customer": item["customer"], "note": item["note"],
                                 "next_date": item["next_date"]}, dedupe_key=item["id"])
    return {"ok": True, "msg": "已记下", "item": item}


def _calendar(ctx, args):
    start, end = args["from"], args["to"]
    return [{"id": x["id"], "date": x["next_date"], "title": "跟进 " + x["customer"], "desc": x.get("note", "")[:300],
             "notify": True}
            for x in _items(ctx) if x.get("next_date") and start <= x["next_date"] <= end]


def handle(ctx, name, args):
    if name == "visit_log.list":
        return _list(ctx, args)
    if name == "visit_log.add":
        return _add(ctx, args)
    if name == "calendar.source.visit_log":
        return _calendar(ctx, args)
    return {"ok": False, "msg": "不认识的能力 %s" % name}
```

用起来是这样：

- 用户在插件页「试一下」或页面里 `WB.call("add", {...})` 记一笔 → 跟进日出现在首页日历（来源「客户跟进」），当天 9 点推手机。
- 用户在「联动」里配「当 `visit_log.added` 且 `customer` 包含「华东」→ 建待办 `跟进 {{payload.customer}}`」，以后每记一笔华东的客户就自动建待办。
- Agent 的工具清单里自动有 `visit_log.list`（直接能用）和 `visit_log.add`（`needs_confirm: true`：撤销不了，每次在工作台弹窗问用户，用户点「允许这一次」才执行）。
- 别的插件 `ctx.call("visit_log.list", {"customer": "华东"})` 直接能读；`visit_log.add` 是 write，别的插件调 403 `cross_write`——要联动就发事件、配规则。

---

## 9. 检查清单

- [ ] `manifest.json` 写 `"api_version": 2`，字段齐全，`id` 和目录名一致、不是保留领域名，`version` 已递增；没有旧的 `actions`
- [ ] 每个能力名都以「`<插件 id>.`」开头，写了 `desc` 和 `mode`；会改数据的标 `write`；删除 / 对外发送 / 花钱 / 访问外部服务标 `risk: "high"`；能当联动动作的标 `rule_action: true`
- [ ] 每个参数都写进 `schema`（类型、必填、长度）；事件写了 `schema` 和能通过校验的 `sample`
- [ ] `handle(ctx, name, args)` 按能力全名分派；只 `ctx.emit` 自己声明过的事件，带 `dedupe_key`
- [ ] 只用标准库，没有 `requests`、没有 `pip install`
- [ ] 只通过 `ctx` 取数、调别人（`ctx.call`）和发消息，没有自己调 `127.0.0.1` 接口；`ctx.call` 处理了 403 / 404 / 409 的降级
- [ ] 没写插件目录以外的文件，没有硬编码密钥
- [ ] 工作台根路径的原生 GET 表单保留 `_wb_player_frame=1`；在代理可能移除 `Sec-Fetch-Dest` 的情况下仍验证不会嵌套播放器
- [ ] 自测覆盖正常 / 空 / 错误输入和数据源缺失；每个能力和日程来源都在草稿里试跑过
- [ ] 已回答 §2.5 的 Agent 介入三问（交给 Agent 的入口、开放给 Agent 的能力、结果写回），不需要的写明理由
- [ ] 有日期的数据（提醒日、到期日、交期…）写了 `calendar` 接入日程（§12），不接的写明理由
- [ ] 想过本插件的数据或能力能不能给别的插件、日程、Agent 用，也查过能不能直接用别人开放的（`GET /api/agent/plugins/tools`）
- [ ] 设计了首页卡片（`cards`，§18），过了 §18.6 的卡片设计检查清单；不做的写明理由

## 10. Agent 调插件

所有接口带 `Authorization: Bearer <Agent 令牌>`。工具清单就是能力注册表：内核、第一方包、用户插件的能力（`agent` 没写 false 的、提供方已启用的）都在里面，不再有单独的「插件操作」。

```
GET  /api/agent/plugins/tools                       # 每行：capability、params=schema、mode、risk、allowed、needs_confirm、ask、why；顶层 direct
POST /api/agent/plugins/call   {"capability": "visit_log.add", "params": {"customer": "华东客户"}, "conv": "会话或群 id（可省）"}
POST /api/agent/plugins/call   {"plugin": "visit_log", "action": "add", "params": {...}}    # 等价写法：plugin.action = 能力名
GET  /api/agent/plugins/confirm?id=<confirm_id>     # 待确认的状态：pending / running / done / failed / denied / expired
GET  /api/agent/data?name=notes                     # 只读数据 data.<name>（和 ctx.data 一样；work_records 空时给 []）
```

- **read**：直接调（隐私数据看提供方自己的「允许 Agent 读…」开关）。
- **write**（2026-12-02 二期，§11.5）：清单每行的 `needs_confirm` 是此刻要不要问用户——`false` 的直接执行，记进首页「Agent 最近做了什么」，用户 7 天内能撤销；`true` 的（撤销不了、对外发送 / 删除 / 恢复备份 / 花钱、`risk: "high"`、用户关了总开关）返回 **202 `{pending, confirm_id, expires_in, why}`**，工作台每个开着的页面弹 3D 确认窗「Agent 想要 X」[拒绝] [允许这一次]，会话里也有一张后备卡片（同一条记录）；**10 分钟没人处理视为拒绝**。用户允许才执行（执行前再查一遍启停、参数），结果以用户消息回到会话，Agent 会被叫醒。`why` 说明为什么要问。清单顶层 `direct` 是总开关现在的状态。
- 插件停用返回 409，能力不存在返回 404，参数不对 400（消息说明哪个参数）。全部调用记 `data/plugin_calls.log`。
- `/api/agent/data?name=x` 读能力 `data.x`（随手记 / 工作记录 / 插件包登记的），只读包永远只读。

## 11. 能力注册表（插件互通的核心，2026-11-28）

实现：`wbcore/plugins/capabilities.py`。一个**能力** = 一个有名字的操作。提供方登记，调用方只写名字——谁提供、装没装、启没启用都由注册表管，调用方的代码不写死对方。

### 11.1 命名

- 小写，点分 2–4 段，每段 `[a-z][a-z0-9_]*`，全长 ≤ 64：`todos.create`、`notes.search`、`files.read_text`、`mindmap.list`。
- 第一段是**领域**（不一定等于包 id）；动作用动词：`list / search / read / create / update / save_version`。
- **全局唯一**：重名时后登记的报错并记日志（`[capabilities] 登记失败：…`），不覆盖已有的；在包的 `register(r)` 里报错 = 整个包标成「出错」，它已登记的能力全部撤掉。内核能力（`calendar.*`、`todos.*`、`data.work_records`）在包加载前登记，包抢不走。
- 约定名（内核按名字收集，不用另外登记挂载点）：

| 约定名 | 用途 | handler 返回 |
|---|---|---|
| `data.<name>` | 只读数据快照：用户插件 `ctx.data(name)`、Agent `GET /api/agent/data?name=` | `{"ok": True, "data": …}`；只能 read |
| `calendar.source.<id>` | 日程来源，首页日历和 `calendar.list` 汇总（§12）；来源 id = `<id>` | 日程项列表（或 `{"events": [...]}`） |
| `search.source.<类型>` | 全局搜索提供者（§17，2026-11-30）：顶栏搜索、`GET /api/search`、`search.query` 汇总；`agent=False` | `{"items": [...], "more", "partial"}`（或列表） |

### 11.2 登记

```python
r.capability(name, handler, mode="read", risk="normal", schema=None, desc="", timeout=None,
             label="", meta=None, agent=True, undo=None, ask=None)
```

| 参数 | 说明 |
|---|---|
| `handler(args, ctx)` | 返回 dict（= 200）或 `(状态码, dict)`；返回别的会包成 `{"ok": true, "result": …}`。参数不对 `raise ValueError("人话")`（= 400），没权限 `raise PermissionError`（= 403），其他异常 = 500（只打日志，不把异常给调用方） |
| `mode` | `read` / `write`。会改数据的必须是 `write`。manifest 写了 `"read_only": true` 的包只能登记 read |
| `risk` | `normal` / `high`。访问外部服务这类有风险的用 `high`：Agent 每次调都弹窗确认，别的调用方（除了用户本人）403 |
| `schema` | 参数表，见 11.3。`None` = 不收参数 |
| `desc` / `label` | 一句说明（Agent 看它决定怎么用，≤300 字）/ 短名字（插件页和 Agent 工具清单的分组名） |
| `timeout` | 秒，默认 5，最多 120。超时返回 504——**超时的线程不会被杀**，write 能力超时后可能仍在执行，所以写操作要么快、要么把 timeout 设大（文件快传写回设了 60） |
| `meta` | 约定名自己的附加字段，如日程来源的 `{"color": "#2563eb"}` |
| `agent` | 默认 `True`：自动成为 Agent 工具。只给插件用的（返回 HTML 片段之类）设 `False` |
| `undo` | （2026-12-02，可选，只给 write）撤销钩子 `fn(entry, ctx)`；handler 成功后用 `ctx.journal(...)` 说改了哪个对象。见 §19。**有它 Agent 才能直接做**（§11.5），没有就每次弹窗问 |
| `ask` | （2026-12-02 二期，可选，只给 write）`send` 对外发送 / `delete` 删除 / `restore` 恢复备份 / `spend` 花钱：这类操作 Agent 每次调都弹窗问用户，不看撤销钩子和总开关。写错 `ValueError` |
| `meta` 里的 `rule_action: True` | 声明这个 write 能力可以当**联动规则的动作**（handler 要能处理 `ctx.caller == "rule:<规则 id>"`、`ctx.agent` 为空的调用）；没声明的不会出现在联动页的动作下拉框里，保存规则时也会拒绝。见 §14 |

`ctx`：`caller`（调用方，见 11.4）、`agent`（Agent 调用时是 Agent 编号，否则空）、`who`（Agent 调用时是 Agent 编号，否则同 `caller`——提供方核对「交给谁的」就用它）、`conv`（会话）、`depth`（嵌套层数）、`call(name, args)`（以提供方自己的身份再调别的能力，层数自动累计）、`journal(type, id, …)`（2026-12-02，write 成功后告诉内核改了哪个对象，§19）。

### 11.3 schema 写法

```python
schema = {
    "q":     {"type": "string", "required": True, "max": 200, "desc": "关键词"},
    "limit": {"type": "integer", "min": 1, "max": 200, "desc": "默认 50"},
    "done":  {"type": "boolean"},
    "tags":  {"type": ["array", "string"], "max": 500},   # 几种类型都行：按顺序试
    "kind":  {"type": "string", "enum": ["a", "b"]},
}
```

- `type`：`string / integer / number / boolean / array / object`，或它们组成的列表。可简写 `"q": "string"`。
- 字符串 `max` 是字数上限（不写默认 2000），数组 `max` 是项数上限（不写默认 100），数字 `min/max` 是取值范围；`items` 给数组元素类型（`"string"` 等）。
- 温和转换：`"20"` → 20，`"true"/"false"/1/0` → 布尔。`null` 当没传（必填的照样报缺）。
- **不认识的参数、缺必填、必填字符串是空白、类型不对、超长、不在 enum 里都返回 400**，消息说明哪个参数、怎么改；校验不过不会执行 handler。

### 11.4 调用

```python
from wbcore import capabilities
code, out = capabilities.call("pack:ledger", "notes.search", {"q": "报价"})
if code == 200:
    hits = out.get("notes") or []
else:                      # 404 没人提供 / 409 提供方停用 …：降级，不要崩
    m7 = {}
```

`call(caller, name, args, ctx=None, timeout=None)` 从不抛异常（`timeout` = 调用方自己的时限，和能力登记的取小），返回 `(状态码, dict)`；失败时 dict 是 `{"ok": false, "error": 错误码, "msg": "人话"}`。`caller`：`pack:<包 id>`、`plugin:<插件 id>`、`agent:<Agent 编号>`、`rule:<规则 id>`（只有事件总线执行规则动作时能用，别处用返回 403）、`core`、`user`。`ctx={"conv": 会话}` 只在要问用户时有用（会话里发后备卡片、结果发回这里）。包 / 插件调别人的 write 一律 403 `cross_write`（§11.5）。能力超时返回 504 `timeout_pending` 时只表示调用方不再等待：handler 可能仍在执行，不能据此重试；若来自确认队列，先用 `GET /api/agent/plugins/confirm?id=<confirm_id>` 查 `running_late` / `done_late` / `failed` 结果。正常 handler 内调别的能力用 `ctx.call(...)`。

### 11.5 权限模型（2026-12-02 二期重写：能撤销就直接做，撤销不了每次问）

用户不用懂「权限」：**能撤销的事 Agent 直接做，做完记在首页「Agent 最近做了什么」、7 天内一键撤销；撤销不了的事每次问。** 旧的「能力与授权」页、`agent_grant`、`data/cap_grants.json` 不再参与判断（文件保留不删，`POST /api/capabilities/grants` 回 410 + 说明，旧地址 `/?mode=plugins&view=_caps` 302 到系统设置）。判断全在内核 `capabilities.ask_reason(cap)` 和 `capabilities._call`，提供方不用自己查授权。

| 调用方 | read | 能撤销的 write（登记了 `undo=`） | 撤销不了的 write（没有 `undo=`） | `ask=` / `risk="high"` |
|---|---|---|---|---|
| Agent（`agent:<编号>`） | 直接调（隐私数据看提供方自己的开关，见下） | 总开关开着：**直接执行**，记操作记录；总开关关着：弹窗问 | 每次弹窗问 | 每次弹窗问（不看总开关） |
| 联动规则（`rule:<规则 id>`，用户启用过的） | 直接调 | 直接执行（用户保存规则 = 同意它的动作；总开关只管 Agent） | 直接执行（规则动作只能是声明了 `rule_action` 的能力，§14） | high：403 `needs_confirm` |
| 包 / 插件调**别人的**（`pack:` / `plugin:`，含页面 `WB.call`、用户插件 `ctx.call`） | 直接调 | **403 `cross_write`**：改发事件（`ctx.emit` / `WB.emit`），交给联动规则或 Agent | 同左 | 同左 |
| 包 / 插件调**自己的** | 直接调 | 直接执行 | 直接执行 | high：403 `needs_confirm` |
| 用户本人（`user`：插件页「试一下」、首页插件卡片） | 直接调 | 直接执行 | 直接执行 | high：页面先确认（`confirmed=True`） |
| 内核（`core`） | 直接调 | 直接执行 | 直接执行 | high：403 |

**总开关**：系统设置「Agent 动手」卡片里的「让 Agent 直接动手（能撤销的）」（存在 `workbench.json` 的 `agent_direct`，默认开；`POST /api/agent-confirm/switch {on}`，登录 + `X-WB` + 同源）。关着时 Agent 的每次 write 都弹窗问；Agent 的直通写路由（`/api/agent/jot/create`、`/api/agent/jot/version`、`/api/agent/files/version`，不经能力注册表、没法弹窗）直接 403 `needs_confirm`，让它改用能力。

**不给 Agent 的 write**（登记了 `agent=False`，如 `notify.push`、`agent.handoff`，只给联动规则当动作）：Agent 按名字调直接 403 `forbidden`，**不进确认队列**（问了用户允许也执行不了）。

**永远每次问**（决定）：对外发送、删除、恢复备份、花钱。第一方登记写 `ask="send" / "delete" / "restore" / "spend"`，用户插件 manifest 的 `provides[]` 也可写同样字段；只允许用于 `write`，其他值或用于 `read` 会使插件校验失败。`risk="high"` 也一样每次问。带 `ask` 的能力不能进入自动联动规则：规则目录不显示，保存 / 启用会拒绝，运行时还会二次拦截。现有第一方能力里没有这几类（发邮件不登记成能力，见下；备份没有恢复和删除能力）。

**按这一次的参数决定要不要问（2026-12-03，第一方 `ask_if=`）**：同一个能力有时能撤销、有时撤销不了时（如 `mail.trash`：IMAP 邮箱是移到服务器垃圾箱，能撤销；cloud-mail 没有垃圾箱，只能永久删除），登记 `r.capability(..., mode="write", undo=fn, ask_if=lambda args: "delete" if 撤销不了 else None)`：内核在参数校验之后、Agent 发起且还没确认时调它，返回 `send / delete / restore / spend` 之一 = 这一次按 `ask=` 处理（每次问，不看总开关），返回 None = 照常（有撤销钩子 + 总开关开着就直接做）；`ask_if` 出错按「要问」处理。handler 里 `ctx.confirmed` 为真表示这次是用户在弹窗里允许过的，撤销不了的分支最好再查一次（第二道保险）；成功后 `ctx.journal(..., reason="…撤销不了")` 让记录标「不能撤销」。工具清单这类能力 `needs_confirm: false`、`maybe_confirm: true`，`GET /api/capabilities` 多 `ask_if: true`。只给第一方包，用户插件 manifest 没有对应字段。参考 `packs/mail/pack.py` 的 `trash_ask` / `cap_trash` / `undo_trash`，测试 `tests/test_mail_trash.py`。

**嵌套能力调用**：`ctx.call(...)` 仍以实际提供方作为调用方，以维持插件间 write 的 `403 cross_write` 边界；内核另行保留最初的 `origin_caller`。若最初由 Agent 发起（包括经用户插件 RPC / 子进程），嵌套 write 按该 Agent 的确认策略处理并归到该 Agent 的操作记录；由用户发起的插件页调用则保持原来的用户行为。不能通过 read 能力或 `ctx.call` 绕过 Agent 确认。

**弹窗（待确认队列，`wbcore/agent_confirm.py`）**：
1. Agent 调到要问的能力：内核建一条待确认（`data/plugin_confirms.json`，沿用旧确认卡片的文件，一条记录一份状态），返回 202 `{pending, confirm_id, expires_in, why}`，并广播数据域 `agent_confirm`（§20）。同一个 Agent 最多 5 条 pending；相同能力 + 规范化参数会复用 pending 的 id；满额返回 429 `too_many_pending`。总文件最多保留 200 条，裁剪仅清已处理记录，不删除 pending / running。损坏 JSON 会先备份成 `.bad-*` 再继续。
2. 每个开着的工作台页面（`static/agent-confirm.js`，所有页面都加载）收到广播后取 `GET /api/agent-confirm`（登录 + `X-WB`），弹 3D 窗：「<Agent> 想要 <分组 · 一句说明>」、为什么要问、参数、倒计时，按钮 [拒绝] [允许这一次]；× / Esc 是「稍后」，右下角留「N 条等你确认」。手机 ≤600px 是底部抽屉。
3. 会话里同时发一张卡片（后备，`ref` = 同一条记录），点卡片和点弹窗走同一个 `decide()`：同一条只有第一个处理的算数，其余 409（`/api/chat/card` 也回 409，含已超时的）；处理完广播，其他页面的弹窗关掉，卡片标「已拒绝 / 已执行 / 已超时（视为拒绝）」。
4. **允许这一次**（`POST /api/agent-confirm/decide {id, op: "approve"}`，登录 + `X-WB` + 同源）才真正执行：`capabilities.call(..., confirmed=True)`，启停、参数再查一遍。超过能力 timeout 时先回 `running_late`，明确提醒 Agent 不要重试、先查结果；handler 仍在后台执行，晚到成功后状态为 `done_late`、记录操作并再次通知 Agent，失败则为 `failed`。结果以用户消息发回会话（Agent 被叫醒），`GET /api/agent/plugins/confirm?id=<id>` 可查状态 / 结果 / `msg`（含 `pending` / `running` / `running_late` / `done_late` / `done` / `failed` / `denied` / `expired`）。
5. 服务重启后若仍有 `running` / `running_late`，会改为 `failed`、标注执行结果未知并通知 Agent；不能把未确认结果当成功。**10 分钟**（`agent_confirm.TTL`）没人处理的 pending 视为拒绝：后台线程到点处理（读队列时也顺手查），告诉 Agent、卡片标「已超时」。

**各提供方自己的口径保留，作为第二道保险**：每天 30 条（待办、随手记、草稿）、只能改自己建的草稿 / 待办、草稿只能引用交给 Agent 的快传文件、隐私数据的读开关。提供方不用再查任何授权。

**隐私数据的 read 能力（2026-12-01，邮箱起）**：内核对 read 能力不设授权（Agent、包、插件都能直接调）。数据是隐私的（邮件、私信这类），由**提供方在 handler 里自己核对**：`ctx.agent` 非空（Agent 调）或 `ctx.caller` 以 `plugin:` 开头（用户插件调）时，查本包自己的用户开关（放在本包页面的「设置」里，默认关），没开就 `raise PermissionError("人话：去哪里打开，或用「交给 Agent」把这一条交给它")`（= 403 forbidden）；用户「交给 Agent」交过的对象记下会话（`r.handoff` 钩子的 `after`），这个 Agent（单聊是它自己、群里它是成员）读那一条放行；第一方包、`core`、`user` 不拦。允许的读取自己记一份审计（时间、调用方、能力、对象 id，**不记内容**）。`data.<name>` 只给计数、状态这类不含内容的摘要。参考 `packs/mail/pack.py` 的 `_gate`。

**对外发送类：先草稿、后用户确认（2026-12-02，邮箱回信起；决定「Agent 只能写草稿，用户确认后才发出」）**：发邮件这类「发出去就收不回」的动作**不登记成能力**（连 `risk="high"` 的确认卡片也不用——那张卡片在聊天里，用户看不到完整收件人和正文）。做法：
1. 登记一个 **write** 能力只「建 / 改草稿」，并给它撤销钩子：`r.capability("mail.draft_save", fn, mode="write", undo=undo_fn)`。能撤销，所以 Agent 直接调（总开关关着时弹窗问）；别的包 / 插件调 403 `cross_write`；每次调用（含被拒的）内核记 `data/plugin_calls.log`。草稿里引用了别的隐私数据（回复某封邮件）就再过一遍本包的读权限闸门（`_gate`）。Agent 只能改自己建的、还没发的草稿（403 / 409）；schema 里没有状态字段，碰不到「已发送」。
2. 草稿写进本包自己的数据（邮箱：`data/mail/drafts.json`，有条数、字数、每天新建数上限），写完给用户发一条工作台消息（`notify_post`，会推手机）说「起草了一封、去哪确认」；首页卡片提示待确认数量。
3. **发送只有浏览器一条路**：页面上点「发送」→ `POST …/prepare` 回要确认的信息（发件账号、收件人、主题、正文开头）+ 一次性确认码（绑定发起的会话、这条草稿、当时的版本号，10 分钟，用一次就作废；草稿在确认后又被改过就作废）→ 3D 确认弹窗 → 用户点「确认发送」→ `POST …/send {id, confirm}`。两个接口都要登录会话、`X-WB`、同源、请求体 ≤64KB；Agent 令牌访问是 401，`/api/agent/` 下没有对应路由，能力表里没有任何 send。
4. **草稿要带文件（附件）时（2026-12-02，邮箱附件起）**：能力参数里**只收对象 id，不收任何本地路径**（schema 里不放路径类参数；内核对不认识的参数一律 400），而且每个 id 都要过「调用方能不能看这个对象」：邮箱的原信附件（`orig_atts`）要过读邮件的闸门 `_gate`；快传文件（`files`）只认用户「交给」过这个 Agent 的（`packs/files/core.granted_convs` 里有它的单聊或它所在的群），插件一律 403——不然 Agent 能借「附件」把用户没给它看过的文件发出去。文件在草稿里存一份复制（或只存来源、发送时现取，取不到就整封不发并给人话，不能悄悄少一个附件）；加 / 去附件要让草稿版本号 +1，确认码随之作废；确认弹窗要列出附件名和合计大小。大文件上传走 `r.stream_post`（读请求体之前就查完大小、数量、状态，不过就回错并 `handler.close_connection = True`），文件名用 `wbcore/util.clean_filename` 净化且只当显示名，磁盘上只用随机 id。参考 `packs/mail/attach.py`，测试 `tests/test_mail_attach.py`。
参考实现 `packs/mail/draftweb.py`、`packs/mail/drafts.py`，测试 `tests/test_mail_send.py`、`tests/test_mail_attach.py`。**真实边界**：页面插件是同源 iframe（§0.2），技术上能带着用户的会话调浏览器接口，所以「只有用户能发」对页面插件不是硬隔离——和别的浏览器接口一样，靠「启用页面插件 = 信任它」。

能力列表接口：`GET /api/capabilities`（登录 + `X-WB: 1`）→ `{capabilities: [{name, provider, provider_name, mode, risk, desc, schema, label, agent, timeout, rule_action, undoable, ask, self_caller, enabled}]}`，不含 handler。2026-12-02 起不再返回 `grants` / `callers`；`POST /api/capabilities/grants` 停用（同源校验照旧，之后一律 410 `gone` + 说明），`data/cap_grants.json` 留底不再读。

### 11.6 错误码

| 状态码 | `error` | 什么时候 |
|---|---|---|
| 400 | `bad_args` / `bad_caller` | 参数不过 schema、handler 抛 ValueError；调用方格式不对 |
| 403 | `cross_write` / `needs_confirm` / `forbidden` | 包 / 插件调别人的 write；high 能力不是 Agent 或用户发起的（或 Agent 直通写路由在总开关关着时）；handler 抛 PermissionError |
| 404 | `no_provider` | 没有插件提供这个能力（没装、被删、名字写错） |
| 409 | `provider_disabled` | 提供方插件停用了 |
| 500 | `provider_error` | handler 出错（详情只在服务器日志） |
| 504 | `timeout_pending` | 调用方等待超时；操作可能仍在后台执行。来自待确认的写操作须先查确认 id，不能直接重试 |
| 429 | `too_many_pending` | 同一个 Agent 已有 5 条待确认操作 |
| 508 | `too_deep` | 能力之间嵌套调用超过 3 层 |
| 202 | — | Agent 调的这一步要用户确认，已进待确认队列（工作台弹窗 + 会话卡片），`confirm_id` 查结果 |

handler 自己返回的状态码（如 429 今天建满了）原样给调用方。

### 11.7 审计

每次调用（包括被拒的）记一行 `data/plugin_calls.log`（超过 512KB 轮转 `.1`）：`时间 调用方 cap 能力名 -> 状态码 耗时ms [错误码]`；待确认记 `confirm-ask 能力 id 原因` / `user confirm-approve|confirm-deny id` / `core confirm-expire id`，总开关记 `user agent-direct on|off`。不记参数内容。

### 11.8 最小示例：一个 read 能力 + 一个 write 能力

```python
# packs/visits/pack.py —— 客户拜访（示例）
from wbcore import capabilities

def visits_list(args, ctx):
    rows = load()                                      # 你自己的数据
    q = args.get("q") or ""
    return {"ok": True, "visits": [r for r in rows if q in r["customer"]][: args.get("limit") or 50]}

def visits_add(args, ctx):
    if ctx.agent and not agent_may_write(ctx.agent):   # 提供方自己的口径（比如每天限额），第二道保险
        raise PermissionError("今天加得太多了")
    row = save({"customer": args["customer"], "day": args["day"], "by": ctx.who})
    return {"ok": True, "visit": row}

def register(r):
    r.capability("visits.list", visits_list, desc="列出客户拜访记录",
                 schema={"q": {"type": "string", "max": 100, "desc": "客户名关键词，可省"},
                         "limit": {"type": "integer", "min": 1, "max": 200}})
    r.capability("visits.add", visits_add, mode="write", desc="记一次客户拜访（用户让你记时才用）",
                 schema={"customer": {"type": "string", "required": True, "max": 100},
                         "day": {"type": "string", "required": True, "max": 10, "desc": "YYYY-MM-DD"}})
```

登记完：Agent 在 `GET /api/agent/plugins/tools` 里就能看到 `visits.list`、`visits.add`；别的包 `capabilities.call("pack:ledger", "visits.list", {"q": "华东"})` 直接用，调 `visits.add`（write）403 `cross_write`。`visits.add` 没有撤销钩子，Agent 每次调都会弹窗问用户；想让 Agent 直接做，给它登记 `undo=`（§19）。测试照 `tests/test_capabilities.py`。

### 11.9 已删除的旧接口（未开源前一次清掉，不保留兼容）

| 删掉的 | 现在的写法 |
|---|---|
| `r.tool(action, fn(aid, params, conv), desc, params, write, risk)` | `r.capability("<领域>.<action>", fn(args, ctx), mode=…, risk=…, schema=…, desc=…)` |
| `r.data(name, fn)` | `r.capability("data.<name>", lambda a, c: {"ok": True, "data": fn()})` |
| `r.provide(name, fn)` + `ext.call(pack, name, …, default=)` | `r.capability("<领域>.<name>", …, agent=False)` + `capabilities.call("pack:<我>", "<领域>.<name>", {...})` |
| `ext.call_tool(caller, pid, action, params)`（只读互调） | `capabilities.call("pack:<caller>", "<能力名>", params)`（只能调 read；别人的 write 403） |
| `r.calendar(fn(start, end), name, color)` | `r.capability("calendar.source.<id>", fn(args, ctx), label=name, meta={"color": color}, agent=False)` |
| 内核手写的 `calhub.KERNEL_TOOLS`、`todo_agent.TOOLS`、`plugintools.call_readonly` | 内核模块导入时 `capabilities.register(...)`；Agent 工具清单从注册表生成 |

## 12. 日程（能力 calendar.source.*，2026-11-28）

首页日历是平台级的「日程汇总」：能力注册表里所有名为 `calendar.source.<id>` 的能力就是日程来源——内核内置的（`calendar.source.work_records` 工作记录的提醒日期、`calendar.source.todos` 日历待办、`calendar.source.countdown` 自定义倒数日）加上各包登记的，统一显示在首页月历上、经 `GET /api/calendar/events` 给页面、经能力 `calendar.list` 给 Agent 和别的插件、带 `notify` 的当天 9 点推到手机。实现在 `wbcore/calhub.py`（calhub 直接从注册表收集来源，不经 `capabilities.call`，免得每 30 秒的通知检查刷审计日志）。

**登记（第一方包 `packs/<id>/pack.py`）**：

```python
def my_events(args, ctx):          # args = {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}，含两端
    start, end = args["from"], args["to"]
    rows = core.load_overhauls()    # 你自己的数据
    out = []
    for r in rows:
        if start <= r["day"] <= end:
            out.append({"id": "oh-" + r["id"], "date": r["day"], "time": r.get("hhmm", ""),
                        "title": r["plant"] + " 检修", "kind": "overhaul",
                        "url": "/?mode=mypack&id=" + r["id"], "notify": True,
                        "desc": r.get("note", "")})
    return out

def register(r):
    r.capability("calendar.source.overhaul", my_events, label="装置检修", meta={"color": "#2563eb"}, agent=False,
                 desc="日程来源：装置检修")
```

**契约**：handler 返回列表（或 `{"events": [...]}`），每项：

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | `[A-Za-z0-9_.:-]{1,128}`，同一来源里唯一；通知去重按「来源 + id」，所以同一件事的 id 要稳定 |
| `date` | 是 | `YYYY-MM-DD`，必须落在 `from`–`to` 内（范围外的丢掉） |
| `time` | 否 | `HH:MM`（用户设备时区，见 §22；没上报时 = 北京时间）；不合格当成全天 |
| `title` | 是 | ≤200 字，控制字符去掉；空的丢掉 |
| `kind` | 否 | 小写字母开头 ≤20 位（`work`、`todo`、`overhaul`…），不合格当 `event` |
| `url` | 否 | **只认同源相对地址**（`/` 开头、不是 `//`、没有反斜杠和空白）；`https://…`、`javascript:` 等一律丢掉，页面上就不能点。前端打开前再查一次同源 |
| `color` | 否 | `#rgb` / `#rrggbb`；不给用登记时的 `meta.color` |
| `notify` | 否 | `true` 才推：当天 09:00（用户设备时区，系统设置里可改）起推一次 |
| `desc` | 否 | ≤300 字一句说明（Agent 和当天弹窗里显示） |
| `done` | 否 | 布尔，完成状态（待办在用） |

每个来源最多取 500 项；同一来源里 `id+date` 重复的只留一条。来源 id = 能力名去掉 `calendar.source.`（一个包登记几个来源就起几个名字）；来源名 = `label`，不写用包名。

**失败降级**：所有来源并行跑，每个限 2 秒（`calhub.SOURCE_TIMEOUT`）。抛异常或超时只跳过这一个来源、打一行日志（`[calendar] 来源 x 出错/超过 2 秒`），其他来源照常；接口的 `sources` 里这个来源 `ok:false`。超时的线程不会被杀，所以 handler 里别做无限等待，联网要设超时，最好只读本地缓存。包停用后它的来源立刻不再出现。

**接口**：`GET /api/calendar/events?from=YYYY-MM-DD&to=YYYY-MM-DD`（要登录；日期非法、from 晚于 to、超过 400 天、超出 1901–2099 都是 400）→ `{ok, from, to, events:[{id, source, date, time, title, kind, url, color, notify, desc?, done?}], sources:[{id, name, color, ok, count, error?}]}`，按日期、时间排好。

**通知**：内核每 30 秒检查一次：开关开着、已过当天提醒时间，就把今天带 `notify` 且今天还没推过的项合成一条 webpush（1 项时标题是「今日日程：<标题>」、点开去它的 `url`；多项是「今日日程 N 项」）。去重记录 `data/calendar_notified.json`（只留当天，原子写 + 文件锁），所以每项每天只推一次；服务器重启或停机错过了，当天恢复后补推一次，过了当天不补。开关和时间在系统设置「手机通知」卡片（`data/calendar_notify.json`，`GET/POST /api/calendar/notify {on, time}`），默认开、09:00；「工作台提醒」总开关关了也不推。

**Agent 和别的插件**：能力 `calendar.list {from?, to?}`（read，from 省略=今天、to 省略=7 天）；Agent 在 `GET /api/agent/plugins/tools` 里看到它，包用 `capabilities.call("pack:<我>", "calendar.list", {"from": "2026-12-01"})`。各来源本身 `agent=False`，不单独作为 Agent 工具。

**黄历（2026-12-04）**：能力 `calendar.almanac {date?, to?}`（read，内核登记在 `wbcore/calhub.py`；date 省略=今天（用户设备时区，§22；返回多 `timezone`），to 省略=只查 date 那天，含首尾最多 31 天）→ `{ok, today, days: [{date, lunar, yi: [...], ji: [...]}]}`，和首页日历弹窗的宜 / 忌同一份（取法统一在 `wbcore/cncal.lunar_almanac`）。参数不对 400，黄历库算不出 500。`todos.create`（有 `due_date`）/ `todos.update`（改了 `due_date`）成功返回多一个 `almanac {date, yi, ji}`，算不出就不带、不影响待办本身；撞不撞「忌」由 Agent 自己判断并提醒用户，不拦截（值班手册「待办」节第 6 条）。包要挑日子也可以 `capabilities.call("pack:<我>", "calendar.almanac", {"date": "2026-12-08"})`。

**用户插件（`plugins/<id>/`）**：暂时没有 manifest 写法（每次查日历都起子进程太重），需要的话先做成第一方包或提需求。

## 13. 交给 Agent（平台通用能力，2026-11-27）

方向：大部分插件都要让 Agent 介入。任何插件都可以把「一句指令 + 若干对象」交给用户选的 Agent（或群），消息以用户身份进会话，Agent 照常被派单。

**页面插件**（`page/index.html`，引了 `/plugin-sdk.js`）：

```html
<button id="ask">交给 Agent</button>
<script src="/plugin-sdk.js"></script>
<script>
document.getElementById("ask").onclick = function () {
  WB.askAgent({
    objects: [{type: "quote", id: "sample-a", name: "样品 A 报价", summary: "7820 元 · 11-27"}],
    templates: [["分析走势", "请分析这个品种最近的价格走势并给出采购建议。"]],   // 可省；通用模板会排在后面
    text: ""                                                                      // 可预填
  }).then(function (r) { if (r) { /* r = {ok, conv, msg_id, objects, agent_name}；取消时 r 为 null */ } })
    .catch(function (e) { alert(e.message); });                                   // 草稿预览里会拒绝
};
</script>
```

- 弹窗开在工作台页面上（3D 弹出，手机是底部弹层）：选 Agent 或群（记住上次选的）、点常用指令模板、写指令，点「发送」。插件 id 由 SDK 自动带上，不能冒用别的插件。
- 草稿预览（沙箱 iframe、没有登录态）里 `WB.askAgent` 直接 reject，启用后才能用。
- 页面没有 SDK 时也可以直接用 `WBHandoff.open({plugin: "<id>", objects, text, templates, title, from: 被点的元素, onDone})`（工作台外壳页已加载 `/static/wb-handoff.js`）。

**接口**：`POST /api/handoff {plugin, agent, text, objects}`（浏览器：登录 cookie + `X-WB: 1`）。`agent` 是 Agent 编号或群号（`g-…`，群里按用户发言规则：@ 谁给谁，没 @ 给管家/全部）。校验：插件须已启用；指令 1–2000 字；`objects` 最多 20 个，每个 `{type: 小写字母开头 1–20 位, id: [A-Za-z0-9_.:-]{1,64}, name ≤120 字, summary ≤500 字}`（控制字符会去掉，同一 type+id 只算一次）；整条消息 ≤16000 字。不合格 400 + 人话。返回 `{ok, conv, msg_id, objects}`。

**后端（第一方包）**：`from wbcore.handoff import handoff` → `handoff(plugin_id, conv, text, objects, extra="")`，参数不对抛 `ValueError`。包可 `r.handoff(fn)` 登记钩子：`fn(conv, objects) -> {"objects": 校验/补全后的对象, "extra": "附加说明（比如怎么取对象）", "after": fn(msg_id) 或 None}`，对象不合格时 `raise ValueError("人话")`。文件快传用它校验文件 id、以服务端为准补上名称/大小/类型、附上 24 小时签名下载链接和写回办法，发出后记下「交给过谁」用于写回授权。

**Agent 收到的消息**：

```
【交给 Agent · 插件名】
指令
（空行）
附带 N 项：
1. [type] 名称（id: …） — 摘要
（空行）
插件附加说明
```

**审计**：每次交出记一行 `data/handoff.log`（JSON 行，权限 600，超过 512KB 轮转 `.1`）：时间、插件、会话、对象 type/id、消息号、指令前 200 字；不记附加说明（里面可能有签名链接）。

## 14. 事件与联动（插件互通第二期，2026-11-28）

能力（§11）是「做什么」，事件是「发生了什么」。插件和内核声明并发出事件，用户在插件页「联动」（`/?mode=plugins&view=_rules`）配规则：**当[事件]且[条件] → 做[动作]**。实现：`wbcore/plugins/events.py`（声明、emit、投递）、`wbcore/plugins/rules.py`（规则存储、校验、条件、模板、接口、Agent 提议），页面 `static/rules.js|css`。

### 14.1 命名与声明

- 事件名 `<领域>.<事件>`：小写，点分 2–3 段，每段 `[a-z][a-z0-9_]*`，≤64 字符，全局唯一（重名报错并记日志，不覆盖；在包的 `register(r)` 里报错 = 整个包出错，它声明的事件全部撤掉）。动作用过去式/状态：`saved`、`due`、`completed`、`price_move`。
- **先声明才能发**。包在 `register(r)` 里：

```python
r.event("visits.added", desc="记了一次客户拜访", label="客户拜访",
        schema={"id": {"type": "string", "max": 32}, "customer": {"type": "string", "max": 100, "desc": "客户"},
                "day": {"type": "string", "max": 10, "desc": "YYYY-MM-DD"}, "amount": {"type": "number"}},
        sample={"id": "v1", "customer": "华东某客户", "day": "2026-12-01", "amount": 12000})
```

  内核模块用 `events.declare(name, schema, desc, provider="core", label, sample)`。
- **schema**：写法同能力（§11.3），但字段类型只认 `string / integer / number / boolean / array`（array 的 `items` 只能是 `string`），最多 30 个字段，平铺（不能嵌对象）——条件和模板都按字段名取值。`desc` 会显示在联动页的字段下拉框里，写清楚。`sample` 是一条示例 payload（也要过 schema），联动页「试运行」默认用它。

### 14.2 emit

```python
from wbcore import events
events.emit("pack:visits", "visits.added", {"id": v["id"], "customer": v["customer"], "day": v["day"]},
            dedupe_key=v["id"])        # 可省；event_id= 也可省（自动 ev-<16 位十六进制>）
```

- `source` 必须是声明它的那一方（`pack:<包 id>` 或 `core`），否则拒绝。payload 不认识的字段、缺必填、类型不对、序列化后超过 8KB（`events.PAYLOAD_MAX`）都拒绝。被拒、重复、被丢都返回 `None` 并记 `data/events.log`，**从不抛异常、不阻塞**（只校验后放进内存队列），所以在保存数据之后直接调就行，不用 try。
- 在锁外 emit（先写盘、放锁，再发事件）。
- `dedupe_key`：「同一个对象」的键（同一条记录 id、同一对象 + 方向 + 日期…），规则的冷却按它算。不给 = 事件 id（每次都不同，冷却不起作用）。
- `event_id`：同一件事可能被发两次时（定时检查、重启后再查）给一个确定的 id（`events.event_digest(...)`），总线按 id 去重。

### 14.3 投递语义

| 项 | 规则 |
|---|---|
| 至多一次 | 一个后台工作线程 + 有界队列（1000，满了丢最旧的并记日志）。**服务重启不补发**：队列里没处理的、等待重试的、冷却和每小时计数都在内存里，重启就没了；规则、执行记录、死信、统计在磁盘上 |
| 去重 | 按事件 id（最近 5000 个），同一个 id 再 emit 直接丢 |
| 冷却 | 同一条规则对同一个 `dedupe_key`，`cooldown` 秒内只触发一次（规则里配，0–86400，默认 600） |
| 执行 | 规则的每个动作依次通过 `capabilities.call("rule:<规则 id>", 能力名, 渲染后的参数, timeout=30)` 执行，**互不影响**（前一个失败后一个照跑），一条规则出错不影响别的规则 |
| 重试 | 5xx / 超时（504）按退避 2、10、30 秒重试，最多 3 次，仍失败进死信；4xx（参数不对、没权限、提供方停用…）不重试直接进死信。重试时规则已删 / 停用 / 改过就取消 |
| 防环 | 动作执行时链路上下文跟进 handler 线程（`capabilities.chain_scope`），动作里再 emit 的事件深度 +1，**超过 3 层丢弃**并记日志（A 触发 B 再触发 A 最多绕 3 圈）。另外联动规则建的待办到期不再发 `calendar.due` |
| 上限 | 一条规则 1 小时内触发超过 `hourly_limit` 次（1–1000，默认 30）：这条规则自动暂停（`enabled=false`、`paused="hourly_limit"`），推一条手机通知；用户在页面上重新启用后计数从零开始 |
| 审计 | `data/events.log`（`util.append_log`，512KB 轮转）：emit / 拒绝 / 丢弃 / 冷却 / 触发 / 成功 / 重试 / 死信 / 暂停 / 规则增删改。最近 200 条执行记录、100 条死信、每条规则的统计（触发次数、错误数、上次触发）原子写到 `data/rules_runs.json` |

### 14.4 规则

存 `data/rules.json`（进程锁 + 文件锁 + 原子写，0600；文件坏了或有坏规则：先备份成 `rules.json.bad-<时间>-<随机>` 再当空的 / 只留好的）。最多 200 条。

| 字段 | 说明 |
|---|---|
| `id` | `r-<8 位十六进制>`，服务端生成 |
| `name` | 1–40 字 |
| `enabled` | 启用；Agent 提议的一律 `false` |
| `event` | 触发事件名 |
| `conditions` | ≤10 条，**AND**：`{field, op, value}`。`field` = 事件 schema 里的字段名（可写 `payload.字段`）；`op`：`== != > >= < <=`（比较数字只对 integer/number 字段）、`contains`（文字包含，不分大小写；列表字段是「含这一项」）、`in`（属于列表，页面上用逗号分隔）。`value` 保存时按字段类型转换。**只做比较，不 eval、不执行任何表达式**；字段缺失时这条条件不成立（`!=` 也不成立） |
| `actions` | 1–5 个：`{capability, args, mode}`。只能是提供方声明了 `meta={"rule_action": True}` 的 write、非 high 风险能力（不是 `rules.*` / `data.*` / `calendar.source.*`）；`mode` 是保存时能力的 mode，执行时 mode/risk 变了就拒绝（授权快照）。`args` 的值是文字 / 数字 / 布尔；文字里只能用 `{{payload.字段}}` 占位（别的 `{{…}}`、落单的 `{{` `}}`、不存在的字段都 400），单个模板 ≤1000 字、全部参数 ≤4000 字。渲染是一次性替换（payload 里的 `{{…}}` 不会再被展开），整个值就是一个占位且参数是数字/布尔时按原类型替换，文字超过参数上限截断，渲染后照常按能力 schema 校验 |
| `cooldown` / `hourly_limit` | 见上 |
| `created_by` | `user` / `agent:<id>` |
| `created_at` / `updated_at` | 秒 |
| `paused` | `""` / `"hourly_limit"` |

**同意**：用户在页面上保存（或启用）规则 = 同意这条规则的动作，所以 `rule:<id>` 调 write 能力直接执行（总开关「让 Agent 直接动手」只管 Agent，不管规则）；被规则调用的提供方看到的是 `ctx.caller == "rule:<id>"`、`ctx.agent == ""`。内核动作：`todos.create` / `todos.update`（待办 `created_by="rule:<id>"`，首页标「联动建」，不另推通知）、`notify.push`（Web Push）、`agent.handoff`（把提示和触发事件的内容一起交给选定的 Agent / 群，消息头「【交给 Agent · 联动规则】」）。「上日历」= 建一条带日期的待办。`notify.push`、`agent.handoff` 不给 Agent 直接调（403）。第一方包的动作：`clip.push`（发到剪贴板）、`mindmap.create`（新建一张思维导图，2026-11-30）。

**接口**（登录 + `X-WB: 1`，POST 再查同源）：

| 接口 | 说明 |
|---|---|
| `GET /api/rules` | `{rules: [规则 + stats{fires, errors, last_fired, last_error_at, last_error} + proposed + agent_name + problems], events, actions（可用动作，含 schema 和 choices）, agents, templates, limits}` |
| `POST /api/rules` | `{op: "create", rule}`、`{op: "update", id, rule}`、`{op: "delete" \| "enable" \| "disable", id}` → 同 GET 再多 `rule`；不合格 400 + 人话，没有 404 |
| `POST /api/rules/test` | `{rule, payload?}` 干跑：`{matched, conditions: [{field, op, value, actual, ok, why}], actions: [{capability, args, ok, msg}], payload}`；**不执行、不计冷却和次数**；不给 payload 用事件的 `sample` |
| `GET /api/rules/runs` | `{runs: [{at, rule, rule_name, event, event_id, capability, attempt, code, status: ok\|retry\|dead\|paused\|cancelled, msg}], dead: [...], counters, queue, retrying, running}`（新的在前） |
| `GET /api/events` | `{events: [{name, provider, provider_name, desc, label, schema, sample, enabled}]}` |

**Agent**：`rules.catalog`（read：事件、动作、运算符、现有规则）、`rules.propose`（write：参数同规则，可选 `replace` = 替换自己提议、还没启用的那条）。提议的规则一律不启用；Agent 不能启用规则，不能改用户建的或已启用的（403）；每个 Agent 最多 20 条待启用的提议。

### 14.5 现有事件

| 事件 | 来源 | 什么时候 | payload |
|---|---|---|---|
| `work_record.saved` | 内核（旧工作记录页、随手记的工作记录分类） | 新建或保存一条工作记录 | `id, created, work_date, customer, category, content(≤500), result(≤300), next_step(≤500), reminder_date, has_reminder, url` |
| `calendar.due` | 内核（日程 9 点检查） | 每天日程提醒时间（默认 09:00）起：今天到期的发一次（`days_before=0`），明天到期的提前发一次（`days_before=1`）；每项每天一次（`data/calendar_emitted.json`），和推送开关无关；只在有启用的规则用它时才发 | `id, source, source_name, date, time, title, desc, url, kind, days_before, notify, done` |
| `todos.completed` | 内核 | 日历待办从未完成变成完成（页面勾选、Agent `todos.update`） | `id, title, due_date, priority, created_by` |
| `clip.added` | 文件快传包（剪贴板分段） | 剪贴板新来一条（任何设备、Agent、联动、插件发的） | `id, kind(text/image), text(≤500，图片为空), device, created` |
| `mail.received` | 邮箱包 | 某个账号同步到新邮件（每个账号首次回填 / UIDVALIDITY 变了之后的回填不发；每轮每账号最多 20 个，新的在前） | `id, account, account_name, account_address, from_addr, from_name, subject, snippet(≤200), has_att, date(用户设备时区 YYYY-MM-DD HH:MM，§22), url` |

### 14.6 最小示例

```python
# packs/visits/pack.py
from wbcore import events

def visits_add(args, ctx):
    v = save({"customer": args["customer"], "day": args["day"], "by": ctx.who})
    events.emit("pack:visits", "visits.added", {"id": v["id"], "customer": v["customer"], "day": v["day"]},
                dedupe_key=v["id"])                        # 写盘之后、锁外；不用 try
    return {"ok": True, "visit": v}

def visits_flag(args, ctx):                                # 给联动规则用的动作
    mark(args["id"], args.get("note") or "", by=ctx.caller)   # caller 可能是 rule:<id>
    return {"ok": True}

def register(r):
    r.event("visits.added", desc="记了一次客户拜访", label="客户拜访",
            schema={"id": {"type": "string", "max": 32}, "customer": {"type": "string", "max": 100, "desc": "客户"},
                    "day": {"type": "string", "max": 10, "desc": "YYYY-MM-DD"}},
            sample={"id": "v1", "customer": "华东某客户", "day": "2026-12-01"})
    r.capability("visits.add", visits_add, mode="write", desc="记一次客户拜访",
                 schema={"customer": {"type": "string", "required": True, "max": 100},
                         "day": {"type": "string", "required": True, "max": 10}})
    r.capability("visits.flag", visits_flag, mode="write", meta={"rule_action": True}, desc="给拜访记录打标记",
                 schema={"id": {"type": "string", "required": True, "max": 32}, "note": {"type": "string", "max": 200}})
```

用户就能在「联动」里配：当「客户拜访」且 `customer contains 华东` → `todos.create {title: "回访 {{payload.customer}}", due_date: "{{payload.day}}"}` + `notify.push {title: "新拜访：{{payload.customer}}"}`。测试照 `tests/test_events_rules.py`（`events.process_now()` 在当前线程同步处理；`events.start()` / `events.drain()` / `events.stop()` 用真线程，测试结束要 `stop()`）。

**用户插件（`plugins/<id>/`）**（第三期，2026-11-29）：manifest `emits` 声明事件（名字以「`<插件 id>.`」开头），插件里 `ctx.emit(name, payload, dedupe_key=…)`、页面里 `WB.emit(…)` 发；`provides` 里标 `rule_action: true` 的 write 能力可以当规则动作。插件停用 / 删除 / 升级后不再提供时，引用它的规则标「失效」并暂停（`paused: "invalid"`、`invalid_reason`），重新启用不自动恢复。示例见 §2 / §8（visit_log）。

## 15. 音乐源（播放器的可插拔音源，2026-11-29）

播放器不认识任何具体的音乐服务，只和「音乐源」（`wbcore/music/`）打交道。新增一种音乐服务 = 写一个 provider 类，播放器、曲库、续播、设置页都不用改。

### 15.1 现有 provider

| type | 适用 | 认证 | 直连播放 | 备注 |
|---|---|---|---|---|
| `subsonic` | Navidrome / Airsonic(-Advanced) / Gonic / Ampache（Subsonic 模式） | token+salt，服务端报 41/30 自动降级 hex 明文 | 支持 | 只有 Navidrome 能按加入时间排序、有「最近播放」（原生 API `_sort=play_date`）；旧 `navidrome.json` 原地接管为 id `nd` 的源（歌曲 id 不加前缀，续播/随手记照用） |
| `jellyfin` | Jellyfin / Emby | API Key，或用户名密码换 token（401 自动重登一次） | 不支持（令牌只在服务端请求头） | 转码可选；Emby 无歌词；「最近播放」= 当前用户 `IsPlayed` 的歌按 `DatePlayed` 倒序 |
| `netease` | 网易云音乐（**非官方协议**，风险自负）。**默认「内置直连」**：工作台自己请求官方接口（`music.163.com` 的 weapi、`interface.music.163.com` 的 eapi），加密纯标准库自写，不用另外部署；可选「自建兼容服务」：对接 NeteaseCloudMusicApi 兼容服务（老做法） | App 扫码登录（二维码由服务端画成 PNG），cookie 只存服务端 `data/music/netease.json`（0600），不下发、不写日志 | 服务端 302 到 CDN（https） | 歌单 / 我喜欢 / 每日推荐 / 最近播放 / 搜索 / 歌词；播放地址约 20 分钟过期，播放时实时取，CDN 403 自动重取；无版权或 VIP 限制返回 unplayable，前端提示并跳下一首；服务器在海外时填 realIP（中国大陆 IP）。见 §15.4 |
| QQ 音乐 | 未做 | — | — | 没有稳定、可自建的兼容服务；接入点（`_types()` 注册表）已留好 |

### 15.2 写一个 provider

在 `wbcore/music/<type>.py` 继承 `MusicSource`（`wbcore/music/base.py`），再在 `wbcore/music/__init__.py` 的 `_types()` 和 `TYPE_LABEL` 登记：

```python
from wbcore.music.base import MusicSource, MusicError, Stream, track

class DemoSource(MusicSource):
    type = "demo"
    label = "Demo 音乐服务"
    FIELDS = (  # 设置弹窗字段；secret=True 的不回显、不进列表接口
        {"key": "url", "label": "服务地址", "kind": "url", "required": True},
        {"key": "token", "label": "API Key", "kind": "password", "secret": True, "required": True},
    )

    def caps(self):            # 能力集：前端按它显示/隐藏入口，必须和实现一致
        return {"playlists", "songs", "search", "cover"}

    def ping(self):            # 成功返回一句给用户看的话；失败抛 MusicError
        return "已连接"

    def playlists(self):       # -> [{id, name, songCount}]
        ...

    def playlist_tracks(self, pid):   # -> [track(...)]
        ...

    def songs(self, query, offset, sort):   # -> (tracks, has_more)，每页 100 首
        ...

    # 可选：特殊列表，声明了对应能力才实现（liked → liked()、daily → daily()、recent → recent()）
    def recent(self):          # -> [track(...)]，最近播放，新的在前，最多 base.RECENT_LIMIT（100）首
        ...

    def stream(self, tid):     # -> Stream(url, headers=服务端认证头, expires=过期时间戳, direct_url=可给浏览器的地址或 None)
        ...

    def cover(self, cid):      # -> Stream（图片）
        ...
```

规矩：

- **只用原始 id**：provider 只处理上游自己的编号（`[A-Za-z0-9_.:-]{1,200}`）。加「源 id:」前缀、按前缀找回源由 `wbcore.music` 负责（`prefix()` / `split()` / `tag_tracks()`），切源后队列不会串。
- **曲目统一形状**：用 `track(id, title, artist, album, cover, duration)` 生成，不合法的 id 自动丢弃。
- **出错一律抛 `MusicError(code, msg)`**：`msg` 是给用户看的中文，**不能带地址、账号、令牌、cookie**；不支持的方法抛 `NotSupported`（基类默认）。
- **凭据只在服务端**：令牌放 `Stream.headers`，不拼进给浏览器的 URL；`direct_url` 只在上游本身支持无头直连时给。
- **网络请求走 `wbcore/music/net.py`**：带 SSRF 防护（拒内网 / 回环 / 链路本地，跳转逐跳复核，CDN 走白名单），超时、大小上限都在里面；不要自己 `urllib.urlopen`。
- 只用标准库（Python 3.9），不引第三方加密库。需要私有加密的（如网易云 weapi / eapi），在 provider 旁边用纯 Python 自己实现（参考 `wbcore/music/neteasecrypto.py`：AES-128 ECB/CBC + PKCS7、无填充 RSA、MD5），并用公开标准向量做单测；借鉴开源实现时只学协议，在文件头注明参考了哪个项目和它的许可证，不要整段照抄。
- **官方接口域名写成代码常量**（如 `netease.HOSTS`），不放进用户可改的配置；`net.Policy(trusted=…)` 把它们当信任主机。上游返回的播放/封面地址仍按 CDN 白名单 + 公网 IP 校验。
- **特殊列表**（曲库下拉里的「我喜欢」「每日推荐」「最近播放」）登记在 `base.SPECIAL`：`(能力, 保留歌单 id, 显示名, 方法名)`。能力集里声明了哪个，曲库就显示哪个（`/api/player/playlists` 的 `special`，`kind` = 能力名），选中后 `/api/player/playlist?id=<源前缀>:_recent` 由 `music.special_tracks()` 调对应方法；没声明的保留 id 直接 404「不支持」，不会去调没实现的方法。加一种特殊列表 = 在 `SPECIAL` 加一行 + `CAPS` 加说明 + provider 实现方法，前端只需要（可选）给 `kind` 配个图标。
- 字段可选项：`show_if: {"另一个字段": "值"}`（那个下拉框选中该值才显示，隐藏的照常提交）；类方法 `normalize_values(vals)`（保存前补默认值，例：网易云没给接入方式时按有没有地址推断）、`validate(cfg)`（抛 `ValueError` 给用户看）。

### 15.3 接口与能力

- 播放器接口 `/api/player/*`（`playlists` / `playlist` / `songs` / `lyrics` / `cover` / `stream` / `playable` / `direct`）返回格式和改造前一致，按歌曲 id 前缀找源，没前缀的是旧 `nd` 源。`POST /api/player/source` 在曲库里切换当前源。
- 设置：`GET /api/settings/music`（源列表 + 各类型字段，不含密码 / API Key / cookie）；`POST /api/settings/music/<act>`，`act` = `save` / `delete` / `activate` / `test`；网易云另有 `qr` / `check` / `logout`（`qr` 只回 `{ok, ttl, img}`，img 是二维码 PNG 的 data URL，unikey 不进 JSON），头像经 `/api/settings/music/netease/avatar` 代理。全部要求登录 + `X-WB` + 同源。
- 曲库特殊列表：`GET /api/player/playlists` 的 `special` 是 `[{id, name, kind}]`，`kind` ∈ `liked` / `daily` / `recent`（按源能力集给，顺序固定）；歌曲用 `GET /api/player/playlist?id=<id>` 取，返回和普通歌单一样的 `{ok, tracks}`，所以播放、续播队列、跳过放不了的歌都和其他列表一致。
- 能力注册表（provider=core，只读）：`music.search`、`music.playlists`、`music.recent`（2026-11-30，当前源的最近播放，`{limit≤100}`，源不支持回 409）、`music.now_playing`（读续播状态）。暂不开放写能力。
- 运行态文件：`data/music/sources.json`（显示名、当前激活源、各源配置）、`data/music/netease.json`（按源 id：cookie、设备号 device、登录时记下的 uid/昵称/头像/VIP，0600），都不进 Git。

### 15.4 网易云：内置直连（2026-11-30）

**接入方式**（源配置 `mode`）：`builtin`（默认）/ `proxy`（自建 NeteaseCloudMusicApi 兼容服务）。升级前保存的网易云源没有 `mode`：填过地址的按 `proxy` 理解（行为不变），没填的按 `builtin`。`sources.json`、`netease.json` 都不用迁移；在设置里把接入方式改成「内置直连」即可切过去，**不用重新扫码**（两种模式的 cookie 串互通：兼容服务给的整串 Set-Cookie 也能解析出 `MUSIC_U` / `__csrf`）。老接口调用方只 POST `url` 不带 `mode` 时仍按 `proxy` 保存。

**代码**：`wbcore/music/neteasecrypto.py`（加密）、`wbcore/music/qrcode.py`（二维码 PNG，字节模式 / 纠错 M / 版本 1–10）、`wbcore/music/netease.py`（`build_request()` 构造请求，`_direct()` 发请求并映射错误）。

| 能力 | 加密 | 官方路径 | 参数 / 返回 |
|---|---|---|---|
| 二维码 key | weapi | `/api/login/qrcode/unikey` | `{type:3}` → `unikey`；二维码内容 `https://music.163.com/login?codekey=<unikey>` |
| 扫码状态 | weapi | `/api/login/qrcode/client/login` | `{key, type:3}` → 800 过期 / 801 等待 / 802 已扫 / 803 成功（登录 cookie 在 **Set-Cookie** 里，没有 `MUSIC_U` 当失败） |
| 账号 | weapi | `/api/w/nuser/account/get` | `account` + `profile`（昵称、头像、vipType） |
| 用户歌单 | weapi | `/api/user/playlist` | `{uid, limit:1000, offset:0, includeVideo:true}`；`specialType==5`（我喜欢的音乐）单列 |
| 歌单曲目 | eapi → weapi | `/api/v6/playlist/detail` → `/api/v3/song/detail` | `{id, n:0, s:8}` 只取 `trackIds`；再按 200 首一批取详情，最多 2000 首 |
| 我喜欢 | eapi | `/api/song/like/get` | `{uid}` → `ids` → 详情 |
| 每日推荐 | weapi | `/api/v3/discovery/recommend/songs` | `data.dailySongs` |
| 最近播放 | weapi | `/api/play-record/song/list` | `{limit:100}` → `data.list[].data`（歌曲，新的在前；`resourceType` 不是 `SONG` 的跳过、重复的去掉）。出错或格式不对时降级 weapi `/api/v1/play/record` `{uid, type:1}` → `weekData[].song`（最近一周听歌排行） |
| 搜索 | eapi | `/api/cloudsearch/pc` | `{s, type:1, limit:100, offset, total:true}`（weapi 的 cloudsearch 实测回 50000005，所以用 eapi） |
| 歌词 | eapi | `/api/song/lyric` | `{id, lv:-1, tv:-1, rv:-1, kv:-1, _nmclfl:1}` |
| 播放地址 | eapi | `/api/song/enhance/player/url/v1` | `{ids:"[id]", level, encodeType:"flac"}`；`url` 空或有 `freeTrialInfo` → unplayable |
| 登出 | weapi | `/api/logout` | — |

- weapi：`POST https://music.163.com/weapi/<路径去掉 /api/>`，表单 `params` + `encSecKey`；明文 JSON 里加 `csrf_token`（= cookie 的 `__csrf`）；头 `User-Agent`（桌面 Chrome）、`Referer`/`Origin: https://music.163.com`、`Cookie`（`os=pc; appver; osver; channel; deviceId; __remember_me` + 登录 cookie）。
- eapi：`POST https://interface.music.163.com/eapi/<路径>`，表单 `params`；明文 JSON 里加 `header`（`os/appver/osver/deviceId/versioncode/buildver/resolution/__csrf/channel/requestId`，登录后加 `MUSIC_U`）和 `e_r:false`（响应不加密），同样的键值也放进 `Cookie` 头；UA 是 PC 客户端。
- 设备号：每个源一个 52 位十六进制 `deviceId`，扫码前在内存里，登录成功后存进 `netease.json` 的 `device`。
- realIP：设置了就加 `X-Real-IP` 和 `X-Forwarded-For`（跳到别的主机时 `net` 会去掉这两个头）。
- 不要求登录：搜索、歌词、歌曲详情、播放地址（没登录时匿名请求，登录后带 cookie）；要登录：歌单、我喜欢、每日推荐、最近播放、账号。
- **最近播放（2026-11-30）**：选 NeteaseCloudMusicApi / api-enhanced 的 `record_recent_song` 模块用的 `/api/play-record/song/list`（weapi，`limit` 默认 100）做主接口，因为它就是网页版 / 客户端「最近播放」那份数据，**按播放时间倒序**、每条是完整歌曲对象（不用再查 song/detail）；`user_record`（`/api/v1/play/record`，`type=1` 最近一周）是**听歌排行**（按次数排，不是时间顺序），只作降级。规则：登录失效（`auth`）不降级、直接提示重新扫码；主接口出错（非 200 code、HTTP 错、格式不对）才降级；降级也不行时报主接口的错（降级接口对没权限回 `-2`「无权限访问」，不拿它当提示）；主接口回空列表就是空，不降级。**官方对没登录 / 失效 cookie 不报 301**，而是回 `code 200 + 空列表`（`user_record` 回 `-2`），2026-11-30 在沙箱匿名实测；所以先用 `/api/w/nuser/account/get` 确认登录（`_uid()`，结果缓存 2 分钟），没登录 401「网易云还没登录（设置 → 音乐源 → 扫码登录）」。兼容服务模式对应 `/record/recent/song?limit=100`，降级 `/user/record?uid=&type=1`。列表里的 VIP / 无版权歌和其他列表一样，播放时才判 `unplayable`、前端提示并跳下一首。
- 注意：网易云的播放记录是官方 App / 网页上报的；工作台播放器取播放地址不会上报听歌记录，所以在工作台里放的歌**不会**出现在网易云的「最近播放」里（Navidrome、Jellyfin 同理：播放器没调 scrobble / 播放进度上报）。
- CDN：接口给的 `http://…music.126.net` 地址，服务端取时升级成 https（`CDN_HTTPS`），直连 302 也给 https。
- 错误映射（给用户的中文，不带地址/账号）：301/302 → 401「登录已失效，请重新扫码」；响应带 `abroad:true` 或 code 460 → 提示填 realIP；-462/8810/8821 → 「要求安全验证」；405/406/509 → 「请求太频繁」；其他 code → 「网易云接口出错（代码 N）」；HTTP 非 2xx 且不是 JSON → 「（HTTP N）」；网络不通 → 「连不上网易云，请检查服务器网络」（日志只记路径和异常类名）。
- 参考的开源实现（只学协议，代码自写）：NeteaseCloudMusicApi（Binaryify，MIT；现由 NeteaseCloudMusicApiEnhanced/api-enhanced 维护）的 `util/crypto.js`、`util/request.js`、`module/*`；pyncm（mos9527，Apache-2.0，原仓库和 PyPI 包都已下架，看的是存档 fork）；musicbox（darknessomi，MIT）`NEMbox/encrypt.py`、`api.py`。
- 测试：`tests/test_music_neteasecrypto.py`（FIPS-197 / SP 800-38A / RFC 1321 标准向量、与 Node.js OpenSSL 结果逐字节比对、二维码结构）；`tests/test_music_netease.py` 的 `NeteaseBuiltinTest`（假官方服务器按真协议解密、核对头和 cookie、Set-Cookie 登录、错误映射、老配置兼容与切换模式）；`NeteaseLiveTest` 设 `WB_NETEASE_LIVE=1`（海外机器再设 `WB_NETEASE_REALIP`）才真的匿名请求网易云（含「最近播放没登录 → 提示扫码」的映射）。
- 已知风险：协议随时可能改（api-enhanced 已开始对部分接口用新的 xeapi/neapi，本实现没跟）；海外服务器不填 realIP 时多数歌曲拿不到地址；扫码登录可能触发网易云风控（需要在 App 里验证）；家用代理的 fake-ip DNS 会让 CDN 地址解析成 198.18.x.x，被公网校验拒绝，这种环境要关掉 fake-ip 或给 *.126.net 走真实 DNS。

## 16. 备份：插件声明自己的数据路径（2026-11-30）

工作台的「备份与恢复」（`wbcore/backup.py`，见 `docs/DEVELOP.md`「备份与恢复」）只认登记表里的路径（白名单）。插件的数据默认怎么备份：

- **用户插件**：`plugins/<id>/`（代码）和 `data/plugins/<id>/`（`ctx.store`、设置等）整个属于「插件」类，默认就在备份里；`*.log`、`*.tmp`、`*.lock` 不收。`settings` 里 `type: "secret"` 的设置项不含密钥时自动去掉（恢复时保留这台机器当前的值）。要调整就在 manifest 写（都可省，路径相对 `data/plugins/<id>/`，`/` 结尾是目录，支持 `*` 通配）：
  ```json
  "backup": {"exclude": ["cache/", "*.tmp"], "secret": ["oauth.json"]}
  ```
  `exclude` 不进备份（缓存、可以重新拉的东西）；`secret` 归「密钥和登录信息」类（用户勾选才带，恢复插件类时不会被移走）。其他字段内核不认。
- **第一方包**：数据不在 `data/plugins/` 下的，在 `packs/<id>/manifest.json` 写 `"backup": [{"path": "history/", "category": "plugins"}, {"path": "watch.json"}]`（相对状态根；`category` 可省，默认 `plugins`，也可以是登记表里别的类别 id，不能是 `files`；`"secret": true` 归密钥类）。不能声明内核已登记或永远不收的路径（`sessions.json`、`data/backups/`、`cache/`…），也不能是 `chat/` 下的。邮箱包声明 `data/mail/accounts.json`（插件类）和 `data/mail/secrets.json`（`"secret": true`；含应用专用密码、「用 Google 登录」的 refresh token 和部署者自带的 OAuth 客户端密钥），邮件缓存 `cache.sqlite3` 不声明（可以重新同步，不进备份）；2026-12-05 账号多的 `notify`（新邮件推到手机）、`fast`（cloud-mail 秒级同步）字段跟着 `accounts.json` 走，推送去重 `data/mail/notified.json` 是运行态，不声明。
- **扩展包（2026-12-04，§21）**：代码目录 `packs_ext/` 整个归「插件」类，`data/packs_ext_trash/`、`data/packs_ext_tmp/` 永远不收；扩展包 manifest 的 `backup` 声明和内置包一样认，备份包里带着的扩展包 manifest 在恢复时也认（扩展包还没装到新机器上也能恢复它的数据）。示例扩展包声明了 `ext_demo.json`（插件类）。
- 内核模块新加运行态文件时，要在 `backup.CATEGORIES` 登记（不登记就不进备份），有自己文件锁的写进 `locks`，有内存缓存的在 `backup._reload` 里让它失效，并在 `tests/test_backup.py` 加用例。
- 自动备份类别是用户自己勾的（2026-12-04，`data/backup_settings.json` 的 `auto.categories` + 快照 `auto.known`）：插件 / 包声明的路径归到哪个类别，就跟着那个类别进不进自动备份。内核以后在 `backup.CATEGORIES` **新增一个类别**时：`default` 不写（= True）的，用户保存设置之后才出现的这个类别会自动进自动备份；写 `"default": False` 的（大文件、敏感数据）不会自动进，要用户在「自动备份 · 设置」里勾。详见 `docs/DEVELOP.md`「备份与恢复」→「自动备份备哪些」。
- Agent 能力：`backup.list`（read）、`backup.create`（write，撤销不了：Agent 每次调都弹窗问用户；只生成不含密钥的备份）。没有恢复和删除能力。

## 17. 全局搜索提供者（2026-11-30）

工作台顶栏的全局搜索（Ctrl+K / ⌘K，`GET /api/search`，能力 `search.query`）把各处的数据放在一个框里搜。**提供者 = 能力注册表里名为 `search.source.<类型>` 的 read 能力**（和日程来源 `calendar.source.<id>` 同一个套路）；实现在 `wbcore/search.py`。内核自带 `mindmap`（导图标题 / 节点，思维导图包停用时不参与）、`todos`、`calendar`、`work_records`、`chat`；第一方包 `files`（文件快传按文件名）、`notes`（随手记）、`mail`（邮箱：主题 / 发件人 / 收件人 / 摘要，只搜本地缓存，label「邮件」，order 75）就是按下面的写法接的。

**第一方包**（`packs/<id>/pack.py`）：

```python
def search_visits(args, ctx):
    from wbcore import search as S
    words, limit = args["words"], args["limit"]        # words：已 casefold、去重的关键词（空格分隔 = 都要有）
    hits = []
    for v in load_visits():                            # 你自己的数据；只读，别写盘
        if S.expired(args):                            # 到了总时间预算（args["until"]，time.time() 秒）就停，标 partial
            return {"items": hits, "partial": True}
        if not S.match(words, v["customer"], v["note"]):   # 大小写不敏感的子串，全部关键词都要有
            continue
        hits.append({"id": v["id"], "title": v["customer"], "text": v["note"], "sub": "客户拜访 · " + v["day"],
                     "url": "/?mode=visits&id=" + v["id"], "time": v["created"], "date": v["day"]})
    hits.sort(key=lambda h: -h["time"])
    return {"items": hits[:limit + 1], "more": len(hits) > limit}

def register(r):
    from wbcore import search as _search
    r.capability("search.source.visits", search_visits, label="客户拜访", agent=False, meta={"order": 80},
                 schema=_search.SOURCE_SCHEMA, desc="全局搜索提供者：客户拜访")
```

- `label` 是分组名和筛选 chip 的名字（2–6 个字）；`meta.order` 决定分组顺序（内核 10–50，文件 60，随手记 70，用户插件 90）；类型 id = 能力名去掉 `search.source.`（`[a-z][a-z0-9_]*`）。**一定写 `agent=False`**：提供者不单独作为 Agent 工具，Agent 用汇总的 `search.query`。
- handler 收到 `args = {"q": 原始搜索词, "words": [...], "limit": 每类上限, "until": 截止时间}`，返回 `{"items": [...], "more": bool, "partial": bool}`（或直接返回列表）。每条：`id`、`title`（必填，≤200 字）、`text`（可选，摘要从这里截，给纯文字，别给 HTML / Markdown 记号）、`hay`（可选，只参与匹配不显示，如标签）、`sub`（可选，出处）、`url`（**同源相对地址**，别的一律清空）、`time`（unix 秒）或 `date`（`YYYY-MM-DD`）。
- 内核会对每条**再核一遍**「全部关键词都在 title / text / sub / hay 里」（不命中的丢掉）、清控制字符、截摘要并标命中位置、按 `limit` 截断；前端逐段转义后再包 `<mark>`，提供方不要自己拼 HTML、不要自己截摘要。
- 时间：所有提供方并行跑，**总共 1.5 秒**；到点没返回的那一类在结果里标「超时」（`partial`），别的类型照常显示。超时线程不会被杀，所以要自己看 `S.expired(args)`、只读本地数据 / 缓存，**不要联网**。抛异常只让这一类显示「出错」。
- 只读：搜索时不能改数据、不能发通知、不能 emit 事件。包停用 = 不参与（能力注册表按提供方启停过滤）。
- 跳转：`url` 要能直接定位到那一条（比如 `?id=` 打开并高亮）。页面支持定位参数的话写进 README；思维导图 `?map=&node=`、聊天 `?a=&msg=`、待办 `?todo=&date=`、文件 `?id=`、随手记 `?id=` 可以参考。

**用户插件**（`plugins/<id>/`）：在 `provides` 里声明一个名为 **`<插件 id>.search`** 的 read 能力，schema 至少收 `q`（可选收 `limit`），`handle(ctx, "<id>.search", {"q", "limit"})` 返回 `{"items": [...]}`，条目字段同上。内核按插件名显示分组（类型 id = 插件 id），经 `capabilities.call` 在子进程里调（审计照记），时限是 1.5 秒预算里剩下的时间；插件停用就不参与。别把它标 `risk: high`（high 的不参与）。

```json
{"name": "visit_log.search", "mode": "read", "desc": "按客户名 / 内容搜拜访记录（全局搜索会调）",
 "schema": {"q": {"type": "string", "required": true, "max": 200}, "limit": {"type": "integer", "min": 1, "max": 50}}}
```

**能力 `search.query`**（read，provider core）：`{q（必填，≤200）, types?（数组或逗号分隔的类型 id）, limit?（每类 1–20，默认 8）}` → `{ok, q, partial, took_ms, types:[{type,label}], groups:[{type, label, more, partial, ok, items:[{id, title, snippet, sub, url, time, date?}]}]}`。插件里 `ctx.call("search.query", {"q": "报价"})`，包里 `capabilities.call("pack:<我>", "search.query", {...})`，Agent 在工具清单里直接能用。

**外壳页里的 iframe**：工作台外壳会给同源子 iframe 的页面挂 Ctrl+K（页面插件不用做什么）；自己再动态嵌一层同源 iframe 的，可以 `parent.WBSearch.hook(那个 iframe 的 contentWindow)`，或者在里面直接 `parent.WBSearch.open()`。

## 18. 首页卡片：标准做法（2026-11-30）

> 需求原话：「首页的展示内容用户可以自己设定吗」「这些以后开发插件 给好文档 让ai 开发的时候 自己写好卡片的展示内容」。

**规矩：开发新插件时默认设计一张首页卡片**——把插件里「打开首页时最想一眼看到的东西」放上去。确实没有合适内容的（纯设置类、一次性工具），在交付说明里写一句理由。

首页每张卡片（内核卡、第一方包的卡、用户插件的卡）都会自动出现在首页顶部「编辑首页」弹窗里：用户可以开关、上下调顺序、恢复默认，设置存服务器 `data/home_layout.json`，所有设备同步（`GET/POST /api/home/layout`，见 `docs/DEVELOP.md`「首页布局」）。**插件不用、也不能自己改首页布局**；用户隐藏卡片只是首页不显示，插件本身、能力、定时任务照常运行。新卡片默认显示。

### 18.1 怎么登记

**用户插件**（`plugins/<id>/manifest.json` 的 `cards`，最多 4 张）：卡片的数据来自本插件一个 `mode: read` 的能力，内核不执行任何插件写的 HTML。

```json
"cards": [{"id": "recent", "title": "最近拜访", "capability": "visit_log.card", "type": "list", "every": 300, "size": "half"}]
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `title` | 是 | 卡片标题，1–20 字（手机上建议 ≤8 字） |
| `capability` | 是 | 本插件 `provides` 里 `mode: read` 的能力（或 `<id>.source`）；建议单独写一个 `<id>.card` 能力，直接按 §18.2 的格式返回 |
| `type` | 否 | `list`（默认）/ `metric` / `text` / `table`，见 §18.2 |
| `id` | 否 | 1–24 个小写字母 / 数字 / 下划线。「编辑首页」靠它记住这张卡的开关和顺序（完整 id 是 `plugin:<插件 id>:<id>`）；不写就用能力名去掉「`<插件 id>.`」。**写了就别再改**，改了用户的设置会对不上 |
| `params` | 否 | 调能力时的参数，按能力的 schema 传 |
| `every` | 否 | 刷新间隔秒数，30–86400，默认 300 |
| `size` | 否 | `half`（默认，宽屏半行、≤1180px 一整行）/ `full`（一整行） |

卡片出现在首页「我的插件卡片」一行；标题右边自动有「插件名 ›」链到 `/?mode=plugins&view=<插件 id>`（插件自己的页面）。

**第一方包**（`packs/<id>/pack.py`）：`r.home("card", …)`，卡片放在首页顶部可拖动的卡片区，和日历、倒计时、天气在一起。**不写 HTML**，给一个返回 §18.2 数据的函数：

```python
r.home("card", key="recent", title="最近拜访", data=home_card, url="/?mode=visits", link="全部",
       icon="note", every=0, order=40)
```

| 参数 | 说明 |
|---|---|
| `key` | 1–24 个小写字母 / 数字 / 下划线；卡片 id = `pack:<包 id>:<key>`（同一个包登记多张时 key 不同；**写了就别再改**） |
| `title` | 1–12 字，必填 |
| `data` | `data() -> dict`，按 §18.2 返回；由内核在后台线程里调，**每张最多 3 秒**（超时、抛异常都只让这一张显示「暂不可用 · 重试」） |
| `url` / `link` | 标题右边「`link` →」的跳转地址（同源，`/` 开头）和文字（默认「打开」，≤8 字） |
| `icon` | 内核图标名（`wbcore/views_assets.ICONS`：`note`、`upload`、`plug`、`cal`、`timer`、`link`、`cloud`、`server`、`mail`…），可省 |
| `every` | 0（默认，只在打开首页时取一次）或 60–86400 秒定时刷新 |
| `default_on` | 默认 `True`；`False` = 默认隐藏，用户在「编辑首页」里自己打开 |
| `live` | （2026-12-02，可选）这张卡显示哪些数据域，如 `("mindmap",)`、`("file", "clip")`：别处改了这些数据（§20）首页马上重取这张卡；不给 = 任何数据变化都重取（有防抖）。**新卡都写上** |
| `order` | 同区域里的默认先后（小的在前；内核卡在前，包卡按 order 排在后面） |

参数不对时 `register` 直接报错（这个包标成「出错」，不影响内核和别的包）。老的 `r.home("kpi" | "main1" | "main2", render, title=…)` 只给写整块 HTML 的老卡兼容用，**新包不要用**。

### 18.2 卡片数据格式

能力（用户插件）或 `data()`（包）返回一个 dict。字段超长内核会截断加「…」，所有文字都会转义（写了 HTML 也只会原样显示成文字），**不要自己拼 HTML**。

**通用字段**（每种类型都能用）：

| 字段 | 上限 | 说明 |
|---|---|---|
| `type` | — | 包的卡用它决定画法（`list` / `metric` / `text`，默认 `list`）；用户插件的类型以 manifest `cards[].type` 为准，这里可以不写 |
| `ok` | — | `false` = 出错，`msg`（≤60 字）写人话原因，显示见下面「空和出错」 |
| `empty` | 40 字 | 没有内容时显示的话，默认「暂无内容」。写成下一步该做什么：「还没有导图，点「全部」新建一张」 |
| `actions` | 2 个 | 卡片底部的按钮 `[{"text": "写一篇", "url": "/?mode=notes&view=new"}]`，`text` ≤8 字，`url` 同源 |
| `note` | 60 字 | 卡片右下角的小字，如「共 12 张」 |

**`list` 列表**：`items: [{title, sub, url, badge, mark}]`，**最多显示 6 条**（建议给 3–5 条）。

| 字段 | 上限 | 说明 |
|---|---|---|
| `title` | 60 字（一行，放不下省略号） | 必填；空的条目跳过 |
| `sub` | 80 字（一行） | 第二行小字：时间、分类、数量，如「3 个节点 · 今天 14:30」 |
| `url` | 500 字 | 点这一条去哪：**只认同源地址**（`/` 开头，不是 `//`，没有空白 / 反斜杠），在工作台里打开；别的地址一律不生成链接 |
| `badge` | 8 字 | 标题右边的小标签：「草稿」「剪贴板」「3 个版本」 |
| `mark` | 2 字 | （2026-12-02，可选）`badge` 左边的白字小方块：`{"text": "G", "color": "#d93025", "title": "Gmail"}`，`color` 只认 `#rrggbb`（不对用灰色）、`title` ≤20 字是悬停提示；用来标「来自哪一家 / 哪一类」（邮箱卡片标服务商），颜色要配白字对比度 ≥ 4.5:1 |

用户插件的旧写法照旧能用：结果里第一个数组当列表，标题取 `title/name/标题/text/label`，副标题取 `desc/sub/time/时间/date/摘要/value`；旧插件 `link` 是 `http(s)://` 外链的仍在新标签打开（兼容，**新插件不要用外链**）。

**`metric` 数字**：`value`（≤16 字，必填，没有就显示 `empty`）、`unit`（≤8）、`label`（≤30）、`delta`（≤16，如「+3.2%」）、`url`（点数字去哪，同源）。涨跌颜色不由卡片决定，需要红涨绿跌的请链到插件页面去看。

**`text` 文本**：`text`（最多显示 2000 字，保留换行；**建议 ≤200 字**，首页不是看长文的地方），没有就用 `msg`。

**`table` 表格**（只有用户插件的卡支持）：取结果里第一个对象数组，最多 8 行、前 5 列，横向可滚动。手机上表格最挤，能用 `list` 就别用 `table`。

**空和出错**：

| 情况 | 卡片显示 |
|---|---|
| 列表为空、`value` / `text` 为空 | `empty`（默认「暂无内容」） |
| `ok: false` | 包：「暂不可用（`msg`）· 重试」；用户插件：「暂时取不到」，底部「✗ `msg` · N 分钟后重试」（已显示过的数据保留） |
| 抛异常 / 超时（包 3 秒、用户插件按能力 timeout） | 「暂不可用 · 重试」（包）/「暂时取不到」+ 下次重试时间（用户插件，1→2→4…最多 30 分钟退避，已显示的数据保留） |
| 插件停用 / 删除 | 卡片不出现，也不在「编辑首页」列表里；用户原来的开关和顺序留在文件里，再启用后还在 |

### 18.3 刷新与加载

- 首页先画卡片外壳，进视口（提前 300px）才去取数据；用户隐藏的卡片不出页、也不取数据。所以 `data()` / 能力只读本地数据或缓存，**不要在里面联网**（外部数据用 `r.refresh` / `schedule` 定时取好存起来，卡片只读缓存）。
- 刷新间隔：用户插件 `every` 30–86400 秒（默认 300）；包 `every` 0 或 60–86400。页面看不见（切到别的标签、锁屏）时不刷新。按「数据多久变一次」选最慢的合适值：一天才变一次的就别 60 秒刷。

### 18.4 尺寸（手机 390 宽为准）

- 首页顶部卡片区在 390 宽是一列，卡片内容区约 320px 宽；用户插件的卡在 ≤1180px 宽时占一整行。
- 每条 `title` / `sub` 都是一行，放不下内核加省略号，所以**最重要的字放前面**（「样品 A 报价 7820」比「今日报价：样品 A 7820」好）。
- 卡片高度：列表 3–5 条、加 `actions` 一行，手机上约一屏的三分之一；不要做成「再往下滚很久」的长卡。
- `actions` 最多 2 个、每个 ≤8 字，390 宽一行放得下；`badge` ≤8 字。
- 不要在卡片里放大图、视频、表单；要输入的事情放到插件页面，卡片上给一个 `actions` 按钮过去。

### 18.5 完整最小示例：用户插件

`manifest.json`（只列和卡片有关的部分）：

```json
{
  "id": "visit_log", "name": "客户拜访", "version": "1.1.0", "api_version": 2,
  "provides": [
    {"name": "visit_log.card", "mode": "read", "desc": "首页卡片：最近 4 次拜访", "agent": false}
  ],
  "cards": [{"id": "recent", "title": "最近拜访", "capability": "visit_log.card", "type": "list", "every": 600}]
}
```

`plugin.py`：

```python
def _card(ctx):
    items = ctx.store.get("items", []) or []
    rows = list(reversed(items))[:4]
    return {"ok": True,
            "items": [{"title": v["customer"], "sub": (v.get("note") or "")[:40] + " · " + v["date"],
                       "url": "/?mode=plugins&view=visit_log", "badge": "待跟进" if v.get("next_date") else ""}
                      for v in rows],
            "empty": "还没有拜访记录，去插件页记一次",
            "actions": [{"text": "记一次", "url": "/?mode=plugins&view=visit_log"}],
            "note": ("共 %d 次" % len(items)) if len(items) > 4 else ""}


def handle(ctx, name, args):
    if name == "visit_log.card":
        return _card(ctx)
    ...
```

自测：`POST /api/agent/exec {"plugin": "visit_log", "capability": "visit_log.card", "args": {}}`，看返回的形状和长度对不对，再分别试「没有数据」「数据很多」两种。

**第一方包**的写法见三个参考实现（2026-11-30，都按本节写）：

| 卡片 | 代码 | 显示 | 点击 |
|---|---|---|---|
| 最近导图 | `packs/mindmap/core.py` `home_card` | 最近更新的 5 张：标题 /「N 个节点 · 时间」，多于 5 张时右下角「共 N 张」 | 每条打开那张 `/?mode=mindmap&map=<id>`；标题旁「全部 →」到导图页 |
| 文件快传 | `packs/files/pack.py` `home_card` | 最近 4 个文件：名字 /「大小 · 时间」、多版本标「N 个版本」；再加剪贴板最新一条（标「剪贴板」） | 文件 `/?mode=files&id=<id>`（定位高亮）；剪贴板那条和底部按钮到 `/?mode=files&view=clip` |
| 最近随手记 | `packs/notes/pack.py` `home_card` | 最近 4 篇（不含工作记录）：标题 /「分类 · 日期」、草稿标「草稿」 | 每条打开那篇 `/?mode=notes&id=<id>`；底部「写一篇」→ `/?mode=notes&view=new` 直接打开新文章编辑器 |
| 未读邮件 | `packs/mail/pack.py` `home_card` | 各账号合并的最近 5 封未读：主题 /「发件人 · 时间」、badge 是账号名；有账号同步出错时右下角写出来；没账号时空状态 +「添加邮箱」 | 每条打开那封 `/?mode=mail&id=<id>`；标题旁「收件箱 →」 |

```python
# packs/visits/pack.py —— 第一方包的最小写法
from wbcore.util import when_text      # 「刚刚 / 5 分钟前 / 今天 14:30 / 昨天 / 11-28」

def home_card():
    rows = load_visits()[:4]           # 只读本地数据
    return {"type": "list",
            "items": [{"title": v["customer"], "sub": when_text(v["created"]), "url": "/?mode=visits&id=" + v["id"]}
                      for v in rows],
            "empty": "还没有拜访记录"}

def register(r):
    r.home("card", key="recent", title="最近拜访", data=home_card, url="/?mode=visits", link="全部", icon="note")
```

### 18.6 卡片设计检查清单

- [ ] **显示什么最有用**：打开首页那一刻用户最想知道的是什么？优先「最近的 / 待处理的 / 快到期的 / 有变化的」，不是全部数据，也不是统计报表。一张卡只回答一个问题，标题就是这个问题（「最近导图」「待跟进客户」「今日报价」）。
- [ ] **选对类型**：几条记录用 `list`；一个关键数字（余额、待办数、库存）用 `metric`；一句话提醒用 `text`；`table` 尽量不用。
- [ ] **每条都能点**：`url` 直接打开那一条（插件页面支持 `?id=` 之类的定位参数，写进 README），而不是只到列表页；整张卡的「更多 →」到插件页面。只用同源地址。
- [ ] **空的时候也有用**：`empty` 写成下一步要做什么，再给一个 `actions` 按钮（「写一篇」「上传」「记一次」）。
- [ ] **手机上的样子**：在 390 宽下看过——标题 ≤8 字、每条一行放得下最要紧的字、3–5 条、按钮 ≤2 个；没有横向滚动条。
- [ ] **快而且不联网**：数据函数只读本地 / 缓存，远小于 3 秒；`every` 选最慢的合适值。
- [ ] **出错不吓人**：数据源有问题时返回 `{"ok": false, "msg": "人话原因"}`，别抛一大段异常。
- [ ] **id 稳定**：`cards[].id` / `key` 定了就别改；同一插件多张卡 id 不同。
- [ ] **隐私**：首页谁都可能瞄一眼——金额、客户隐私类的内容想清楚要不要上首页，或者默认隐藏（包：`default_on=False`）。

## 19. 撤销：Agent 操作记录（2026-12-02，一期；二期起决定 Agent 能不能直接做）

实现：`wbcore/journal.py`，接入点在 `wbcore/plugins/capabilities.py`。Agent（`agent:<编号>`）或联动规则（`rule:<规则 id>`）每次**成功**调用 write 能力，内核都记一条，用户在首页「Agent 最近做了什么」（卡片 + 3D 弹窗）里看，7 天内一键撤销。**二期（2026-12-02）起，有没有撤销钩子决定 Agent 能不能直接做**（§11.5）：登记了 `undo=` 的，总开关开着时 Agent 直接执行；没登记的每次弹窗问用户。

**建议：新写的第一方 write 能力都登记撤销。** 确实撤销不了的（对外发送、花钱、没有回收站又不好留底的删除），不登记 `undo`（对外发送 / 删除 / 恢复备份 / 花钱再写上 `ask=`），Agent 每次调都会弹窗问用户，执行了照样记一条、标「不能撤销」，在交付说明里写一句理由。

### 19.1 怎么登记

```python
r.capability("visits.add", visits_add, mode="write", undo=visits_undo, ...)   # 第一方包；内核 capabilities.register(..., undo=fn)
```

- `undo` 只能给 `mode="write"` 的能力（否则 `register` 报错）。
- handler **成功以后**调一次 `ctx.journal(...)`，告诉内核这次改了哪个对象、撤销要什么：

```python
ctx.journal(type, id, name="", summary="", undo=None, snap=None, url="", reason="")
```

| 参数 | 说明 |
|---|---|
| `type` | 对象类型，小写字母开头 ≤24 字（`note` / `file` / `clip` / `mindmap` / `mail_draft` / `todo` / `rule`，你的包自己起，如 `visit`） |
| `id` / `name` | 对象 id、显示名（≤60 字，标题 / 文件名这类，**不写正文**） |
| `summary` | 一句人话（≤120 字），列表里就显示它：「新建拜访记录「华东张三」」。**不写正文、不写密钥**；文字内容只写字数（「往剪贴板发了一段文字（12 字）」） |
| `undo` | 撤销令牌：对象 id + 版本号或指纹（`wbcore.util.fingerprint(obj)`），≤4KB，存进记录文件；**不放正文、不放密钥** |
| `snap` | 留底：撤销要恢复的「改之前的字段」（改操作才需要；新建的撤销 = 删掉，不用留底）。内核单独存（0600，≤256KB，7 天或撤销成功后删），列表接口从不返回 |
| `url` | 打开这个对象的同源地址（`/` 开头），弹窗里给「打开」链接 |
| `reason` | 给了 = 这条不能撤销，弹窗里显示原因（比如「这次没有改动任何内容」） |

- 调用方不是 Agent / 联动规则（用户、内核、别的包、插件）时 `ctx.journal` 不起作用，handler 不用自己判断。
- 没登记 `undo` 的照样记一条（「这个操作不支持撤销」）；登记了但 handler 没调 `ctx.journal` 的记「提供方没留撤销信息」。
- 记录写不上（磁盘满、文件坏）**绝不影响**能力调用本身，只在服务器日志里一行 `[journal] 记录失败`。

### 19.2 撤销钩子

`undo(entry, ctx) -> dict` 或 `(状态码, dict)`；`entry`：`id`、`at`、`cap`、`caller`、`ref{type, id, name, url}`、`undo`（你给的令牌）、`snap`（你给的留底，没有是 None）；`ctx.caller == "user"`。

每个钩子都要做到：

1. **和正常写操作用同一把锁**，在锁里先比对、再动（别先读、放锁、再写）。
2. **比对**：令牌里的版本号 / 指纹和现在的对不上 = Agent 写完以后有人改过 → 不覆盖，`raise ValueError("你之后又改过，…去哪里自己改")`（= 409）。
3. **对象不在了**：`raise LookupError("人话")`（= 410）。
4. 成功返回 `{"ok": True, "msg": "人话：撤了什么"}`（toast 显示它）。

| 钩子里 | 用户看到 |
|---|---|
| 正常返回 | 200，这条标「已撤销」，另记一条「撤销：…」（调用方 `user`） |
| `raise ValueError` / 返回 409 | 409「撤销没成」+ 你的人话，之后不能再点 |
| `raise LookupError` / 返回 410 / 404 | 410 / 404 同上 |
| `raise PermissionError` | 403 |
| 其他异常 | 500「撤销出错了，稍后再试」（详情只在服务器日志），**可以再点** |

内核替你管：重复撤销（409「已经撤销过了」）、同一条并发撤销（只有一个进得去，其余 409）、超过 7 天（409，只显示不能撤）、提供方停用 / 卸载（409）、留底丢了（410）。

### 19.3 接口和错误码

`GET /api/agent-actions?limit=&before=`、`POST /api/agent-actions/undo {id}`（只给浏览器会话：登录 + `X-WB` + 同源、≤8KB；Agent 令牌 401，`/api/agent/` 下没有撤销路由——**Agent 不能替用户撤销**）。字段见 `docs/DEVELOP.md`「Agent 操作记录与撤销」。

**撤销后页面跟着变（2026-12-02）**：撤销成功后，首页弹窗会先把已加载的首页小卡（本卡和各包的标准卡片）用一次 `/api/home/cards?ids=…` 重新取一遍，然后在 `window` 上发出 `wb-data-change` 事件，`detail` 为 `{source: "undo", type, id}`。首页上自己维护状态的模块要监听这个事件并重新读取，目前日历待办 `calendar-todos.js` 和日程汇总 `calendar-hub.js` 已经接上。包里的首页模块如果自己缓存了数据，也照这个做法监听，不需要判断 type，收到就重读。

**删除 / 清空记录（2026-12-02）**：`POST /api/agent-actions/delete {id}`、`POST /api/agent-actions/clear {}`（同样只给浏览器会话：登录 + `X-WB` + 同源、≤1KB，Agent 令牌 401——**Agent 不能替用户删记录**）。只删记录和留底，**不动对象本身，也不调你的撤销钩子**；删掉的记录不能再撤销。用户可能随时删掉一条，所以撤销钩子不要假定记录一直在，也不要把对象状态存在记录里。记录 30 天后自动删（`journal.DROP_DAYS`），7 天内能撤销（`KEEP_DAYS`）。列表默认把「撤销：…」那条折叠进原条目（原条目「已撤销」+ 撤销时间）。

> 2026-12-02 起有了全站实时更新（§20）：`journal.record` 只广播 `agent_action`，对象域由能力注册表负责；撤销成功后单独广播对象域，避免重复。即使撤销钩子已恢复对象、但 undone 状态写回失败，接口仍回 200 并广播对象变更，同时提示「已撤销，但记录没写上」。新代码用 `WBC.onData`，它也会收到本页发的 `wb-data-change`；`wb-data-change` 事件照旧发、照旧能听。

### 19.4 最小示例

```python
# packs/visits/pack.py
from wbcore import util

def visits_add(args, ctx):
    row = save({"customer": args["customer"], "day": args["day"], "by": ctx.who})
    ctx.journal("visit", row["id"], name=row["customer"], summary="记了一次拜访「%s」" % row["customer"],
                undo={"id": row["id"], "fp": util.fingerprint(row)}, url="/?mode=visits&id=" + row["id"])
    return {"ok": True, "visit": row}

def visits_undo(entry, ctx):
    u = entry["undo"]
    with LOCK:                                   # 和 save() 同一把锁
        rows = load()
        row = next((r for r in rows if r["id"] == u["id"]), None)
        if row is None:
            raise LookupError("这条拜访记录已经不在了")
        if util.fingerprint(row) != u["fp"]:
            raise ValueError("这条你之后又改过，没有删；不要的话去拜访记录里自己删")
        write([r for r in rows if r["id"] != u["id"]])
    return {"ok": True, "msg": "已删掉「%s」" % row["customer"]}

def register(r):
    r.capability("visits.add", visits_add, mode="write", undo=visits_undo, desc="记一次客户拜访",
                 schema={"customer": {"type": "string", "required": True, "max": 100},
                         "day": {"type": "string", "required": True, "max": 10}})
```

参考实现（2026-12-02）：`wbcore/todo_agent.py`（`undo_create` / `undo_update`，改操作带留底）、`packs/notes/pack.py`（`undo_create` / `undo_save_version`）、`packs/files/pack.py`、`packs/files/clipweb.py`、`packs/mindmap/core.py`（移到「最近删除」）、`packs/mail/draftweb.py`（新建删、修改恢复，已发送 409）、`packs/mail/pack.py` 的 `undo_trash`（2026-12-03：从邮件服务器垃圾箱移回收件箱；已经移回 409、垃圾箱里找不到 410、连不上服务器返回 502 让用户可以再点）、`wbcore/plugins/rules.py`（`undo_propose`）。测试照 `tests/test_agent_actions.py`：每个钩子至少测正常撤销、之后被改过、重复撤销、对象不在了。

**用户插件**（`plugins/<id>/`）这一期还不能登记撤销：它们的 write 能力照样记，标「不能撤销」。三期会由内核在调用前给插件数据目录做快照（设计稿 `notes/agent-hub-design.md`）。

## 20. 实时更新：数据变了，开着的页面马上跟着变（2026-12-02）

> 用户：「不只是待办，其他的联动也要这样」。不管数据是谁改的——Agent、联动规则、用户撤销、用户在另一台设备或另一个标签页、包的后台任务（新邮件到了、定时任务跑完）——所有开着的页面不用手动刷新就跟着变。

**做法**：服务器只广播「哪个数据域的哪个对象变了」，不带内容；页面收到后自己重读。实现：`wbcore/changes.py`（广播 + 推送接口）、`static/wb-common.js`（`WBC.onData`）。

### 20.1 数据域（type）

粗粒度，一个页面认几个就够：`todo`、`calendar`、`record`（工作记录提醒）、`memo`（首页便签）、`note`（随手记）、`mindmap`、`file`、`clip`、`mail`、`mail_draft`、`rule`、`rule_run`（联动执行记录）、`agent_action`（Agent 操作记录）、`agent_confirm`（Agent 待确认队列，2026-12-02 二期：建、处理、超时、总开关改了都广播；`static/agent-confirm.js` 据此开 / 关弹窗）、`home_layout`、`countdown`、`nav`、`plugin`（插件启停 / 设置）、`agent`、`settings`；用户插件一律 `plugin:<插件 id>`。`all` = 服务器重启过 / 断线太久，全量重读。命名：小写字母开头 ≤24 字，可带 `:<子名>`。新的包自己起名（如 `visit`），和对象类型（§19 的 `ctx.journal(type, …)`）用同一个词。

### 20.2 服务器端：谁 bump、什么时候 bump

`from wbcore import changes` → `changes.bump(type, id="", origin=None, by="")`：线程安全、**从不抛异常**（广播失败绝不影响写操作），返回新的 seq。**宁可多发一次，也不要漏。**

| 写入路径 | 谁负责 | 你要做什么 |
|---|---|---|
| 浏览器 POST 写接口（含包用 `r.post` / `r.stream_post` 登记的） | 内核：`handler` 在回 2xx 时按路径前缀 bump（`changes.POST_TYPES`；没登记的 `/api/<段>/…` 也 bump「<段>」） | 新路由的数据域和路径前缀对不上时，在 `POST_TYPES` 里加一行；**只读的 POST**（预览、试运行、测试连接、首页卡片取数）加进 `POST_SKIP`，否则两个页面会互相触发重读 |
| 能力注册表的 write 调用（任何调用方：Agent、联动规则、插件、页面 `WB.call`） | 内核：`capabilities.call` 成功后 bump。类型优先取 `ctx.journal(type, id)`，没有就按能力名前缀（`capabilities.CHANGE_TYPES`），用户插件一律 `plugin:<id>` | write handler 成功后调 `ctx.journal(...)`（§19.1），类型就对了 |
| Agent 操作记录新增 / 撤销 / 删除 / 清空 | 内核（`journal`）：记录新增只 bump `agent_action`；对象域由能力注册表统一 bump，撤销成功后也单独 bump 对象域；删除 / 清空只动记录，只 bump `agent_action` | 无 |
| 包的后台写入（同步、定时任务、清理、事件处理） | **包自己** | 写完调 `changes.bump("<你的类型>", 对象 id)`。例：邮件同步写进新邮件 / 服务器上标了已读（`packs/mail/store.apply_sync`）、快传收完一个文件 / 到期清理（`packs/files/core`）、剪贴板过期（`clip.cleanup`） |
| 用户插件的定时任务 / 立即运行 | 内核（`host.run_now`）：bump `plugin:<id>` | 无 |
| 备份恢复 | 内核：bump `all` | 无 |

字段：`{seq, type, id, at, origin, by}`。`origin` 是发起请求的标签页 id（请求头 `X-WB-Client`，内核在每个请求开头记到线程上，`bump` 不传 `origin` 时自动带上；后台线程里为空）；`by` 是谁改的显示名（Agent 名 / 联动「规则名」，能力注册表自动填；用户自己改的为空）。

### 20.3 页面：`WBC.onData`

```js
var off = WBC.onData(["visit"], function (changes) {   // types："*" 或数组；"plugin:*" 前缀匹配
  // changes = [{type, id, by, seq, reset?}]，300ms–1s 内的合并成一次；本标签页自己改的不会来
  reloadQuiet();
});
```

- **整个标签页只有一条连接**：`GET /api/changes/stream`（SSE），由最顶层同源、加载了 `wb-common.js` 的窗口（播放器外壳）负责；同源 iframe 里的页面（含用户插件的页面，只要引了 `wb-common.js`）向它登记、由它转发，**不要自己开连接**。页面看不见时断开，回来带 `since` 补发；断线指数退避（1s 起，最长 30s）；SSE 被代理缓冲（连上 10 秒没收到 hello，连续两次）或连续失败时改长轮询 `GET /api/changes?since=&wait=25`。页面出页时带了 `<meta name="wb-changes">`（出页那一刻的位置），出页到连上之间的变更也会补上。
- 本标签页发的同源写请求（`WBC.api` / `WBC.post` / `WBC.xhr`，以及页面里直接写的 `fetch` / `XMLHttpRequest`）自动带 `X-WB-Client`，所以**自己刚改的不会再回调**——改完自己更新界面（原来怎么做照旧）。
- 收到 `{type:"all", reset:true}` 要全量重读（所有订阅都会收到）。
- 兼容：每批变更也在 `window` 上派发 `wb-data-change`（`detail {source:"live", type, id, types, changes}`）；本页自己派发的 `wb-data-change`（如撤销成功，§19.3）也会转给 `onData`。只听 `wb-data-change` 的老代码照样能用，但新代码用 `onData`。

**重读的规矩**（用户原话「列表刷新时要保住滚动位置、展开状态和当前筛选，不能闪白屏」）：

1. 按**现在的筛选、现在已加载的条数**重读（比如已经「加载更多」到 80 条，就取 80 条），不要回到第一页。
2. **不要先清空**再显示「加载中…」；拿到数据直接换，内容没变不动 DOM。
3. 记下滚动位置（窗口和列表容器），换完恢复；展开 / 选中状态按 id 保留。
4. 重读失败就留着现在的，下次变更再读，不弹错误。

### 20.4 有没保存的编辑时：绝不覆盖

编辑器、表单、弹窗开着、用户正在改的那一条被别处改了：**不能覆盖用户正在写的内容**。先确认真的变了（按 id 取一次，比版本号 / 指纹，只是统计变了不算），再显示提示条，让用户自己选：

```js
WBC.staleBar(formEl, { text: "这条刚被" + (WBC.byText(changes) || "别的页面或设备上") + "改过。", action: "载入最新",
                       onAction: function () { fill(latest); } });   // 插在 formEl 最前面；WBC.staleBar(formEl, null) 收起
```

- 用户不点的话，等他保存时照现有的版本冲突处理（有 rev 的接口回 409，弹「用我这份覆盖 / 载入那边的」）。
- 对象被删了：提示「已在别处删除」，不要自动关掉编辑器（用户可能还要复制内容）。
- 提示条在 `<dialog>` 里也能显示（插在对话框内的元素里），手机 390 宽自动换行；深色主题有对应配色（对比度 ≥4.5）。
- 没有未保存的修改、也没在输入时可以直接载入最新（导图就是这样：没改动时画布直接换成最新的，位置不变）。

### 20.5 接口

- `GET /api/changes/stream?since=<seq>&epoch=<epoch>`（SSE）：登录（cookie）、`Sec-Fetch-Site` 有就要同源；**Agent 令牌（`Authorization: Bearer …`）一律 401**。先发 `event: hello`（`{epoch, seq, ping}`），然后每条变更一个事件（`id: <epoch>.<seq>`，`data` = 上面的字段），心跳 `: ping` 每 25 秒；带 `since` / `Last-Event-ID` 时先补发；`since` 已经掉出缓冲区（最近 500 条）、或 epoch 不对（服务器重启过）、或 seq 比现在还大，发一条 `{reset: true, epoch, seq}`。被挤出时先发 `event: kicked` 再断开。
- `GET /api/changes?since=&epoch=&wait=0–25`（长轮询兜底）：登录 + `X-WB: 1`；有新的立即返回 `{ok, epoch, seq, items, reset?}`，没有就最多等 `wait` 秒；满员不等待并返回 `{busy:true}`。
- 限额（`wbcore/changes.py` 顶部常量）：变化流全站最多 `STREAM_MAX`=32 条，同一登录会话最多 `STREAM_PER_SESSION`=4 条；被挤出的最早连接收到 `kicked` 后关闭，WBC 转到长轮询；变化流每条最长 `STREAM_MAX_AGE`=15 分钟，每 60 秒复查会话。聊天 `/api/chat/stream` 与 Agent `/api/agent/stream` 共用 `LEGACY_STREAM_MAX`=32，分别按会话 / Agent 令牌最多 `LEGACY_STREAM_PER_SESSION` / `LEGACY_STREAM_PER_AGENT`=4 条；每 60 秒复查身份、单条最长 15 分钟，挤出时也发 `kicked`。`Handler.timeout`=60 秒，SSE 心跳和等待粒度均小于 60 秒。长轮询同时最多 `POLL_MAX`=16 个在等，多了立即返回 `{busy:true}`；WBC 对 busy 以 5–10 秒随机抖动退避。

### 20.6 用户插件页面

正式页面（同源 iframe）引 `wb-common.js` 后可以直接 `WBC.onData(["plugin:<你的 id>"], fn)`：你的 write 能力被调用（Agent、联动、`WB.call`）、定时任务跑完都会广播 `plugin:<id>`。草稿预览在沙箱里，没有登录态，收不到。

### 20.7 参考实现

`static/calendar-todos.js`（安静重读、编辑框提示条）、`static/calendar-hub.js`、`static/home-layout.js`（首页小卡按 `data-live` 重取、首页布局提示条）、`static/agent-actions.js`（弹窗保住滚动、确认中不动）、`webui.HOME_JS`（便签、倒计时、状态卡）、`webui.PLH_JS`（用户插件卡片）、`packs/notes/static/notes.js`（列表按已加载条数重读、编辑器用原有横幅提示）、`packs/mindmap/static/mindmap.js`（没改动直接载入、有改动出提示条）、`packs/files/static/files.js` / `files-clip.js`、`packs/mail/static/mail.js`（收件箱、草稿列表、草稿编辑框）、`static/rules.js`（规则列表、执行记录、编辑弹窗）。测试照 `tests/test_live_changes.py`。

## 21. 扩展包：可上传安装的第一方包（2026-12-04）

只适合某个部署自己用的整包功能（行业专用页面、对接内部系统、带私有配置的集成……）不必进公开仓库和镜像：做成「扩展包」，**公开版镜像 + 装上扩展包 + 备份恢复 = 部署方自己的完整版**。代码 `wbcore/plugins/packs_ext.py`（安装 / 升级 / 卸载 / 回退）、`wbcore/plugins/packs.py`（加载），前端 `static/packs-ext.js|css`，测试 `tests/test_packs_ext.py`，示例 `docs/examples/ext-demo/`。

### 21.1 它是什么、和另外两种插件的区别

| | 内置包 `packs/<id>/` | 扩展包 `<状态根>/packs_ext/<id>/` | 我的插件 `plugins/<id>/` |
|---|---|---|---|
| 代码从哪来 | 随镜像（公开仓库） | 用户在插件页「安装扩展包」上传 zip（或运维用打包脚本 `--install` 装） | 用户 / Agent 上传或写草稿 |
| 接口 | `register(r)`（§0.2） | **和内置包一模一样**：`register(r)`、同一个进程、能直接 import `wbcore` | manifest + `plugin.py`（受限 `ctx`、子进程） |
| 权限 | 完整 | **完整**（不是沙箱，装之前页面上要勾「我知道这是完整权限的代码」） | 子进程隔离故障（不是安全边界） |
| 谁能装 | — | 只有登录用户在页面上（`X-WB` + 同源）；**Agent 一律不能装**（`/api/agent/plugin/upload` 收到扩展包 403 `ext_user_only`，`/api/agent/plugin/ext*`、`/api/agent/packs-ext*` 403） | 用户；Agent 只能写草稿 |
| 启用 / 设置 / 数据 | `data/plugins_state.json` 的 `packs`、`data/packs_settings.json`、包自己的数据文件 | **完全同内置包**（同一套键）：装上后原来的启用状态、设置、数据直接生效 | `data/plugins/<id>/` |
| 删除 | 记进 `packs_removed`，代码不动 | 代码进扩展包回收站，数据原地保留 | 代码进回收站，数据默认留着 |
| 备份 | 不进（随镜像） | `packs_ext/` 整个归「插件」类 | 归「插件」类 |

### 21.2 加载：`packs` 包的 `__path__`

启动时 `load_packs()` 先扫 `packs/`，再把扩展包目录 **追加** 到 `packs` 包的 `__path__` 末尾，扫 `packs_ext/`，按 manifest 的 `order` 一起导入登记。于是扩展包里的 `from packs.<共享模块> import …`、`packs.<包 id>.core` 和写内置包时一样，不用改；一个包从 `packs/` 挪成扩展包也不用改 import。

- **内置优先**：`packs/` 在 `__path__` 前面；扩展包 id 和内置包 id 一样时扩展包那份不加载（`ext.EXT_CONFLICTS` 记一笔，插件页不显示），安装时直接拒绝；共享模块名和 `packs/` 下已有的名字（目录或 `.py`）一样也拒绝。
- **利**：零改动、模块名不变（导入缓存、日志、测试都认）；扩展包能像内置包一样直接用内核。
- **弊**：命名空间是共享的——扩展包能 import 内置包的模块（可信代码，允许，但写包时仍按 §0.2「按能力名调，不要直接 import 别的包」）；以后内置新增一个和已装扩展包同名的包，会把扩展包那份挡掉（启动日志和 `GET /api/plugin-admin/ext/status` 的 `conflicts` 里能看到）；扩展包目录下任何顶层 `.py` 都会变成 `packs.<名>`，所以顶层只收 bundle.json 里列为 `shared` 的文件。**给扩展包和共享模块起一个不容易和内置包撞的名字**（比如带上自己的前缀）。
- 选这个而不是单独的 `packs_ext` 包：单独的包要把所有 `packs.xxx` import 改掉，一个包在内置和扩展之间挪动时代码、测试、兼容导出全要跟着改。
- `packs/` 里只剩 `__pycache__` 的空目录（老部署 `git pull` 删掉某个包、改由扩展包提供之后会留下）**不算包**（要有 `manifest.json` 或 `pack.py`），不会把同名扩展包挡掉。
- 目录：`WB_PACKS_EXT` 环境变量（开发 / 测试用）> `<状态根>/packs_ext`（容器 `/data/packs_ext`，裸机状态根 = 代码目录时就是 `<代码目录>/packs_ext`，已 gitignore）。
- 老部署样板 `legacy_instance.json`（见 `wbcore/config.py`）也可以作为共享文件随扩展包放在扩展包目录里：内核依次找 `packs/legacy_instance.json` 和 `<扩展包目录>/legacy_instance.json`，都没有就是通用版。只在没有 `workbench.json` 的第一次启动用一次。

### 21.3 热加载还是重启

- **热加载**（装完马上能用）：这个进程里从没导入过的包——第一次装、或卸载后装回同一份代码（同一份代码直接用内存里的模块重新登记）。导入、`register(r)`、前端资源预登记、`apikeys.API_KEYS` 快照都当场做；启用状态照 `plugins_state.json`。
- **要重启**：已经导入过、代码变了的包（升级、回退到别的版本），或共享模块内容变了（此时这个扩展包的所有包都算）。新代码放好，旧代码继续跑到重启；插件页这张卡标「新版本已放好…重启服务后生效」，`/api/plugin-admin/list` 这一行多 `restart`（原因），装好但还没加载的包也会列一行 `status: "restart"`。
- 为什么不做热替换：Python 里换掉已导入的模块没法干净（别的模块、后台线程、已登记的回调还拿着旧函数），半吊子的热替换比明确提示重启更危险。
- 卸载不用重启：包要先停用，卸载时撤掉它在内存里的全部登记（路由、能力、事件、卡片…），模块留在内存里，重启后才真没了。

### 21.4 zip 格式（bundle.json）

以示例扩展包为例：

```
ext-demo-1.0.0.zip
├── bundle.json
├── ext_demo_common.py        共享模块（shared）
└── ext_demo/manifest.json  ext_demo/pack.py
```

```json
{"format": "wb-ext-bundle", "format_version": 1, "api_version": 1,
 "name": "ext-demo", "title": "示例扩展包", "version": "1.0.0", "desc": "…",
 "packs": ["ext_demo"], "shared": ["ext_demo_common.py"],
 "files": [{"path": "ext_demo/pack.py", "size": 1950, "sha256": "…"}, …],
 "built_at": "2026-12-04T13:48:00+0800", "source": "git:<短哈希>"}
```

- `name` 2–48 位 `[a-z0-9_-]`（第一位字母或数字），`version` ≤40 位 `[0-9A-Za-z.+_-]`；`packs` 1–32 个包 id（`[a-z][a-z0-9_]{1,31}`）；`shared` 是根目录的 `<名>.py` / `<名>.json`；`files` 列出除 bundle.json 外的**全部**文件（多一个、少一个、大小或 sha256 不对都拒绝）。每个包目录要有 `manifest.json`（`id` = 目录名、`api_version: 1`）和 `pack.py`。
- 打包：`python3 docs/examples/ext-demo/build.py`（仅标准库）→ `docs/examples/ext-demo/dist/ext-demo-<版本>.zip`；`--version` 改版本号，`--out` 改输出，`--install <目录>` 不打 zip、直接装进扩展包目录（命令行部署用，目录里同名的旧文件先挪到旁边的 `packs_ext.bak-<时间>/`）。同样的代码打出同样的文件内容（时间戳固定；`built_at` 除外）。模板是同目录的 `bundle.json`。写自己的扩展包时把整个目录复制一份、改 `bundle.json`，脚本不用改。

### 21.5 上传校验（一项不能少）

登录 + `X-WB: 1` + 同源（Origin / Sec-Fetch-Site）；请求体 ≤16MB（读请求体之前 413）；`Content-Type` 只收 `application/zip` / `application/octet-stream`（415）。zip：不是 zip / 加密 / 条目超 600 个拒绝；路径不能是绝对路径、`..`、`.`、空段、反斜杠、盘符、控制字符，层级 ≤6，不收 `__pycache__`，不收符号链接和特殊文件；后缀白名单 `.py .json .js .css .html .svg .png .jpg .jpeg .gif .webp .ico .txt .md`；单个文件 ≤4MB、合计 ≤32MB、单条压缩比 >100（且 >1MB）当炸弹，读的时候最多读到上限 +1、读多了也拒绝；所有 `.py` 用 `compile()` 做语法检查（不执行），所有 `.json` 要能解析；包 id 不能和内置包、已装的用户插件重名，共享文件不能和 `packs/` 下已有名字重名。校验全过才放进暂存（`data/packs_ext_tmp/<令牌>/`，30 分钟过期），**不执行任何上传的代码**；安装时再按 sha256 核一遍暂存文件（被动过 409）。

### 21.6 接口（都要登录；POST 再要 `X-WB: 1` + 同源）

- `POST /api/plugin-admin/ext/stage`（请求体 = zip 原始字节）→ `200 {ok, token, ttl, bundle:{name, version, title, desc, built_at, source}, installed_version, packs:[{id, name, version, desc, provides, action: install|upgrade, current_version, current_bundle, files, bytes}], shared:[{name, action: new|replace|same, size}], files:[{path, size}], file_count, total_bytes, restart_expected, warnings, trust_note}`；不合格 `400 / 413 {ok:false, msg, problems:[…], code}`（`code: conflict` 是重名）。
- `POST /api/plugin-admin/ext/install {token, ack: true}` → `200 {ok, msg, loaded:[id], errors:{id: 原因}, restart, restart_ids, trash, plugins, trash}`；`ack` 不是布尔 `true` → `400 code: need_ack`；令牌不对 400；过期 / 用过 `404 code: gone`；暂存文件被动过 409。
- `POST /api/plugin-admin/ext/cancel {token}` → 清掉暂存。
- `GET /api/plugin-admin/ext/status`（要 `X-WB`）→ `{ok, dir, bundles:[{name, version, title, packs, shared, installed_at}], packs, manual（目录里有、但没有安装记录的，手动解压的）, loaded, pending:{id: 原因}, conflicts, limits, trust_note}`。
- 卸载 / 回退走原来的插件接口：`POST /api/plugin-admin/uninstall {id}`（扩展包：要先停用；代码进 `data/packs_ext_trash/<时间>-<扩展包名>-uninstall/`，这个扩展包最后一个包也卸了时共享文件一起进去；数据、设置、启用状态原地保留；`plugins_state.json` 记 `packs_ext_uninstalled`，严格预检据此不把它当成缺包）、`POST /api/plugin-admin/restore {name: "ext:<回收站项>"}`（回退到升级前的旧版 / 装回卸载的；现在的版本先进回收站，所以还能再换回来）、`POST /api/plugin-admin/purge {name: "ext:<回收站项>"}`。这三条 2026-12-04 起都加了同源校验。回收站最多 20 项。
- 审计：每次上传、安装、升级、取消、卸载、回退、彻底删除写一行 `data/packs_ext.log`（时间、`user`、做了什么）。Agent 操作记录（`wbcore/journal.py`）只记 Agent / 联动规则的可撤销写操作，扩展包只有用户能装，所以不进那里。

### 21.7 备份

`packs_ext/` 整个归「插件」类（含 `_bundles/` 安装记录，`__pycache__` 不收）；`data/packs_ext_trash/`、`data/packs_ext_tmp/` 永远不收。扩展包 manifest 的 `backup` 声明（§16，比如示例扩展包的 `ext_demo.json`）在**备份包里带着扩展包时**也认——换新机器、扩展包还没装时直接恢复，这些数据照样恢复。恢复后：没加载过的扩展包当场加载，加载过且代码变了的结果里 `restart: true` + 提示「扩展包 X 的代码换了，重启服务后生效」。恢复一个**没有 `packs_ext/` 的旧备份**的插件类时，本机装好的扩展包原样留着（不当成「备份里没有就移走」）。

### 21.8 写一个扩展包（照 `docs/examples/ext-demo/`）

1. 把 `docs/examples/ext-demo/` 复制一份（放在你自己的仓库里，不用放进本仓库），改 `bundle.json` 的 `name` / `title` / `version` / `desc` / `packs` / `shared`。
2. 每个包一个目录，照内置包写：`manifest.json`（`id` = 目录名、`api_version: 1`、`name`、`version`、`order`、`desc`、`provides`，有数据要备份就写 `backup`）+ `pack.py` 的 `register(r)`（§0.2）。按 §18 默认登记一张首页卡片（`r.home("card", data=…)`，不写 HTML）。几个包共用的代码放成顶层共享模块，在 `shared` 里列出来，用 `from packs.<名> import …`。示例里：`r.nav` 侧栏入口、`r.page` 页面、`r.home("card")` 首页卡片、`r.get` 只读接口、`r.capability` 能力，共享模块 `ext_demo_common.py` 读状态根的 `ext_demo.json`。
3. 数据路径照内置包：相对状态根（`wbcore.config.state_path(...)`），`backup` 声明照 §16；密钥用 `r.api_key`（文件在状态根）。
4. 打包：`python3 <你的目录>/build.py` → `dist/<名>-<版本>.zip`；先自查 `python3 -c "from wbcore.plugins import packs_ext as p; p.validate_zip(open('x.zip','rb').read())"`（在本仓库根目录执行）。
5. 安装：插件页「安装扩展包」→ 选 zip →「上传并检查」→ 看预览（新装 / 升级、共享文件、文件清单）→ 勾「我知道这是完整权限的代码」→「安装」。命令行部署也可以 `build.py --install <状态根>/packs_ext`（容器部署之后 `chown -R 10001:10001` 再重启）。
6. 测试：照 `tests/__init__.py` 的 `install_ext_demo()` / `ext_demo_zip()` 把它装进临时扩展包目录（`WB_PACKS_EXT` 指过去再 `import wbcore`，或者用 `tests.test_packs.Server` 把它装进副本的 `packs_ext/`），完整例子见 `tests/test_packs_ext.py`。
7. 升级：改代码、提高 `version` 重新打包上传即可（旧版进扩展包回收站，可回退）；已经加载过的包升级后要重启服务才用上新代码（§21.3）。

## 22. 「今天 / 现在」：以用户设备时区为准（2026-12-06）

用户要求「今天 / 现在」跟手机 / 电脑的系统时间走，不再固定北京。浏览器把设备时区报给服务器（`POST /api/device-tz`，WBC 自动做），服务端按**最近一次上报**的设备时区算。

**页面（页面插件、第一方包前端）**：直接用浏览器本地时间——`WBC.ymd()` / `WBC.hm()` / `new Date()`，不要拿服务器给的日期当「今天」。

**第一方包 / 扩展包（主进程 Python）**：

```python
from wbcore.util import user_today, user_now, user_date, user_tzinfo, user_tz_label, user_tz_display
user_today()      # "2026-12-05"：用户设备时区的今天
user_now()        # naive datetime（和旧 bj_now() 一样不带 tzinfo，可直接替换）
user_date()       # date 对象
user_tzinfo()     # tzinfo：datetime.fromtimestamp(ts, user_tzinfo()) 把时间戳转成用户的墙上时间
user_ts(naive)    # 用户时区的墙上时间 → 时间戳
user_tz_label()   # "America/Phoenix" / "UTC+14:00" / 没上报 = 默认时区名（给 Agent 看）
user_tz_display() # 消息正文里写：北京写「北京时间」，其余同 label
```

- 退回：IANA 名解析不了（Python 3.9 缺 tzdata、名字不认识）→ 用上报的分钟偏移；没上报 / 无效 → 默认时区 `default_tz_name()`：部署时的 `TZ` 环境变量（`compose.yaml` / `.env` 的 `TZ`，须是 IANA 名），没设或认不得 → Asia/Shanghai（UTC+8）。偏移只认 -14h~+14h。
- `bj_today()` / `bj_now()` **保留、仍是固定北京时间**，给本来就该按北京算的东西用（比如按北京时间结算的外部数据）；新代码凡是「用户的今天」都用 `user_*`。
- 多设备不同时区：以最近一次上报（值有变化才算）为准。例外（UTC 防护）：Firefox 防指纹 / Tor 浏览器会把时区报成 UTC，这种 UTC 类上报（`UTC`、`Etc/UTC`、`Etc/GMT`、`GMT`、`Universal`、`Zulu` 等，或没名字且偏移 0）不会覆盖已存的非 UTC 时区（接口回 `ignored: "utc_guard"`）；所以用户的「今天」不会因为某个开了防指纹的浏览器突然变成 UTC。
- 能力返回里带「今天」的（`calendar.list`、`calendar.almanac`、`todos.list`）多一个 `timezone`，Agent 据此理解日期。

**用户插件（子进程）**：子进程的 `TZ` 环境变量 = 用户设备时区（没上报时照旧：服务进程的 `TZ`，没有就 Asia/Shanghai），所以 `time.strftime("%Y-%m-%d")`、`datetime.now()` 就是用户的「今天 / 现在」；manifest `schedule`（cron）也按用户设备时区匹配。
