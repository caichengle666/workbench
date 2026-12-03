#!/bin/sh
# 工作台 一键升级
# 用法：在工作台目录里跑  ./update.sh        （或 sh update.sh）
#   ./update.sh --check   只看有没有新版本，不更新
#   ./update.sh --force   本地改过代码也强制覆盖成仓库版本（运行数据不受影响）
#
# 做的事：拉取最新代码 → 语法检查 → 重启 → 检查能否打开；
#         任何一步失败都自动回到升级前的版本。
# 不会碰：口令、会话、Agent 令牌、聊天记录、价格历史、自选、随手记（都在 .gitignore 里）。
#
# 可选环境变量：
#   WB_SERVICE  systemd 服务名，默认 workbench（没装成服务也能用，会直接重启进程）
#   WB_PORT     端口；默认从正在跑的进程里读，读不到用 18080
#   WB_BRANCH   跟踪的分支，默认 main
#   WB_PYTHON   python 路径，默认 python3

set -u
cd "$(dirname "$0")" || exit 1
DIR=$(pwd)
SERVICE=${WB_SERVICE:-workbench}
BRANCH=${WB_BRANCH:-main}
PY=${WB_PYTHON:-python3}
LOG="$DIR/update.log"
MODE=${1:-}

say() { echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }
die() { say "✗ $*"; exit 1; }

command -v git >/dev/null 2>&1 || die "没装 git"
[ -d .git ] || die "$DIR 不是 git 仓库（请用 git clone 部署）"

# ---------- 找正在跑的工作台进程（cwd 是本目录、命令行含 app.py）----------
find_pid() {
  for p in /proc/[0-9]*; do
    pid=${p#/proc/}
    [ "$pid" = "$$" ] && continue
    [ -r "$p/cmdline" ] || continue
    # 只认「python… app.py 端口」这种进程：第 1 个参数是 python，第 2 个参数是本目录的 app.py
    a0=$(tr '\0' '\n' < "$p/cmdline" 2>/dev/null | sed -n 1p)
    a1=$(tr '\0' '\n' < "$p/cmdline" 2>/dev/null | sed -n 2p)
    case "${a0##*/}" in python*) ;; *) continue ;; esac
    case "$a1" in
      "$DIR/app.py") echo "$pid"; return 0 ;;
      app.py|./app.py) [ "$(readlink "$p/cwd" 2>/dev/null)" = "$DIR" ] && { echo "$pid"; return 0; } ;;
    esac
  done
  return 1
}

use_systemd() {
  command -v systemctl >/dev/null 2>&1 || return 1
  systemctl cat "$SERVICE" >/dev/null 2>&1
}

# ---------- 重启 / 检查 ----------
restart() {
  if use_systemd; then
    if [ "$(id -u)" = "0" ]; then systemctl restart "$SERVICE"; else sudo systemctl restart "$SERVICE"; fi
    return
  fi
  P=$(find_pid || true)
  if [ -n "$P" ]; then
    kill "$P" 2>/dev/null
    i=0
    while [ -d "/proc/$P" ] && [ $i -lt 20 ]; do sleep 0.5; i=$((i+1)); done
    [ -d "/proc/$P" ] && kill -9 "$P" 2>/dev/null
  fi
  nohup "$PY" "$DIR/app.py" "$PORT" >> "$DIR/app.log" 2>&1 &
}

check_up() {
  i=0
  while [ $i -lt 10 ]; do
    if command -v curl >/dev/null 2>&1; then
      code=$(curl -s -o /dev/null -w '%{http_code}' -m 5 "http://127.0.0.1:$PORT/login" 2>/dev/null)
    else
      code=$("$PY" -c "import urllib.request,sys
try: print(urllib.request.urlopen('http://127.0.0.1:$PORT/login',timeout=5).status)
except Exception as e: print(getattr(e,'code',0))" 2>/dev/null)
    fi
    [ "$code" = "200" ] && return 0
    sleep 1; i=$((i+1))
  done
  return 1
}

PID=$(find_pid || true)
if [ -n "${WB_PORT:-}" ]; then
  PORT=$WB_PORT
elif [ -n "$PID" ]; then
  PORT=$(tr '\0' '\n' < "/proc/$PID/cmdline" | sed -n 3p | grep -E '^[0-9]+$')
fi
PORT=${PORT:-18080}

# ---------- 拉取 ----------
OLD=$(git rev-parse HEAD)
say "当前版本 $(git log -1 --format='%h %s' "$OLD")"
git fetch --quiet origin "$BRANCH" || die "拉取失败（网络或权限），没有改动"
NEW=$(git rev-parse "origin/$BRANCH")

if [ "$OLD" = "$NEW" ]; then
  say "✓ 已经是最新版本，不用升级"
  exit 0
fi

say "有新版本："
git log --format='    %h %s' "$OLD..$NEW" | tee -a "$LOG"
[ "$MODE" = "--check" ] && exit 0

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  if [ "$MODE" = "--force" ]; then
    say "本地改过的代码先存进 git stash（需要可 git stash pop 找回）"
    git stash push --quiet -m "update.sh $(date +%F_%T)" || die "stash 失败"
  else
    git status --short --untracked-files=no
    die "本地改过代码，没升级。确认不要这些改动就用 ./update.sh --force"
  fi
fi

git -c advice.detachedHead=false checkout --quiet "$BRANCH" 2>/dev/null || git checkout --quiet -B "$BRANCH" "origin/$BRANCH"
git reset --quiet --hard "$NEW" || die "切换版本失败"

rollback() {
  say "↩ 回退到 $(git log -1 --format='%h' "$OLD")：$1"
  git reset --quiet --hard "$OLD"
  restart
  sleep 3
  if check_up; then say "已回到旧版本，工作台正常"; else say "旧版本也没起来，请看日志 $DIR/app.log"; fi
  exit 1
}

# ---------- 严格兼容预检（只读；失败时服务不重启）----------
PREFLIGHT_OUTPUT=$("$PY" wbcore/preflight.py --strict 2>&1)
PREFLIGHT_STATUS=$?
printf '%s\n' "$PREFLIGHT_OUTPUT" | tee -a "$LOG"
if [ "$PREFLIGHT_STATUS" -ne 0 ]; then
  git reset --quiet --hard "$OLD"
  die "严格兼容预检未通过，已恢复旧代码且服务未重启；请先处理阻塞项"
fi

# ---------- 语法检查 ----------
# app.py、同目录模块（webui.py 等）、wbcore/ 下的功能模块和 packs/ 内置插件包都要过（plugins/ 里用户插件出错只停它自己，不挡升级）；再试导入一遍 webui，缺模块/导入错也能在重启前发现
# （不在这里 import wbcore：它导入时会读写运行数据，正在跑的服务还在用；导入错误由重启后的 /login 检查兜底并自动回退）
if ! "$PY" -m py_compile app.py webui.py agentq.py $(ls wbcore/*.py wbcore/plugins/*.py packs/*.py packs/*/*.py 2>/dev/null) 2>>"$LOG" \
   || ! (cd "$DIR" && "$PY" -c "import webui" 2>>"$LOG"); then
  git reset --quiet --hard "$OLD"
  die "新版本语法检查没过，已回到 $(git log -1 --format='%h' "$OLD")，工作台没重启、照常在跑"
fi
if [ -f dispatch/agent_listen.py ]; then
  if ! "$PY" -m py_compile dispatch/agent_listen.py 2>>"$LOG"; then
    git reset --quiet --hard "$OLD"
    die "dispatch/agent_listen.py 语法检查没过，已回到 $(git log -1 --format='%h' "$OLD")，工作台没重启、照常在跑"
  fi
fi

if use_systemd; then say "重启服务 $SERVICE"; else say "重启进程（端口 $PORT）"; fi
restart
sleep 2
check_up || rollback "新版本启动后打不开"

say "✓ 升级完成：$(git log -1 --format='%h %s')"
