#!/usr/bin/env bash
# scripts/envsetup/install-local-test-env.sh — 本地测试环境安装（缺什么装什么，幂等）
#
# 目标：让 scripts/envsetup/check-local-test-env.sh 判定 LOCAL_READY，即本机可以跑
#       scripts/test_isolated.sh。Windows 主机请跑同目录的 install-local-test-env.ps1
#       （它负责 WSL 与 Linux 侧仓库，然后调用本脚本）。
#
# 用法：
#   bash scripts/envsetup/install-local-test-env.sh                 # 交互式
#   bash scripts/envsetup/install-local-test-env.sh --yes           # 免交互（仍需要可用的 sudo）
#   bash scripts/envsetup/install-local-test-env.sh --dry-run       # 只打印将要执行的命令
#   bash scripts/envsetup/install-local-test-env.sh --skip-apt      # 不碰系统包（已装好时用）
#   bash scripts/envsetup/install-local-test-env.sh --skip-template # 不重建模板库、不跑冒烟
#   bash scripts/envsetup/install-local-test-env.sh -h
#
# 会做什么（全部幂等，已满足就跳过）：
#   1 系统包     ca-certificates / curl / gnupg + PostgreSQL 18（PGDG 官方 apt 源）
#   2 数据库     确保 18 集群存在并在线、postgres 角色可密码登录 TCP
#   3 Python     uv + Python 3.13 venv + 项目与测试依赖（与 CI 同一套命令）
#   4 Node       官方 tarball，装到 ~/.local/tts-erp-test-node（test-runtime.sh 约定路径）
#   5 连接串     .env.test（gitignored，0600），指向本机测试库
#   6 前端依赖   复用 scripts/envsetup/prepare-worktree.sh（npm ci + 运行时校验）
#   7 模板库     复用官方隔离入口 --refresh-template，从 alembic/base_schema.sql 重建
#
# 安全约束（AGENTS.md §3）：
#   * 只装本地测试所需的工具和依赖；不对任何数据库执行 DELETE/TRUNCATE/DROP。
#   * 模板库重建由 scripts/test_isolated.sh 拥有，本脚本不直接建库或跑迁移。
#   * .env.test 只写测试形库名（含 "test"），绝不写 tts_erp / tts_erp_prod。
#   * 需要 root 的步骤单独列出；没有免密 sudo 时打印确切命令并以退出码 1 结束，
#     脚本不自行提权。
#
# 上游来源与许可（AGENTS.md §6.2）：
#   PostgreSQL PGDG apt  https://apt.postgresql.org            （PostgreSQL License）
#   uv                   https://github.com/astral-sh/uv       （Apache-2.0）
#   Node.js 发行包       https://nodejs.org/dist/latest-v22.x/ （MIT）

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO" || exit 2

DRY_RUN=0
YES=0
SKIP_APT=0
SKIP_TEMPLATE=0
PG_MAJOR=18
PG_USER="postgres"
PG_PASSWORD="postgres"   # 仅本机测试库账号，与 CI 的 postgres:postgres 一致；只用于本机测试库，不用于任何生产库
TEMPLATE_DB="tts_erp_test_template"
SMOKE_SELECTION="tests/accounts/test_passwords.py"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    -y | --yes) YES=1; shift ;;
    --skip-apt) SKIP_APT=1; shift ;;
    --skip-template) SKIP_TEMPLATE=1; shift ;;
    -h | --help | help) sed -n '2,32p' "$0"; exit 0 ;;
    *) echo "[local-env] 未知参数: $1" >&2; exit 2 ;;
  esac
done

GREEN=$'\033[32m'; RED=$'\033[31m'; YEL=$'\033[33m'; DIM=$'\033[2m'; RST=$'\033[0m'
ok()   { echo "  ${GREEN}[OK]${RST}   $*"; }
warn() { echo "  ${YEL}[WARN]${RST} $*" >&2; }
err()  { echo "  ${RED}[FAIL]${RST} $*" >&2; }
note() { echo "  ${DIM}       $*${RST}"; }
step() { echo; echo "-- $*"; }

run() {
  # 回显走 stderr：run/run_as_postgres 会被命令替换调用，不能污染 stdout。
  printf '  %s$ %s%s\n' "$DIM" "$*" "$RST" >&2
  (( DRY_RUN )) && return 0
  "$@"
}

run_as_postgres() {
  printf '  %s$ sudo -u postgres %s%s\n' "$DIM" "$*" "$RST" >&2
  (( DRY_RUN )) && return 0
  if [[ $EUID -eq 0 ]]; then
    runuser -u postgres -- "$@"
  else
    sudo -u postgres "$@"
  fi
}

# 网络：WSL 常见「DNS 只给 AAAA 但本机没有 IPv6 通路」，默认路径超时后用 IPv4 重试。
net_curl() {
  if curl -fsSL --connect-timeout 20 --max-time 300 "$@"; then
    return 0
  fi
  warn "默认网络路径失败，改用 IPv4 重试"
  curl -4 -fsSL --connect-timeout 20 --max-time 300 "$@"
}

apt_update() {
  printf '  %s$ %s apt-get update%s\n' "$DIM" "$SUDO" "$RST"
  (( DRY_RUN )) && return 0
  if $SUDO apt-get update -qq; then return 0; fi
  warn "apt-get update 失败，改用 ForceIPv4 重试"
  $SUDO apt-get -o Acquire::ForceIPv4=true update -qq
}

apt_install() {
  printf '  %s$ %s apt-get install %s%s\n' "$DIM" "$SUDO" "$*" "$RST"
  (( DRY_RUN )) && return 0
  if $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$@"; then
    return 0
  fi
  warn "apt-get install 失败，改用 ForceIPv4 重试"
  $SUDO env DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::ForceIPv4=true install -y --no-install-recommends "$@"
}

echo "== tts-erp 本地测试环境安装 =="
echo "   仓库: $REPO"
MODE="实际执行"
(( DRY_RUN )) && MODE="dry-run"
echo "   模式: $MODE"

# ---------- root 运行 + 仓库属于普通用户 ----------
# 用 root 跑（例如 wsl -u root）而仓库属于普通用户时，git 会拒绝操作（dubious ownership），
# 第 6 步 prepare-worktree.sh 会在第一行 git rev-parse 就失败。这里只给本进程加
# safe.directory，不写任何全局 git 配置。
REPO_OWNER_UID="$(stat -c '%u' "$REPO" 2>/dev/null || echo '')"
if [[ $EUID -eq 0 && -n "$REPO_OWNER_UID" && "$REPO_OWNER_UID" != "0" ]]; then
  if [[ -z "${GIT_CONFIG_COUNT:-}" ]]; then
    export GIT_CONFIG_COUNT=1
    export GIT_CONFIG_KEY_0=safe.directory
    export GIT_CONFIG_VALUE_0="$REPO"
  fi
  warn "以 root 运行，但仓库属于 uid $REPO_OWNER_UID：已为本进程临时加 git safe.directory"
  note "本脚本新建的文件会属于 root；跑完后请改回属主："
  note "  sudo chown -R $(stat -c '%U:%G' "$REPO" 2>/dev/null || echo USER:USER) $REPO"
fi

# ---------- 0. 平台判定 ----------
KERNEL="$(uname -s 2>/dev/null || echo unknown)"
if [[ "$KERNEL" != "Linux" ]]; then
  echo
  echo "  ${YEL}[SKIP]${RST} 当前系统是 $KERNEL；本地隔离测试只在 Linux（含 WSL）上受支持。"
  echo "== 结论: SKIP_USE_CI =="
  echo "   不安装任何东西；推送分支并开 PR，用 GitHub Actions 的 lint/frontend/backend 三个 job 验证。"
  exit 10
fi

# ---------- sudo 可用性 ----------
SUDO=""
NEED_ROOT=0
if [[ $EUID -ne 0 ]]; then
  if command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
    SUDO="sudo"
  else
    NEED_ROOT=1
  fi
fi

# ---------- 1. 系统包 ----------
step "1/7 系统包与 PostgreSQL $PG_MAJOR"
APT_PACKAGES=()
for pkg in ca-certificates curl gnupg; do
  dpkg -s "$pkg" >/dev/null 2>&1 || APT_PACKAGES+=("$pkg")
done
SERVER_INSTALLED=0
dpkg -s "postgresql-$PG_MAJOR" >/dev/null 2>&1 && SERVER_INSTALLED=1
CLIENT_INSTALLED=0
dpkg -s "postgresql-client-$PG_MAJOR" >/dev/null 2>&1 && CLIENT_INSTALLED=1

if (( SERVER_INSTALLED && CLIENT_INSTALLED )); then
  ok "postgresql-$PG_MAJOR 与 postgresql-client-$PG_MAJOR 已安装"
elif (( SKIP_APT )); then
  err "缺少 PostgreSQL $PG_MAJOR，但指定了 --skip-apt"
  exit 1
elif (( NEED_ROOT && DRY_RUN == 0 )); then
  err "安装系统包需要 root。请先执行下面命令（或配置免密 sudo）后重跑本脚本："
  echo "      sudo apt-get update && sudo apt-get install -y ca-certificates curl gnupg"
  echo "      # 然后重跑：bash scripts/envsetup/install-local-test-env.sh"
  exit 1
else
  if (( NEED_ROOT )); then
    warn "当前没有免密 sudo；以下只是 dry-run 计划，实际执行前请先配置 sudo 或手动安装系统包"
    SUDO="sudo"
  fi
  CODENAME="$(. /etc/os-release && printf '%s' "${VERSION_CODENAME:-}")"
  if [[ -z "$CODENAME" ]]; then
    err "无法从 /etc/os-release 读取发行版代号；请手动安装 PostgreSQL $PG_MAJOR 后加 --skip-apt 重跑"
    exit 1
  fi
  if (( ${#APT_PACKAGES[@]} > 0 )); then
    apt_update || { err "apt-get update 失败；检查网络/代理后重跑"; exit 1; }
    apt_install "${APT_PACKAGES[@]}" || { err "基础依赖安装失败"; exit 1; }
  fi
  if [[ ! -f /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc ]]; then
    run $SUDO install -d /usr/share/postgresql-common/pgdg
    KEY_TMP="$(mktemp)"
    if (( DRY_RUN )); then
      note "[dry-run] 下载 PGDG 密钥并安装到 /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc"
    else
      net_curl -o "$KEY_TMP" https://www.postgresql.org/media/keys/ACCC4CF8.asc || {
        err "PGDG 仓库密钥下载失败（网络不可达）；检查网络/代理后重跑，或手动装好 PostgreSQL $PG_MAJOR 后加 --skip-apt"
        rm -f "$KEY_TMP"; exit 1; }
      $SUDO install -m 644 "$KEY_TMP" /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc
      rm -f "$KEY_TMP"
    fi
  else
    ok "PGDG 仓库密钥已存在"
  fi
  if [[ ! -f /etc/apt/sources.list.d/pgdg.sources ]]; then
    printf '  %s$ 写入 /etc/apt/sources.list.d/pgdg.sources（%s-pgdg）%s\n' "$DIM" "$CODENAME" "$RST"
    if (( DRY_RUN == 0 )); then
      $SUDO tee /etc/apt/sources.list.d/pgdg.sources >/dev/null <<EOF
Types: deb
URIs: https://apt.postgresql.org/pub/repos/apt
Suites: ${CODENAME}-pgdg
Architectures: $(dpkg --print-architecture)
Components: main
Signed-By: /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc
EOF
    fi
  else
    ok "PGDG 源已配置"
  fi
  # 源文件已存在时也要刷新包列表：否则 apt 里可能还没有 postgresql-18（实测踩过）。
  apt_update || { err "apt-get update 失败；检查网络/代理后重跑"; exit 1; }
  CANDIDATE="$(apt-cache policy "postgresql-$PG_MAJOR" 2>/dev/null | awk '/^ *Candidate:/ {print $2; exit}')"
  if (( DRY_RUN == 0 )) && [[ -z "$CANDIDATE" || "$CANDIDATE" == "(none)" ]]; then
    err "apt 里找不到 postgresql-$PG_MAJOR（候选版本为空）；检查 /etc/apt/sources.list.d/pgdg.sources 的 Suites 是否为 ${CODENAME}-pgdg"
    exit 1
  fi
  apt_install "postgresql-$PG_MAJOR" "postgresql-client-$PG_MAJOR" || {
    err "PostgreSQL $PG_MAJOR 安装失败；检查上方 apt 输出"; exit 1; }
  dpkg -s "postgresql-$PG_MAJOR" >/dev/null 2>&1 || {
    err "postgresql-$PG_MAJOR 仍未安装"; exit 1; }
  ok "postgresql-$PG_MAJOR 与 postgresql-client-$PG_MAJOR 已安装"
fi

# ---------- 2. 集群与账号 ----------
step "2/7 PostgreSQL 集群与账号"
if command -v pg_lsclusters >/dev/null 2>&1; then
  CLUSTER_LINE="$(pg_lsclusters -h 2>/dev/null | awk -v v="$PG_MAJOR" '$1==v {print $2, $4; exit}')"
  if [[ -z "$CLUSTER_LINE" ]]; then
    warn "没有 PostgreSQL $PG_MAJOR 集群，创建 main 集群"
    run $SUDO pg_createcluster "$PG_MAJOR" main
    CLUSTER_LINE="main down"
  fi
  CLUSTER_NAME="${CLUSTER_LINE%% *}"
  CLUSTER_STATE="${CLUSTER_LINE##* }"
  if [[ "$CLUSTER_STATE" != "online" ]]; then
    if systemctl is-system-running >/dev/null 2>&1; then
      run $SUDO systemctl start "postgresql@$PG_MAJOR-$CLUSTER_NAME"
    else
      run $SUDO pg_ctlcluster "$PG_MAJOR" "$CLUSTER_NAME" start
    fi
  else
    ok "集群 $PG_MAJOR/$CLUSTER_NAME 在线"
  fi
else
  warn "pg_lsclusters 不可用；假定已有可用集群"
fi

PG_PORT=""
if (( DRY_RUN == 0 )); then
  PG_PORT="$(run_as_postgres psql --no-psqlrc --tuples-only --no-align --quiet \
    --command 'SHOW port' 2>/dev/null | tr -d ' \r')"
fi
if [[ -z "$PG_PORT" ]]; then
  PG_PORT=5432
  note "未能读取端口，按 5432 处理"
fi
ok "PostgreSQL 端口: $PG_PORT"

run_as_postgres psql --no-psqlrc --quiet --command \
  "ALTER USER $PG_USER PASSWORD '$PG_PASSWORD'"

if (( DRY_RUN == 0 )); then
  if PGPASSWORD="$PG_PASSWORD" psql --no-psqlrc --tuples-only --no-align --quiet \
      --host 127.0.0.1 --port "$PG_PORT" --username "$PG_USER" --dbname postgres \
      --command 'SELECT 1' >/dev/null 2>&1; then
    ok "TCP 登录成功（127.0.0.1:$PG_PORT，用户 $PG_USER）"
  else
    err "TCP 登录失败。检查 pg_hba.conf 是否允许 127.0.0.1 的 scram-sha-256/md5 密码登录，然后重跑。"
    exit 1
  fi
fi

# ---------- 3. Python 环境 ----------
step "3/7 Python 3.13 venv（uv，与 CI 同一套命令）"
if ! command -v uv >/dev/null 2>&1; then
  warn "uv 未安装，使用官方安装脚本"
  if (( DRY_RUN )); then
    note "[dry-run] 下载 https://astral.sh/uv/install.sh 并执行"
  else
    UV_INSTALLER="$(mktemp)"
    net_curl -o "$UV_INSTALLER" https://astral.sh/uv/install.sh || {
      err "uv 安装脚本下载失败（网络不可达）"; rm -f "$UV_INSTALLER"; exit 1; }
    sh "$UV_INSTALLER"
    rm -f "$UV_INSTALLER"
  fi
  export PATH="$HOME/.local/bin:$PATH"
fi
if command -v uv >/dev/null 2>&1 || (( DRY_RUN )); then
  ok "uv 可用"
else
  err "uv 仍不可用（安装在 ~/.local/bin）；请把该目录加入 PATH 后重跑"
  exit 1
fi

VENV_PY="$REPO/.venv/bin/python"
NEED_VENV=1
if [[ -x "$VENV_PY" ]]; then
  if "$VENV_PY" -c 'import sys, psycopg, pytest, pytest_asyncio, tinycss2; raise SystemExit(0 if sys.version_info[:2] >= (3, 13) else 1)' 2>/dev/null; then
    NEED_VENV=0
    ok ".venv 已满足（Python >= 3.13 + 测试依赖）"
  fi
fi
if (( NEED_VENV )); then
  run uv python install 3.13
  run uv venv --python 3.13 "$REPO/.venv"
  run uv pip install --python "$VENV_PY" -e '.[dev]' pytest pytest-asyncio pytest-cov
fi

# ---------- 4. Node ----------
step "4/7 Node 22（frontend/package.json 要求 >=22.22.2 <23）"
NODE_HOME="$HOME/.local/tts-erp-test-node"
NODE_BIN_DIR="$NODE_HOME/node_modules/.bin"
# shellcheck source=scripts/envsetup/test-runtime.sh
. "$REPO/scripts/envsetup/test-runtime.sh" 2>/dev/null || true
NODE_OK=0
if command -v node >/dev/null 2>&1 && [[ -d "$REPO/frontend/node_modules/vitest" ]] \
  && node "$REPO/frontend/scripts/check-runtime.mjs" >/dev/null 2>&1; then
  NODE_OK=1
  ok "node $(node --version) 已满足要求"
elif command -v node >/dev/null 2>&1 \
  && node -e 'const [maj,min]=process.versions.node.split(".").map(Number);process.exit(maj===22&&min>=22?0:1)' 2>/dev/null; then
  NODE_OK=1
  ok "node $(node --version) 满足版本要求（前端依赖稍后安装）"
fi
if (( NODE_OK == 0 && DRY_RUN )); then
  note "[dry-run] 将从 https://nodejs.org/dist/latest-v22.x 解析最新 Node 22（$(uname -m)），校验 SHA256 后解压到 $NODE_HOME"
  note "[dry-run] 并把 node / npm / npx 软链到 $NODE_BIN_DIR（scripts/envsetup/test-runtime.sh 会自动加入 PATH）"
elif (( NODE_OK == 0 )); then
  case "$(uname -m)" in
    x86_64 | amd64) NODE_ARCH="linux-x64" ;;
    aarch64 | arm64) NODE_ARCH="linux-arm64" ;;
    *) err "不支持的架构 $(uname -m)；请手动安装 Node 22 后重跑"; exit 1 ;;
  esac
  DIST_BASE="https://nodejs.org/dist/latest-v22.x"
  SUMS_FILE="$(mktemp)"
  net_curl -o "$SUMS_FILE" "$DIST_BASE/SHASUMS256.txt" || {
    err "无法下载 $DIST_BASE/SHASUMS256.txt（网络不可达）；请手动安装 Node 22 后重跑"
    rm -f "$SUMS_FILE"; exit 1; }
  NODE_FILE="$(grep -E "node-v22\.[0-9]+\.[0-9]+-${NODE_ARCH}\.tar\.xz$" "$SUMS_FILE" 2>/dev/null | awk '{print $2}' | head -1)"
  NODE_SHA="$(grep -E "node-v22\.[0-9]+\.[0-9]+-${NODE_ARCH}\.tar\.xz$" "$SUMS_FILE" 2>/dev/null | awk '{print $1}' | head -1)"
  rm -f "$SUMS_FILE"
  if [[ -z "$NODE_FILE" || -z "$NODE_SHA" ]]; then
    err "无法从 $DIST_BASE 解析 Node 22 发行包；请手动安装 Node 22 后重跑"
    exit 1
  fi
  NODE_VERSION="$(printf '%s' "$NODE_FILE" | sed -E 's/^node-v([0-9]+\.[0-9]+\.[0-9]+)-.*/\1/')"
  note "将安装 Node $NODE_VERSION（$NODE_ARCH）到 $NODE_HOME"
  TARBALL="$(mktemp)"
  net_curl -o "$TARBALL" "$DIST_BASE/$NODE_FILE" || {
    err "无法下载 $DIST_BASE/$NODE_FILE（网络不可达）"; rm -f "$TARBALL"; exit 1; }
  if (( DRY_RUN == 0 )); then
    if [[ "$(sha256sum "$TARBALL" | awk '{print $1}')" != "$NODE_SHA" ]]; then
      err "Node 发行包校验失败（SHA256 不匹配）"; rm -f "$TARBALL"; exit 1
    fi
    rm -rf "$NODE_HOME/node-v${NODE_VERSION}-${NODE_ARCH}"
    mkdir -p "$NODE_HOME" "$NODE_BIN_DIR"
    tar -xJf "$TARBALL" -C "$NODE_HOME"
    for tool in node npm npx corepack; do
      if [[ -x "$NODE_HOME/node-v${NODE_VERSION}-${NODE_ARCH}/bin/$tool" ]]; then
        ln -sfn "$NODE_HOME/node-v${NODE_VERSION}-${NODE_ARCH}/bin/$tool" "$NODE_BIN_DIR/$tool"
      fi
    done
    rm -f "$TARBALL"
    export PATH="$NODE_BIN_DIR:$PATH"
    if node --version >/dev/null 2>&1; then
      ok "Node $(node --version) 已安装到 $NODE_BIN_DIR"
    else
      err "Node 安装后不可执行"; exit 1
    fi
  fi
fi

# ---------- 5. .env.test ----------
step "5/7 .env.test（gitignored，0600）"
ENV_TEST="$REPO/.env.test"
LOCAL_URL="postgresql+psycopg://${PG_USER}:${PG_PASSWORD}@127.0.0.1:${PG_PORT}/${TEMPLATE_DB}"
if [[ -f "$ENV_TEST" ]]; then
  EXISTING="$(grep -E '^TTS_ERP_DB_URL_TEST=' "$ENV_TEST" | tail -1 | cut -d= -f2- | tr -d '"'"'"' \r')"
  if [[ "$EXISTING" == "$LOCAL_URL" ]]; then
    ok ".env.test 已指向本机测试库"
  else
    warn ".env.test 已存在且与本机连接串不同，保持不改动："
    note "现有: $(printf '%s' "$EXISTING" | sed -E 's#://[^@/]*@#://***@#')"
    note "本机: $(printf '%s' "$LOCAL_URL" | sed -E 's#://[^@/]*@#://***@#')"
    note "如需改成本机，删除 .env.test 后重跑本脚本。"
  fi
else
  printf '  %s$ 写入 %s%s\n' "$DIM" "$ENV_TEST" "$RST"
  if (( DRY_RUN == 0 )); then
    cat > "$ENV_TEST" <<EOF
# 本地隔离测试连接 authority 基线（gitignored）。实际运行库由 scripts/test_isolated.sh 改写为临时 clone。
TTS_ERP_DB_URL_TEST=${LOCAL_URL}
TTS_ERP_DB_URL=${LOCAL_URL}
EOF
    chmod 600 "$ENV_TEST"
  fi
  ok ".env.test 已生成"
fi

# ---------- 6. 前端依赖 ----------
step "6/7 前端依赖（复用 scripts/envsetup/prepare-worktree.sh）"
if [[ -f "$REPO/scripts/envsetup/prepare-worktree.sh" ]]; then
  if (( DRY_RUN )); then
    note "[dry-run] 将执行: bash scripts/envsetup/prepare-worktree.sh"
  else
    bash "$REPO/scripts/envsetup/prepare-worktree.sh" || warn "prepare-worktree.sh 返回非零；前端相关测试可能不可用"
  fi
else
  warn "找不到 prepare-worktree.sh；请手动执行 npm ci --prefix frontend"
fi

# ---------- 7. 模板库与冒烟 ----------
step "7/7 模板库重建与冒烟（复用官方隔离入口）"
if (( SKIP_TEMPLATE )); then
  note "已指定 --skip-template：跳过模板库重建与冒烟"
else
  if [[ ! -f "$REPO/$SMOKE_SELECTION" ]]; then
    warn "冒烟用例 $SMOKE_SELECTION 不存在，改用 fast 全量（耗时较长）"
    SMOKE_ARGS=(fast)
  else
    SMOKE_ARGS=(fast "$SMOKE_SELECTION")
  fi
  note "命令: PG_DOCKER='' bash scripts/test_isolated.sh --refresh-template ${SMOKE_ARGS[*]}"
  if (( DRY_RUN == 0 )); then
    if PG_DOCKER='' bash "$REPO/scripts/test_isolated.sh" --refresh-template "${SMOKE_ARGS[@]}"; then
      ok "模板库已重建，冒烟通过"
    else
      err "模板库重建或冒烟失败；查看上方输出（常见原因：PG_DOCKER 未置空、端口/账号不符、Node 版本不符）"
      exit 1
    fi
  fi
fi

# ---------- 收尾体检 ----------
echo
if (( DRY_RUN )); then
  echo "dry-run 结束：以上命令均未执行。"
  exit 0
fi
bash "$REPO/scripts/envsetup/check-local-test-env.sh"
