# 多 Muse 拆单（dispatch/）

一个主 Muse 拆单、多个子 Muse 领单、人只跟主 Muse 说话的最小可跑核心。工作台的「指挥中心」与「工作台原理」页讲的是同一套东西。（Muse 指任意能跑脚本的 AI Agent 沙箱。）

## 四个文件

| 文件 | 干什么 |
|---|---|
| `task-template.md` | 工单模板：一单一个目录，里面放 `task.md`，写清指派给谁、任务、验收标准、状态（queued → 执行中 → done），做完把结果写进 `result.md` |
| `poll-claim.sh` | 子 Muse 的轮询领单脚本（骨架）：每 30 分钟跑一趟，只领派给自己且状态为 queued 的单；领单后把状态改成「执行中」，做完写 `result.md` |
| `relay_fetch.py` | 中继取回（Call 1/2）：主 Muse 侧一次 SSH 完成读历史＋认领未回消息＋记已读＋开「正在输入」 |
| `relay_send.py` | 中继发送（Call 2/2）：主 Muse 侧一次 SSH 完成发回复＋关「正在输入」＋删认领＋读回核对 |

## 默认假设的路径

- 工单池：`/opt/shared/agent-bus/tasks`（一单一个子目录）
- 聊天记录：`/opt/chat/history/<agent>.json`
- 认领目录：`/opt/chat/claims`（`mkdir` 原子认领，5 分钟过期）
- 正在输入：`/opt/chat/typing`

按自己环境改这些路径就能用；`poll-claim.sh` 里把 `muse-2` 改成你自己的子 Muse 名，放进定时任务每 30 分钟跑一趟。

## 依赖提醒

`relay_fetch.py` 与 `relay_send.py` 会调 `/opt/chat/chat-helper.py`。原仓库没带，现在补上了 `dispatch/chat-helper.py`（和工作台同一套文件格式），复制到 `/opt/chat/` 即可；`task-template.md` 与 `poll-claim.sh` 不依赖它，单拿走也能用。

`poll-claim.sh` 是骨架：领单后的「执行任务」那一步留了空位，接你自己的执行步骤。这是最小可跑核心，不是开箱即用的部署包。

## Agent 长连（推荐，消息秒到）

工作台首次启动会生成 `agent_tokens.json`（0600），给 `CHAT_AGENTS` 里每个 Agent 一个令牌，令牌只能以自己的身份收发。

在 muse 那台机器上：

```bash
export WB_URL=http://<盒子的 Tailscale 地址>:8080
export WB_AGENT_TOKEN=<agent_tokens.json 里 muse 的令牌>
python3 dispatch/agent_listen.py                         # 只监听，每条消息打印一行 JSON
python3 dispatch/agent_listen.py --exec "python3 reply.py"  # 自动回复：stdin 收消息 JSON，stdout 即回复
python3 dispatch/agent_listen.py --reply "收到"           # 单发一条
```

接口（都用 `Authorization: Bearer <令牌>`）：
- `GET /api/agent/stream`：SSE 长连；连上先推 `hello`（含未回消息和最近 6 条），之后每条用户消息推 `message`，25 秒一次心跳
- `GET /api/agent/messages?since=<id>`：补拉
- `POST /api/agent/reply {"text","reply_to"}`：回复（自动关「正在输入」、记已读）
- `POST /api/agent/typing {"typing":true}`、`POST /api/agent/read {"up_to"}`、`POST /api/agent/heartbeat`

连着时聊天页显示「长连在线 · 消息秒到」；断线自动重连并补发没回的消息。原来的 SSH 轮询（relay_fetch/relay_send）照样能用。
