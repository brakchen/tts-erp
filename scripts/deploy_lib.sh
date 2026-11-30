#!/usr/bin/env bash
# scripts/deploy_lib.sh — test_deploy.sh / prod_deploy.sh 的公共函数库。
# 只用于被 source，不单独执行。调用方须先设置 DL_REPO_ROOT（仓库根目录）。
#
# 生产发布入口见 docs/ops/tts-erp.md。本库同时保留历史测试部署脚本使用的函数。
#
# 安全约定：部署脚本永不执行 alembic upgrade（迁移一律人工）、不覆盖目标机
# .env/.venv/logs、不打印任何密钥。

if [ -n "${DL_LIB_LOADED:-}" ]; then
  return 0
fi
DL_LIB_LOADED=1

dl_log()  { printf '[deploy] %s\n' "$*" >&2; }
dl_warn() { printf '[deploy][警告] %s\n' "$*" >&2; }
dl_die()  { printf '[deploy][错误] %s\n' "$*" >&2; exit 1; }

# 选一个确实可用的本地 Python 解释器。Windows 上裸 python3 可能解析到
# Microsoft Store 占位（exit 49 且无输出），会让 release.json 读取静默为空。
dl_python() {
  local cand
  for cand in python3 python py; do
    if command -v "$cand" >/dev/null 2>&1 \
      && "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
      printf '%s' "$cand"
      return 0
    fi
  done
  return 1
}

# 等待 healthz 就绪（服务重启后持续探活，默认 60 秒窗口、每 10 秒一次）。
# 用法: dl_wait_healthz <origin> [超时秒数，默认 60]
dl_wait_healthz() {
  local origin="$1" timeout="${2:-60}" waited=0
  while [ "$waited" -lt "$timeout" ]; do
    if curl -fsS --max-time 5 "$origin/healthz" >/dev/null 2>&1; then
      dl_log "$origin 已就绪（等待 ${waited}s）"
      return 0
    fi
    sleep 10
    waited=$((waited + 10))
  done
  return 1
}

# 解析 ref 为完整 commit sha；失败即退出。
dl_resolve_commit() {
  local ref="$1" sha
  sha="$(git -C "$DL_REPO_ROOT" rev-parse --verify --quiet "${ref}^{commit}" || true)"
  [ -n "$sha" ] || dl_die "无法解析 git 引用：$ref"
  printf '%s' "$sha"
}

# 在临时 worktree 中检出指定 commit（保证只构建/发布已提交内容）。
# stdout 为 worktree 路径；调用方用 trap dl_cleanup EXIT 负责清理。
DL_BUILD_WORKTREE=""
dl_prepare_build_worktree() {
  local commit="$1" dir
  dir="$(mktemp -d /tmp/tts-erp-deploy-build.XXXXXX)"
  if ! git -C "$DL_REPO_ROOT" worktree add --detach "$dir" "$commit" >&2; then
    rm -rf "$dir"
    dl_die "创建临时构建 worktree 失败（commit $commit）"
  fi
  DL_BUILD_WORKTREE="$dir"
  printf '%s' "$dir"
}

dl_cleanup() {
  if [ -n "$DL_BUILD_WORKTREE" ]; then
    git -C "$DL_REPO_ROOT" worktree remove --force "$DL_BUILD_WORKTREE" >/dev/null 2>&1 || true
    DL_BUILD_WORKTREE=""
  fi
}

# 在指定 worktree 内构建前端（复用 scripts/build_frontend.sh：typecheck + vite build + 打包）。
# stdout 最后一行为 releaseId；日志走 stderr。
dl_build_frontend() {
  local dir="$1" release
  if [ ! -d "$dir/frontend/node_modules" ]; then
    dl_log "安装前端依赖（npm ci，首次较慢）…"
    npm --prefix "$dir/frontend" ci >&2 || dl_die "npm ci 失败"
  fi
  dl_log "构建前端（typecheck + vite build + package-build）…"
  bash "$dir/scripts/build_frontend.sh" >&2 || dl_die "前端构建失败"
  local pybin
  pybin="$(dl_python)" || dl_die "找不到可用的本地 Python 解释器"
  release="$("$pybin" -c 'import json,sys; print(json.load(open(sys.argv[1]))["releaseId"])' \
    "$dir/tts_erp_v2/static/frontend/release.json" 2>/dev/null || true)"
  [ -n "$release" ] || dl_die "构建产物缺少 release.json（tts_erp_v2/static/frontend/release.json）"
  dl_log "前端构建完成：$release"
  printf '%s' "$release"
}

# 把目录打成 tar 流到 stdout。排除所有本地状态与依赖目录，
# 确保 .env / .venv / logs / node_modules 永远不会被带上目标机。
dl_tar_stream() {
  local dir="$1"
  tar -C "$dir" \
    --exclude='./.git' \
    --exclude='./.env' --exclude='./.env.*' \
    --exclude='./logs' \
    --exclude='./.venv' \
    --exclude='./frontend/node_modules' \
    --exclude='./frontend/dist' \
    --exclude='./.pytest_cache' --exclude='./.ruff_cache' \
    --exclude='*.pyc' --exclude='*/__pycache__' \
    -cf - .
}

# 只读校验：健康检查 + 登录页可达 + 线上 releaseId（可选与期望值比对）。
# 用法: dl_verify <名称> <origin> [期望releaseId] [健康检查路径]
#   origin 不带 /tts 后缀，例如 http://127.0.0.1:9877 或 https://chen.daqiangplatform.com
dl_verify() {
  local name="$1" origin="$2" expect="${3:-}" health_path="${4:-/healthz}" rc=0
  local body rel status

  if body="$(curl -fsS --max-time 15 "$origin$health_path" 2>/dev/null)"; then
    dl_log "$name 健康检查通过：$origin$health_path → $body"
  else
    dl_warn "$name 健康检查失败：$origin$health_path"
    rc=1
  fi

  status="$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 \
    "$origin/tts/v2/auth/login?next=/v2/pages/dashboard" 2>/dev/null || true)"
  if [ "$status" = "200" ]; then
    dl_log "$name 登录页可达（HTTP 200）"
  else
    dl_warn "$name 登录页异常（HTTP ${status:-无法连接}）"
    rc=1
  fi

  if rel="$(curl -fsS --max-time 15 "$origin/tts/static/frontend/release.json" 2>/dev/null)"; then
    local pybin
    pybin="$(dl_python)" || dl_die "找不到可用的本地 Python 解释器"
    rel="$(printf '%s' "$rel" | "$pybin" -c 'import json,sys; print(json.load(sys.stdin).get("releaseId",""))' 2>/dev/null || true)"
    if [ -n "$expect" ]; then
      if [ "$rel" = "$expect" ]; then
        dl_log "$name 前端版本一致：$rel"
      else
        dl_warn "$name 前端版本不符：期望 $expect，实际 ${rel:-未知}"
        rc=1
      fi
    else
      dl_log "$name 当前前端版本：${rel:-未知}"
    fi
  else
    dl_warn "$name 无法读取 release.json（$origin/tts/static/frontend/release.json）"
    rc=1
  fi

  return "$rc"
}
