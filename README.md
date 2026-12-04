# 工作台（Workbench）

一个自己部署的个人 / 小团队工作台：一个网页里放日历待办、随手记、邮箱、文件快传、思维导图、音乐播放器，还能接上你自己的 AI Agent 一起干活。

- **零依赖**：只用 Python 标准库（兼容 Python 3.9+），不用 `pip install`，一条 `python3 app.py` 就能跑。
- **数据在你自己手里**：所有数据存在本机的运行数据目录里，可一键备份 / 恢复。
- **插件化**：内核只放通用功能，邮箱、文件、随手记、思维导图是可选的内置插件包，在「插件」页按需启用；也可以自己写插件，或让 Agent 帮你写。
- **手机友好**：电脑侧栏 + 手机底栏，可装成 PWA（添加到主屏幕），支持推送通知。

## 截图

![首页](docs/screenshots/home.png)

| 思维导图 | 随手记 |
| --- | --- |
| ![思维导图](docs/screenshots/mindmap.png) | ![随手记](docs/screenshots/notes.png) |

| 插件管理 | 手机 |
| --- | --- |
| ![插件](docs/screenshots/plugins.png) | <img src="docs/screenshots/home-mobile.png" width="260" alt="手机首页"> |

## 功能

**内核（一直都在）**

| 功能 | 说明 |
|---|---|
| 首页 | 时钟、天气（和风天气可选，默认免费的 open-meteo）、日历（农历 / 节气 / 节假日 / 黄历）、倒计时、快捷入口、插件与系统状态；卡片可开关、排序，多设备同步 |
| 日历待办 | 点日期新建 / 查看待办，可设到期时间和提醒（推送到手机）；插件也能把自己的日程挂到日历上 |
| 工作记录 | 按日期、客户 / 项目、分类记录，带下一步和提醒日期 |
| 音乐播放器 | 页面底部常驻播放器，切页不断；音乐源可选 Subsonic 兼容（Navidrome 等）、Jellyfin / Emby、网易云（非官方接口，风险自负）；跨设备续播 |
| Agent 聊天 | 和你自己的 AI Agent 单聊 / 群聊（SSE 实时推送、文件上传、已读、正在输入），指挥中心、值班脚本、拆单脚本 |
| Agent 能力 | Agent 通过「能力注册表」读写工作台数据（建待办、查日程、写随手记…）；能撤销的操作直接做并记在首页「Agent 最近做了什么」里，7 天内一键撤销；对外发送、删除等会弹窗等你确认 |
| 联动规则 | 「当[事件]且[条件] → 做[动作]」，比如新工作记录自动交给 Agent 整理下一步 |
| 全局搜索 | Ctrl+K / ⌘K，一个框同时搜导图、待办、工作记录、聊天和文件 |
| 备份与恢复 | 系统设置里一键下载备份、定时自动备份、换机器上传恢复 |
| 实时更新 | 数据在别处（另一台设备、Agent、联动规则）改了，开着的页面跟着变 |

**内置插件包（`packs/`，在「插件」页启用）**

| 插件 | 说明 |
|---|---|
| 邮箱 `mail` | 多账号收信（IMAP：Gmail 应用专用密码 / 用 Google 登录、QQ、163 等，以及 cloud-mail），按服务商分组；Agent 可以帮你起草，确认后才发出；附件、转发 |
| 文件快传 `files` | 设备之间传文件，跨设备剪贴板（文字 / 截图） |
| 随手记 `notes` | Markdown 博客式记录，可插入音乐 / 视频 / 代码，可生成公开分享链接；工作记录并入这里 |
| 思维导图 `mindmap` | 多张导图，可以让 Agent 帮你在某个节点下分叉想法，或把一段文字生成一张图 |

## 用 Docker 一条命令跑起来

需要 Docker 和 Docker Compose。在仓库根目录：

```sh
cp .env.example .env && sed -i 's/^WB_PASSWORD=.*/WB_PASSWORD=换成你自己的强口令/' .env && chmod 600 .env \
  && mkdir -p state && sudo chown 10001:10001 state && docker compose up -d --build
```

（也可以手动编辑 `.env` 填 `WB_PASSWORD`。容器以普通用户 uid/gid 10001 运行，所以 `state/` 目录要先改属主。）

然后打开 <http://127.0.0.1:18080> 用这个口令登录。

- 所有运行数据都在宿主机的 `./state/` 目录（容器里是 `/data`），重建镜像不会丢；备份就备份这个目录。
- 端口默认只绑定宿主机 `127.0.0.1:18080`，要从外网访问请套反向代理或隧道（如 Caddy / Nginx / Cloudflare Tunnel），**不要直接把端口暴露到公网**。
- 构建多架构镜像、从裸机迁移、权限问题等详见 [`docs/CONTAINER.md`](docs/CONTAINER.md)。

### 用预编译镜像（不用自己编译）

每次推送到 main，GitHub Actions 会自动编译 `linux/amd64` 和 `linux/arm64` 两个平台的镜像，发布到 `ghcr.io/caichengle666/workbench`（`latest` = main 最新；打 `v1.2.3` 标签会多出 `1.2.3` / `1.2` / `1`）。在仓库根目录准备好 `.env` 和 `state/` 后：

```sh
echo "WB_IMAGE=ghcr.io/caichengle666/workbench:latest" >> .env   # compose 会自动读同目录的 .env
docker compose pull
docker compose up -d --no-build
```

升级：再 `pull` 一次然后 `up -d --no-build`。

### 不用 Docker

```sh
WB_PASSWORD='你的口令' python3 app.py 18080
```

默认只监听 `127.0.0.1`；运行数据默认写在仓库目录（可用环境变量 `WB_STATE_DIR` 指到别处）。想长期运行可以装成 systemd 服务，用 `./update.sh` 一键升级（拉代码 → 预检 → 重启 → 失败自动回滚）。

## 默认口令和修改方法

- 首次启动时用环境变量 `WB_PASSWORD` 设置初始口令；**没设时默认口令是 `changeme`**，登录后会被强制先改口令。
- 之后随时在侧栏底部「修改口令」（`/change-password`）里改。改口令后所有设备会被登出。
- 口令只以 PBKDF2 哈希存在运行数据目录的 `auth.json` 里（权限 0600）。初始化之后 `WB_PASSWORD` 不再覆盖已有口令。
- 同一 IP 10 分钟内输错 5 次会被锁 10 分钟。

## 常用配置

| 在哪里 | 改什么 |
|---|---|
| 侧栏左下角「系统设置」 | 工作台名称、天气城市、和风天气密钥（可选）、快捷入口、状态监控、每早简报时间和接收的 Agent、音乐源、备份与恢复、Agent 总开关 |
| 侧栏「插件」 | 启用 / 停用内置插件包，安装扩展包，各插件的参数和密钥，手机底栏 / PC 侧栏放哪些入口，联动规则，我的插件 |
| 运行数据目录里的 `workbench.json` | 上面这些设置的原始文件（第一次启动自动生成），也可以直接改；格式错了启动会明确报错并保留原文件 |
| `wbcore/chat.py` 的 `CHAT_AGENTS` | 默认的 Agent 名单（也可以在 Agent 页里增删改） |

## 可选功能

- **和风天气**：系统设置里填密钥和 API Host；不填就用免费的 open-meteo。
- **Gmail**：应用专用密码（最简单）或「用 Google 登录」（需要 https 域名，工作台内有五步配置向导，你用自己的 Google Cloud OAuth 客户端，仓库里不带任何 client id）。详见 [`docs/MAIL_GMAIL.md`](docs/MAIL_GMAIL.md)。
- **推送通知**：手机把工作台添加到主屏幕后在设置里开启（Web Push，密钥自动生成）。
- **音乐源**：系统设置 →「音乐源」里添加。
- **接 AI Agent**：Agent 页「接入与调试」复制安装话发给你的 Agent（任何能跑 Python 脚本的 Agent 沙箱都行），它会装上 `muse-workbench/` 里的值班脚本，长连领消息、回消息；也可以用 `dispatch/agent_listen.py` 自己接。接口说明见 [`docs/DEVELOP.md`](docs/DEVELOP.md)。

## 写插件

插件分三种：随仓库发布的内置插件包（`packs/`，可信代码）；扩展包（写法和内置包一样，打成 zip 在「插件」页「安装扩展包」装到运行数据目录的 `packs_ext/`，适合只给自己部署用的整包功能，完整权限，只有用户能装）；和「我的插件」（`plugins/`，用户或 Agent 写的，manifest + 可选的 `plugin.py` 和页面）。完整的开发指南（manifest、能力、事件、首页卡片、页面 SDK、Agent 写插件的流程）在 [`docs/PLUGIN_DEV.md`](docs/PLUGIN_DEV.md)，可以直接丢给 AI 让它照着写；示例插件在 `docs/examples/visit_log/`，示例扩展包（含打包脚本）在 `docs/examples/ext-demo/`。

开发者文档（架构、接口、约定）见 [`docs/DEVELOP.md`](docs/DEVELOP.md)。

## 安全提示

- **只安装你信任的插件。** 用户插件的 `plugin.py` 和 Agent 试跑的草稿代码都在独立子进程里运行，可以被超时杀掉，但它们和工作台**跑在同一个系统用户下**：能联网，也能读写这个用户有权限的文件（包括工作台的运行数据和密钥）。静态检查只是提示，不是沙箱；系统设置里的 Agent 总开关也不提供代码隔离。这个问题目前没有根治，请不要启用来路不明的插件。
- 不要把服务端口直接暴露到公网，外网访问请经反向代理 / 隧道，并用强口令。
- 密钥（插件密钥、和风天气密钥、Agent 令牌等）都存在运行数据目录里，权限 0600；不要把运行数据目录提交到 Git（`.gitignore` 已排除）。
- 备份文件可以选择「包含密钥和登录信息」，勾选后请妥善保管备份文件。

## 测试

测试都在 `tests/` 目录（`tests/test_*.py`），只用标准库；带浏览器的测试需要 Playwright 和 Chromium（没有时自动跳过）。以下命令都在仓库根目录执行。建议每个文件单独进程跑：

```sh
for t in tests/test_*.py; do python3 -m unittest "tests.$(basename "$t" .py)"; done
```

也可以一次跑全部，或者只跑一个文件：

```sh
python3 -m unittest discover -s tests -t .
python3 -m unittest tests.test_packs
python3 tests/test_packs.py
```

## 许可证

GPL-2.0（见 [`LICENSE`](LICENSE)）。`lunar_python/` 是第三方农历 / 黄历库（6tail，MIT），`static/APlayer*` 是 APlayer（MIT），`packs/notes/static/qrcode.js` 见同目录的许可证文件，版权头均保留。

## 致谢

最初基于 [Altanyuan/xinwen-workbench](https://github.com/Altanyuan/xinwen-workbench)（GPL-2.0），现已大幅重写。
