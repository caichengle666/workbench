# 容器部署与 ARM/AMD64 镜像

工作台兼容 Python 3.9 及以上；容器基线使用 Python 3.10。应用只有 Python 标准库依赖，镜像构建不安装第三方包。

## 快速启动

在仓库根目录创建私有环境文件并填写初始口令：

```sh
cp .env.example .env
# 编辑 .env，设置 WB_PASSWORD；保护此文件
chmod 600 .env
docker compose up -d --build
```

服务默认仅映射到宿主机 `127.0.0.1:18080`，可由同机反向代理接入；不要直接把应用端口公开到公网。首次启动时口令用于生成状态目录中的 `auth.json`，之后登录口令以该文件为准。改口令后该环境变量不会覆盖已有认证文件。

## 以普通用户运行（uid/gid 10001）

镜像以固定的普通用户 `uid=10001 gid=10001` 运行（Dockerfile 里是 `USER 10001:10001`，不是 root）。为了让 Dockerfile 保持没有 `RUN` 步骤（ARM 主机构建 amd64 镜像不需要 QEMU），镜像里没有用 `useradd` 建用户名，只用数字 uid/gid；`HOME` 设为 `/data`。代码 `/app` 归 root，对运行用户只读；所有运行数据只写挂载的 `/data`（宿主机 `state/`）。

**已有部署第一次升级到这个版本前，必须在宿主机 compose 目录执行一次：**

```sh
docker compose down            # 先停旧容器
chown -R 10001:10001 state/    # 旧版本以 root 运行，state/ 里的文件都归 root
docker compose up -d --build
```

新部署在第一次启动前也要先建好目录并改属主（不然 Docker 会以 root 身份自动建 `state/`，容器写不进去）：

```sh
mkdir -p state && chown 10001:10001 state
```

程序启动时会检查状态目录：目录不可写，或者 `auth.json` 存在但读不了，会直接退出（退出码 78），日志里写明是哪个路径、当前进程的 uid/gid，并提示执行上面这条 `chown`；不会静默失败，也不会因为读不到 `auth.json` 就悄悄换成默认口令。已有的子目录（`chat/`、`data/`、`plugins/` 等）或令牌/会话文件不可写时，照常启动但在日志里给出同样的提示。用 `docker compose logs workbench` 查看。

Agent 头像 `avatar-<编号>.png`（及 `.mp4`）先从状态目录 `/data` 读，没有再读代码目录 `/app`。容器里 `/app` 只读，要换头像就放进宿主机 `state/`（属主同样是 10001）。改 Agent 编号时，状态目录里的头像会跟着改名；只在 `/app` 里有的头像会复制一份到状态目录用新编号命名。

## 宿主机持久化数据

Compose 将宿主机仓库旁的 `./state/` 挂到容器 `/data`，`WB_STATE_DIR=/data` 让认证/会话、Agent 令牌、`workbench.json`、密钥、聊天与附件、Agent 状态、插件状态和用户插件、思维导图、随手记、待办、工作记录及缓存等都落在这个目录。自定义插件的已安装代码位于 `/data/plugins/`，启用状态和插件设置/数据位于 `/data/data/`，Agent 编写中的草稿位于 `/data/plugins_draft/`；以上路径都随宿主机 `state/` 持久化。第一方插件包代码则由镜像中的 `/app/packs/` 提供，更新镜像时随源码更新，不放进状态卷。在插件页「安装扩展包」装的扩展包（2026-12-04，见 `docs/PLUGIN_DEV.md` §21）不在镜像里，装在 `/data/packs_ext/`，随状态卷持久化、进备份；命令行安装（`build.py --install`）后记得 `chown -R 10001:10001 state/packs_ext`。更新或重建镜像不会覆盖 `state/`；不要把它提交到 Git，也不要在没有备份的情况下删除它。

不设置 `WB_STATE_DIR` 时，程序保持原有行为，继续把运行数据放在代码仓库根目录。容器把代码保留在 `/app`，不会用持久化卷覆盖代码目录。

### API 路由与第三方凭据

容器化只调整运行数据路径，`/api/...` 路由、请求格式和第三方 API 调用逻辑与裸机部署相同。通过系统设置填写的实例数据、QWeather 配置、Navidrome 配置及插件密钥保存在挂载的 `state/`（例如 `workbench.json`、`qweather_key`、`qweather_host`、`navidrome.json`、`data/` 下插件配置）；需要时可备份整个 `state/` 目录。

若要用环境变量提供配置或插件密钥，Compose 会通过 `env_file` 在**运行时**加载宿主机 `.env` 中显式设置的变量（如 `WB_PUBLIC_URL`、`WB_NOTIFY_AGENT`、插件包登记的密钥变量）。`.env` 不进入 Docker build context（由 `.dockerignore` 排除），也不传入任何构建参数；镜像中不包含真实 URL、API key 或模型凭据。未在 `.env` 中设置的可选变量保持未设置，因此不会意外覆盖工作台设置页的值。请将 `.env` 留在宿主机并设为 `chmod 600`。环境变量会显示给有 Docker 管理权限的主机管理员；如不需要环境覆盖，优先在设置页保存到 `state/`，并只备份受保护的状态目录。

`WB_CHAT_DIR` 与 `WB_BUS_DIR` 默认位于 `/data/chat`、`/data/agent-bus`。若自定义它们，路径应仍在 `/data` 下，或另行声明对应宿主机挂载；不要指向容器临时层。

### 从现有裸机目录迁移

需要从裸机部署迁移时，先停止旧服务并备份，再把旧工作台根目录中的运行态**复制**到一个空的 `state/` 目录；不要在服务仍写入时复制，也不要用空状态目录覆盖既有数据。特别是，旧的 `plugins/` 是用户安装的插件代码，必须复制到 `state/plugins/`；旧的 `data/` 包含插件启用状态、设置/数据、草稿任务、试跑数据、版本备份和回收站，应整体复制到 `state/data/`；若有顶层 `plugins_draft/`，也复制到 `state/plugins_draft/`：

```sh
mkdir -p state
for p in auth.json sessions.json notes.json notes.lock weather.json daily_bg.json cache \
  qweather_key qweather_host agent_tokens.json notify.json \
  navidrome.json public_url.txt work_records.json work_records.lock todos.json todos.lock \
  bg_archive data workbench.json plugins plugins_draft chat agent-bus; do
  [ ! -e "$p" ] || cp -a "$p" state/
done
```

复制完成后执行一次 `chown -R 10001:10001 state/`（容器以 uid/gid 10001 运行，见上文），再启动 Compose。实例配置 `workbench.json`、插件包启用状态、Agent 令牌及聊天数据都会沿用复制过来的内容；原目录保留作回退备份。若 `/data` 中的状态不完整，不要以重建容器替代数据恢复。

## 构建并导出两种架构（可选）

在有最新源码的仓库目录、Docker/buildx 可用时，可分别导出 Docker 镜像归档（不推送到镜像注册表）：

为支持插件 Agent 读取开发指南，Docker 构建上下文会保留全部 `docs/PLUGIN_*.md`（目前只有 `PLUGIN_DEV.md`，`.dockerignore` 里是 `!docs/PLUGIN_*.md`）；其余 `docs/` 内容仍排除在镜像之外。

```sh
docker buildx build --platform linux/arm64 \
  --tag workbench:arm64 --load .
docker save --output /root/workbench-arm64.tar workbench:arm64
docker image rm workbench:arm64

docker buildx build --platform linux/amd64 \
  --tag workbench:amd64 --load .
docker save --output /root/workbench-amd64.tar workbench:amd64
docker image rm workbench:amd64
```

`--load` 先把构建结果装入本地 Docker 镜像存储，`docker save` 再生成可搬运归档，最后删除临时镜像标签；这不会启动工作台容器。本项目当前 Dockerfile 没有 `RUN` 或其他目标架构执行步骤，在默认 builder 上 ARM64 与 AMD64 都能构建，无需 QEMU。归档是两个独立架构的 Docker images，可分别在 ARM64 与 AMD64 主机用 `docker load -i <归档>` 导入。镜像源代码通过源码仓库版本管理；归档不是源码文件，不要提交到 Git。若未来加入需要执行的架构相关构建步骤，AMD64 在 ARM 主机上的构建可能需要 QEMU/binfmt，此时应先评估构建主机的环境。

完成后可核对目标镜像归档的架构元数据；本说明和容器配置本身不启动工作台、不创建生产服务或改动主机端口/防火墙。

## 网易云兼容服务（可选，默认不需要；非官方接口，风险自负）

2026-11-30 起网易云音乐源默认「内置直连」：工作台自己请求网易云官方接口（`music.163.com`、`interface.music.163.com`，出站 https 443），**不用部署任何额外服务**。容器只需要能访问这两个域名和 `*.music.126.net`（音频、封面 CDN）。服务器在海外时，在音乐源设置里填 realIP（一个中国大陆 IP），否则多数歌曲拿不到播放地址。

下面的自建服务只在你想用「自建兼容服务」模式时才需要（比如想自己控制代理、或内置直连被网易云改协议弄坏时临时顶上）。NeteaseCloudMusicApi 原仓库已下架，现由社区维护分支 [NeteaseCloudMusicApiEnhanced/api-enhanced](https://github.com/NeteaseCloudMusicApiEnhanced/api-enhanced)（镜像 [moefurina/ncm-api](https://hub.docker.com/r/moefurina/ncm-api)）。示例（只绑本机回环）：

```shell
docker run -d --name ncm-api --restart unless-stopped -p 127.0.0.1:3000:3000 \
  -e http_proxy= -e https_proxy= -e HTTP_PROXY= -e HTTPS_PROXY= -e no_proxy= -e NO_PROXY= \
  moefurina/ncm-api:latest
```

然后在「系统设置 → 音乐源」编辑或添加网易云源，「接入方式」选「自建兼容服务」，服务地址填 `http://127.0.0.1:3000`（同一 compose 网络里可填服务名），保存后扫码登录。升级前就配好的网易云源（填过 API 地址）会继续走自建服务，想改成内置直连只要把接入方式改掉，不用重新扫码。服务器在海外时可填 realIP（中国大陆 IP）。登录 cookie 只存在 `state/data/music/netease.json`（0600）。

## 备份与恢复（2026-11-30）

系统设置页「备份与恢复」生成的备份放在状态目录的 `data/backups/`（容器里是 `/data/data/backups/`，宿主机 `state/data/backups/`），属主是运行用户 10001，文件 0600、目录 0700；生成时的临时文件、恢复时解开的暂存、上传片段也都在这个目录下（`.work-*`、`.restore-*`、`.incoming/`），**不用 `/tmp`**（Compose 里 `/tmp` 是 32MB 的 tmpfs，根文件系统只读）。所以备份要占 `/data` 所在磁盘：程序在剩余空间减去这次大小不足 512MB 时拒绝（页面提示），自动备份默认只留 7 份。备份目录本身不会被打进备份。

- 自动备份按容器的本地时区（Compose 里 `TZ` 默认 `Asia/Shanghai`）每天 03:30；容器停着错过了，下次启动后补做一次。
- 换机器：在旧机器设置页下载一个备份（要连口令、令牌一起搬就勾「包含密钥和登录信息」），新机器第一次启动、登录后在同一个地方「从备份文件恢复…」上传即可，不需要手动复制 `state/`。备份包和上面「从现有裸机目录迁移」的整目录复制是两条路；整目录复制仍然可用。
- 应用版本号写进备份的 `manifest.json`：镜像里没有 git，可在 `.env` 里设 `WB_BUILD=<提交号>`，不设就留空，不影响恢复。
- 宿主机层面的整盘备份仍建议另外做（比如定期拷走 `state/data/backups/` 或整个 `state/`）：工作台的备份和数据在同一块盘上。
