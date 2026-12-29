#!/usr/bin/env bash
# scripts/envsetup/check-local-test-env.sh — 本地测试环境体检（只读）
#
# 用途：判断这台机器现在能不能在本地跑 tts-erp 的隔离测试
#       （唯一入口 scripts/test_isolated.sh）。
#       Windows 主机不要直接跑本脚本：跑 scripts/envsetup/check-local-test-env.ps1，
#       它会在 WSL 里调用本脚本。
#
# 判定与退出码：
#   0   LOCAL_READY       可以本地跑测试
#   1   LOCAL_NOT_READY   缺依赖或配置，先跑 scripts/envsetup/install-local-test-env.sh
#   10  SKIP_USE_CI       平台不支持本地测试，直接用 GitHub Actions CI
#   2   用法错误
#
# 只读保证：不安装任何东西、不写数据库、不改配置文件、不改 .env.test。
#
# 依赖来源（复用仓库既有实现，不另造连接解析）：
#   scripts/_test_db_connections.py  连接身份校验与 URL 规范化
#   scripts/envsetup/test-runtime.sh Node 运行时发现

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO" || exit 2

usage() {
  sed -n '2,20p' "$0"
}

case "${1:-}" in
  -h | --help | help) usage; exit 0 ;;
  "") ;;
  *) echo "[local-env] 未知参数: $1" >&2; usage >&2; exit 2 ;;
esac

GREEN=$'\033[32m'; RED=$'\033[31m'; YEL=$'\033[33m'; DIM=$'\033[2m'; RST=$'\033[0m'
ok()   { echo "  ${GREEN}[OK]${RST}   $*"; }
warn() { echo "  ${YEL}[WARN]${RST} $*"; }
bad()  { echo "  ${RED}[FAIL]${RST} $*"; FAILURES=$((FAILURES + 1)); }
note() { echo "  ${DIM}       $*${RST}"; }

FAILURES=0

echo "== tts-erp 本地测试环境体检 =="
echo "   仓库: $REPO"
echo

# ---------- 0. 平台判定 ----------
echo "-- 平台"
KERNEL="$(uname -s 2>/dev/null || echo unknown)"
if [[ "$KERNEL" != "Linux" ]]; then
  echo "  ${YEL}[SKIP]${RST} 当前系统是 ${KERNEL}；本地隔离测试只在 Linux（含 WSL）上受支持"
  echo
  echo "== 结论: SKIP_USE_CI =="
  echo "   本机不做本地测试；推送分支并开 PR，用 GitHub Actions 的 lint/frontend/backend 三个 job 验证。"
  exit 10
fi
if grep -qi microsoft /proc/version 2>/dev/null; then
  ok "Linux（WSL）: $(uname -r)"
else
  ok "Linux: $(uname -r)"
fi

# ---------- 1. shell 与基础工具 ----------
echo "-- 1/8 shell 与基础工具"
if (( BASH_VERSINFO[0] >= 5 )); then
  ok "bash ${BASH_VERSION}"
else
  bad "bash 版本过低（${BASH_VERSION}）；隔离入口依赖 EPOCHREALTIME，需要 bash >= 5"
fi
for bin in flock sha1sum realpath mktemp tr awk comm git; do
  if command -v "$bin" >/dev/null 2>&1; then
    ok "$bin 已就绪 ($(command -v "$bin"))"
  else
    bad "$bin 缺失（util-linux / coreutils / git）"
  fi
done

# ---------- 2. 仓库文件系统 ----------
echo "-- 2/8 仓库文件系统"
FS_TYPE="$(stat -f -c %T "$REPO" 2>/dev/null || echo unknown)"
note "文件系统类型: $FS_TYPE"
# 隔离入口要求运行凭证目录/文件是 0600 且属主是当前用户（scripts/_test_db_connections.py）。
# Windows 盘在 WSL 下是 v9fs/drvfs，chmod 不生效（实测恒为 777），所以用行为探测而不是类型白名单。
PROBE_DIR="$(mktemp -d "$REPO/.local-env-probe.XXXXXX" 2>/dev/null || true)"
cleanup_probe() {
  case "${PROBE_DIR:-}" in
    "$REPO"/.local-env-probe.*) rm -rf -- "$PROBE_DIR" ;;
  esac
}
trap cleanup_probe EXIT
if [[ -z "$PROBE_DIR" ]]; then
  bad "无法在仓库目录创建临时目录；检查写权限"
else
  chmod 700 "$PROBE_DIR" 2>/dev/null || true
  PROBE_MODE="$(stat -c '%a' "$PROBE_DIR" 2>/dev/null || echo unknown)"
  PROBE_OWNER="$(stat -c '%u' "$PROBE_DIR" 2>/dev/null || echo unknown)"
  cleanup_probe
  trap - EXIT
  if [[ "$PROBE_MODE" == "700" && "$PROBE_OWNER" == "$(id -u)" ]]; then
    ok "权限位生效（目录 0700，属主 uid $(id -u)）"
  else
    bad "权限位不生效（chmod 700 后实际为 $PROBE_MODE，属主 uid $PROBE_OWNER）；请把仓库放在 Linux 原生路径（如 ~/tts-erp），不要用 /mnt/<盘>"
  fi
fi

# ---------- 3. 环境变量约束 ----------
echo "-- 3/8 环境变量"
AMBIENT=()
for key in PGHOST PGHOSTADDR PGPORT PGDATABASE PGUSER PGSERVICE PGSERVICEFILE \
  PGOPTIONS PGTARGETSESSIONATTRS PGLOADBALANCEHOSTS DOCKER_HOST DOCKER_CONTEXT; do
  [[ -n "${!key:-}" ]] && AMBIENT+=("$key")
done
if (( ${#AMBIENT[@]} > 0 )); then
  bad "存在会改写连接路由的环境变量: ${AMBIENT[*]}（隔离入口会拒绝运行，请先 unset）"
else
  ok "没有 PG*/DOCKER* 环境变量覆盖连接路由"
fi
if [[ -z "${PG_DOCKER:-}" ]]; then
  ok "PG_DOCKER 已置空：使用宿主机 PostgreSQL 客户端（本地推荐模式）"
else
  warn "PG_DOCKER=${PG_DOCKER:-<未设置，默认 postgres>}：本地跑测试请写成 PG_DOCKER='' bash scripts/test_isolated.sh …，否则会去连名为 postgres 的容器"
fi

# ---------- 4. Python 环境 ----------
echo "-- 4/8 Python 环境（.venv）"
PY="$REPO/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  bad ".venv/bin/python 不存在；安装脚本会用 uv 建 Python 3.13 venv"
else
  PY_VER="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo unknown)"
  if [[ "$PY_VER" == unknown ]]; then
    bad ".venv/bin/python 无法执行（可能是 Windows venv 或损坏）"
  elif (( ${PY_VER%%.*} < 3 || ( ${PY_VER%%.*} == 3 && ${PY_VER##*.} < 13 ) )); then
    bad ".venv Python $PY_VER 低于 3.13（pyproject requires-python >=3.13）"
  else
    ok "Python $PY_VER"
  fi
  for bin in alembic pytest; do
    if [[ -x "$REPO/.venv/bin/$bin" ]]; then ok ".venv/bin/$bin 已就绪"; else bad ".venv/bin/$bin 缺失"; fi
  done
  if "$PY" -c 'import psycopg, pytest, pytest_asyncio, tinycss2' 2>/dev/null; then
    ok "psycopg / pytest / pytest-asyncio / tinycss2 可导入"
  else
    bad "venv 缺测试依赖（psycopg / pytest / pytest-asyncio / tinycss2）"
  fi
fi

# ---------- 5. Node 与前端依赖 ----------
echo "-- 5/8 Node 与前端依赖"
# shellcheck source=scripts/envsetup/test-runtime.sh
. "$REPO/scripts/envsetup/test-runtime.sh" 2>/dev/null || true
if command -v node >/dev/null 2>&1; then
  if [[ -d "$REPO/frontend/node_modules/vitest" ]]; then
    if node "$REPO/frontend/scripts/check-runtime.mjs" >/dev/null 2>&1; then
      ok "node $(node --version) 满足 frontend/package.json engines"
    else
      bad "node $(node --version) 不满足 frontend/package.json engines（需要 >=22.22.2 <23）；运行 node frontend/scripts/check-runtime.mjs 看详情"
    fi
  else
    bad "frontend/node_modules 缺失；运行 npm ci --prefix frontend 或 bash scripts/envsetup/prepare-worktree.sh"
  fi
else
  bad "node 不在 PATH（隔离入口会通过 test-runtime.sh 找 ~/.local/tts-erp-test-node）"
fi
if command -v npm >/dev/null 2>&1; then
  ok "npm $(npm --version)"
else
  bad "npm 不在 PATH"
fi

# ---------- 6. PostgreSQL 客户端 ----------
echo "-- 6/8 PostgreSQL 客户端"
MISSING_PG=()
for bin in psql createdb dropdb pg_dump; do
  if command -v "$bin" >/dev/null 2>&1; then
    ok "$bin 已就绪 ($(command -v "$bin"))"
  else
    MISSING_PG+=("$bin")
  fi
done
if (( ${#MISSING_PG[@]} > 0 )); then
  bad "缺少 PostgreSQL 客户端: ${MISSING_PG[*]}（安装脚本会装 postgresql-client-18）"
fi
if command -v pg_dump >/dev/null 2>&1; then
  DUMP_MAJOR="$(pg_dump --version 2>/dev/null | awk '{print $3}' | cut -d. -f1)"
  if [[ "$DUMP_MAJOR" =~ ^[0-9]+$ ]] && (( DUMP_MAJOR >= 18 )); then
    ok "pg_dump 主版本 $DUMP_MAJOR"
  else
    bad "pg_dump 主版本 ${DUMP_MAJOR:-未知} < 18（模板刷新与 schema 指纹要求 >= 18）"
  fi
fi

# ---------- 7. .env.test ----------
echo "-- 7/8 .env.test"
BASE_URL=""
if [[ -f "$REPO/.env.test" ]]; then
  BASE_URL="$(grep -E '^TTS_ERP_DB_URL_TEST=' "$REPO/.env.test" | tail -1 | cut -d= -f2- | tr -d '"'"'"' \r')"
  if [[ -n "$BASE_URL" ]]; then
    ok ".env.test 提供 TTS_ERP_DB_URL_TEST（$(printf '%s' "$BASE_URL" | sed -E 's#://[^@/]*@#://***@#')）"
  else
    bad ".env.test 里没有 TTS_ERP_DB_URL_TEST"
  fi
else
  bad ".env.test 缺失；安装脚本会生成本地连接串（gitignored，0600）"
fi

# ---------- 8. 数据库与模板库 ----------
echo "-- 8/8 数据库与模板库"
if [[ -n "$BASE_URL" && -x "$PY" ]]; then
  TEMPLATE_DB="tts_erp_test_template"
  PROBE_DB="tts_erp_test_local_env_probe"
  if CONNECTIONS="$(TTS_ERP_DB_URL_TEST="$BASE_URL" PG_DOCKER='' \
      "$PY" -m scripts._test_db_connections derive --template-db "$TEMPLATE_DB" --run-db "$PROBE_DB" 2>&1)"; then
    mapfile -t FIELDS <<< "$CONNECTIONS"
    if (( ${#FIELDS[@]} == 6 )); then
      TEMPLATE_URL="${FIELDS[1]}"
      MAINT_URL="${FIELDS[3]}"
      PLAIN_TEMPLATE="${TEMPLATE_URL/postgresql+psycopg:\/\//postgresql://}"
      ok "连接身份校验通过（宿主模式，基线库 ${FIELDS[0]}）"
      # 口令不放进命令行：psql 的 --dbname 会出现在进程列表里，同机其它用户可读。
      # 这里把口令从 URL 里剥出来，改用 PGPASSWORD 环境变量传给 psql。
      URL_SPLIT_OUT="$("$PY" - "$MAINT_URL" "$PLAIN_TEMPLATE" <<'PY'
import sys
from urllib.parse import urlsplit, urlunsplit


def split(url: str) -> tuple[str, str]:
    u = urlsplit(url)
    netloc = u.netloc
    password = ""
    if "@" in netloc:
        userinfo, _, hostpart = netloc.rpartition("@")
        if ":" in userinfo:
            user, _, password = userinfo.partition(":")
            userinfo = user
        netloc = f"{userinfo}@{hostpart}" if userinfo else hostpart
    return urlunsplit((u.scheme, netloc, u.path, u.query, u.fragment)), password


for raw in sys.argv[1:]:
    safe, password = split(raw)
    print(safe)
    print(password)
PY
)"
      mapfile -t URL_PARTS <<< "$URL_SPLIT_OUT"
      MAINT_URL_SAFE="${URL_PARTS[0]:-$MAINT_URL}"
      PG_PASSWORD_VALUE="${URL_PARTS[1]:-}"
      TEMPLATE_URL_SAFE="${URL_PARTS[2]:-$PLAIN_TEMPLATE}"
      pg_query() {
        PGPASSWORD="$PG_PASSWORD_VALUE" psql --no-psqlrc --tuples-only --no-align --quiet \
          --command "$1" "$2" 2>/dev/null | tr -d ' \r'
      }
      # 服务刚启动、还在崩溃恢复时 psql 会短暂报 "the database system is starting up"；
      # 重试几次再判定，避免把瞬时状态误报成连不上。
      PG_UP=0
      for attempt in 1 2 3 4 5 6; do
        if pg_query 'SELECT 1' "$MAINT_URL_SAFE" >/dev/null 2>&1; then
          PG_UP=1
          break
        fi
        (( attempt == 6 )) || sleep 5
      done
      if (( PG_UP == 1 )); then
        ok "PostgreSQL 服务可达"
        HAS_VECTOR="$(pg_query "SELECT 1 FROM pg_available_extensions WHERE name='vector'" "$MAINT_URL_SAFE")"
        if [[ "$HAS_VECTOR" == "1" ]]; then
          ok "pgvector 扩展可用"
        else
          bad "pgvector 不可用；安装 postgresql-18-pgvector 后重试"
        fi
        CAN_CREATE="$(pg_query 'SELECT rolcreatedb FROM pg_roles WHERE rolname = current_user' "$MAINT_URL_SAFE")"
        if [[ "$CAN_CREATE" == "t" ]]; then
          ok "当前角色有 CREATEDB 权限（隔离入口要克隆/删除临时库）"
        else
          bad "当前角色没有 CREATEDB 权限；隔离入口无法创建临时库"
        fi
        HAS_TEMPLATE="$(pg_query "SELECT 1 FROM pg_database WHERE datname = '$TEMPLATE_DB'" "$MAINT_URL_SAFE")"
        if [[ "$HAS_TEMPLATE" == "1" ]]; then
          ok "模板库 $TEMPLATE_DB 存在"
          TEMPLATE_REV="$(pg_query 'SELECT version_num FROM alembic_version LIMIT 1' "$TEMPLATE_URL_SAFE")"
          CODE_HEAD=""
          if [[ -x "$REPO/.venv/bin/alembic" ]]; then
            CODE_HEAD="$("$REPO/.venv/bin/alembic" heads 2>/dev/null | awk -F'[ (]' '/\(head\)/{print $1; exit}')"
          fi
          if [[ -z "$CODE_HEAD" ]]; then
            warn "无法读取当前 checkout 的 alembic head，跳过模板新鲜度比对"
          elif [[ "$TEMPLATE_REV" == "$CODE_HEAD" ]]; then
            ok "模板库 revision 与代码 head 一致（$CODE_HEAD）"
          else
            bad "模板库 revision（${TEMPLATE_REV:-空}）落后于代码 head（$CODE_HEAD）；运行 PG_DOCKER='' bash scripts/test_isolated.sh --refresh-template fast <小范围选择>"
          fi
        else
          bad "模板库 $TEMPLATE_DB 不存在；安装脚本会用 alembic/base_schema.sql 重建（不需要生产库）"
        fi
      else
        bad "连不上 PostgreSQL 服务（按 .env.test 的连接串）；确认服务已启动、端口与账号密码正确"
      fi
    else
      bad "连接身份输出不符合预期: $CONNECTIONS"
    fi
  else
    bad "连接身份校验失败: $CONNECTIONS"
  fi
else
  note "缺少 .env.test 或 .venv，跳过数据库检查"
fi

# ---------- 结论 ----------
echo
if (( FAILURES == 0 )); then
  echo "== 结论: LOCAL_READY =="
  echo "   本地跑测试（注意 PG_DOCKER 置空走宿主机客户端）："
  echo "     PG_DOCKER='' bash scripts/test_isolated.sh fast"
  echo "     PG_DOCKER='' bash scripts/test_isolated.sh fast tests/accounts/test_passwords.py"
  echo "   交付门禁仍然是 GitHub Actions 的 lint / frontend / backend 三个 job。"
  exit 0
fi

echo "== 结论: LOCAL_NOT_READY（$FAILURES 项未通过）=="
echo "   修复：bash scripts/envsetup/install-local-test-env.sh"
echo "   或者不开本地环境：推送分支开 PR，用 GitHub Actions CI 验证。"
exit 1
