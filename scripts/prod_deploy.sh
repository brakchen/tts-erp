#!/usr/bin/env bash
# scripts/prod_deploy.sh — 部署生产 ERP API。Sync Worker 使用 prod_sync_deploy.sh。
#
# 部署内容：
#   1. git fetch 后在临时 worktree 按指定 commit 构建前端产物；
#   2. 新前端 release 发布到代码树之外的 /var/www/tts-erp-frontend/ 并原子
#      翻转 release.json 指针（该目录保留最近 10 个 release，旧文档引用的
#      资源在部署后仍可达；Nginx 直发此目录，见 docs/ops/tts-erp.md）；
#   3. tar 管道同步代码与前端产物到生产机:/opt/tts-erp（代码目录 tts_erp_v2
#      原子替换，保留 tts_erp_v2.prev 作回滚副本；.env / .venv / logs 永不在包内）；
#   4. systemctl restart tts-erp.service（系统级服务）；
#   5. 本机+公网只读校验：healthz / 登录页 / releaseId；
#   6. 校验通过后裁剪旧前端 release（保留最近 10 个与活动版本）。
#
# 用法：
#   bash scripts/prod_deploy.sh [选项] [ref]
#     ref           要部署的 git 引用，默认 origin/master（部署前自动 fetch）
#     --yes         跳过交互确认（默认需逐字输入 85.189.59.112）
#     --dry-run     只打印计划，不做任何改动
#     --verify-only 只做部署后的只读校验（生产机本机 + 公网）
#     --sync-deps   pyproject 变化时在生产机执行 pip install -e .（默认只警告）
#     -h, --help    显示帮助
#
# 边界：正向部署（目标 commit 为当前部署的后代）且 alembic/versions 有
# 变化时，在重启服务前自动执行 alembic upgrade head（生产机 .env 提供
# TTS_ERP_DB_URL，置 ALLOW_PROD_DESTRUCTIVE=1）；迁移失败即中止且不重启。
# 回滚部署（旧 SHA）与无迁移变化时不跑迁移；不做 downgrade。
# 不覆盖生产机的 .env / .venv / logs；不在输出中打印任何密钥。
set -euo pipefail

DL_REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/deploy_lib.sh
. "$DL_REPO_ROOT/scripts/deploy_lib.sh"

PROD_HOST="${TTS_ERP_PROD_HOST:-tts-erp-prod}"
PROD_DIR="${TTS_ERP_PROD_DIR:-/opt/tts-erp}"
PUBLIC_ORIGIN="${TTS_ERP_PROD_PUBLIC_ORIGIN:-https://chen.daqiangplatform.com}"
# 前端 release 资源目录独立于代码树：发布只增不删（保留窗口内），旧文档引用的
# 资源在代码目录替换与服务重启后仍然可达。Nginx 直发该目录，见 docs/ops/tts-erp.md。
FRONTEND_RELEASES_DIR="${TTS_ERP_PROD_FRONTEND_RELEASES_DIR:-/var/www/tts-erp-frontend}"
FRONTEND_KEEP=10
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=15)
CONFIRM_WORD="85.189.59.112"

REF="origin/master"
DRY_RUN=0
VERIFY_ONLY=0
SYNC_DEPS=0
ASSUME_YES=0

usage() { sed -n '2,30p' "$0"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --yes) ASSUME_YES=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --verify-only) VERIFY_ONLY=1 ;;
    --sync-deps) SYNC_DEPS=1 ;;
    -h|--help) usage; exit 0 ;;
    -*) dl_die "未知选项：$1（-h 查看帮助）" ;;
    *) [ "$REF" = "origin/master" ] || dl_die "只能指定一个 ref"; REF="$1" ;;
  esac
  shift
done

# 把新前端 release 发布到代码树之外的资源目录并原子翻转 release.json 指针。
# 先于代码替换执行：新资源先就位，旧代码仍读本机包内目录（生产 .env 的
# TTS_ERP_FRONTEND_DIR 重启后才生效），任何中止都不会让线上无资源可用。
publish_frontend_release() {  # $1=worktree $2=releaseId
  local wt="$1" release="$2"
  [[ "$release" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || dl_die "非法 releaseId：$release"
  [ -d "$wt/tts_erp_v2/static/frontend/$release" ] || dl_die "构建产物缺少 release 目录：$release"
  dl_log "发布前端资源到 $PROD_HOST:$FRONTEND_RELEASES_DIR/$release …"
  tar -C "$wt/tts_erp_v2/static/frontend" -cf - "$release" | ssh "${SSH_OPTS[@]}" "$PROD_HOST" \
    "set -euo pipefail
     dir='$FRONTEND_RELEASES_DIR'
     mkdir -p \"\$dir\"
     tmp=\$(mktemp -d \"\$dir/.incoming.XXXXXX\")
     trap 'rm -rf \"\$tmp\"' EXIT
     tar -xf - -C \"\$tmp\"
     find \"\$tmp/$release\" -type d -exec chmod 755 {} +
     find \"\$tmp/$release\" -type f -exec chmod 644 {} +
     rm -rf \"\$dir/$release\"
     mv \"\$tmp/$release\" \"\$dir/$release\"
     tmpjson=\$(mktemp \"\$dir/.release.XXXXXX\")
     printf '{\"releaseId\": \"$release\"}\n' > \"\$tmpjson\"
     chmod 644 \"\$tmpjson\"
     mv \"\$tmpjson\" \"\$dir/release.json\"" \
    || dl_die "前端资源发布失败"
}

# 发布成功后裁剪旧 release：按 mtime 保留最近 FRONTEND_KEEP 个；release.json
# 指针指向的活动版本永不删除。只在该目录内匹配 build-* 目录，失败仅告警。
prune_frontend_releases() {
  dl_log "裁剪旧前端 release（保留最近 $FRONTEND_KEEP 个与活动版本）…"
  ssh "${SSH_OPTS[@]}" "$PROD_HOST" "DIR='$FRONTEND_RELEASES_DIR' KEEP='$FRONTEND_KEEP' bash -s" <<'REMOTE_PRUNE' \
    || dl_warn "旧前端 release 裁剪失败（不影响本次发布）"
set -u
cd "$DIR" || exit 1
active="$(python3 -c 'import json; print(json.load(open("release.json"))["releaseId"])' 2>/dev/null || true)"
ls -1dt build-*/ 2>/dev/null | tail -n +$((KEEP + 1)) | while IFS= read -r d; do
  d="${d%/}"
  case "$d" in build-*) ;; *) continue ;; esac
  [ "$d" = "$active" ] && continue
  rm -rf -- "$d" && echo "[prod] 已裁剪旧前端 release：$d"
done
REMOTE_PRUNE
}

# 生产机本机只读校验（经 ssh 在生产机上 curl 本机服务）
remote_verify() {  # $1=期望 releaseId（可空）
  local expect="$1" port
  port="$(ssh "${SSH_OPTS[@]}" "$PROD_HOST" \
    "grep -E '^TTS_ERP_PORT=' '$PROD_DIR/.env' 2>/dev/null | cut -d= -f2" || true)"
  port="${port:-9878}"
  # ssh 会重新拼接参数并丢失空串参数，故用环境变量前缀传参而不是位置参数
  ssh "${SSH_OPTS[@]}" "$PROD_HOST" "PORT='$port' EXPECT='$expect' bash -s" <<'REMOTE_VERIFY'
set -u
rc=0
body="$(curl -fsS --max-time 15 "http://127.0.0.1:$PORT/healthz" 2>/dev/null)" \
  && echo "[prod] 健康检查通过：$body" || { echo "[prod][警告] 健康检查失败"; rc=1; }
rel="$(curl -fsS --max-time 15 "http://127.0.0.1:$PORT/tts/static/frontend/release.json" 2>/dev/null \
  | python3 -c 'import json,sys; print(json.load(sys.stdin).get("releaseId",""))' 2>/dev/null)"
if [ -n "$EXPECT" ]; then
  [ "$rel" = "$EXPECT" ] && echo "[prod] 前端版本一致：$rel" \
    || { echo "[prod][警告] 前端版本不符：期望 $EXPECT，实际 ${rel:-未知}"; rc=1; }
elif [ -n "$rel" ]; then
  echo "[prod] 当前前端版本：$rel"
else
  echo "[prod][警告] 无法读取前端版本" >&2
  rc=1
fi
exit "$rc"
REMOTE_VERIFY
}

if [ "$VERIFY_ONLY" = "1" ]; then
  dl_log "生产机已部署 commit：$(ssh "${SSH_OPTS[@]}" "$PROD_HOST" "cat '$PROD_DIR/.deployed-commit' 2>/dev/null" || echo 未知)"
  remote_verify ""
  dl_verify "公网" "$PUBLIC_ORIGIN" "" /tts/healthz
  exit $?
fi

dl_log "同步远端引用（git fetch origin）…"
git -C "$DL_REPO_ROOT" fetch origin >&2 || dl_warn "fetch 失败，按本地已有引用继续"

COMMIT="$(dl_resolve_commit "$REF")"
SUBJECT="$(git -C "$DL_REPO_ROOT" log -1 --format='%s' "$COMMIT")"
dl_log "目标 commit：${COMMIT:0:12} $SUBJECT"

OLD_COMMIT="$(ssh "${SSH_OPTS[@]}" "$PROD_HOST" "cat '$PROD_DIR/.deployed-commit' 2>/dev/null" || true)"

# 迁移与依赖变化检测（仅在已知旧部署 commit 时可比对）。
# 迁移只在正向部署（目标为当前部署的后代）且 alembic/versions 有变化时执行；
# 回滚部署（旧 SHA）不跑迁移，也不做 downgrade。
MIGRATE=0
if [ -n "$OLD_COMMIT" ] && git -C "$DL_REPO_ROOT" cat-file -e "$OLD_COMMIT" 2>/dev/null; then
  if git -C "$DL_REPO_ROOT" merge-base --is-ancestor "$OLD_COMMIT" "$COMMIT" \
      && git -C "$DL_REPO_ROOT" diff --name-only "$OLD_COMMIT" "$COMMIT" -- \
      alembic/versions 2>/dev/null | grep -q .; then
    MIGRATE=1
    dl_log "本次部署包含新 alembic 迁移：将在重启服务前自动执行 alembic upgrade head"
  fi
  DEPS_CHANGED=0
  git -C "$DL_REPO_ROOT" diff --name-only "$OLD_COMMIT" "$COMMIT" -- \
    pyproject.toml uv.lock requirements.txt 2>/dev/null | grep -q . && DEPS_CHANGED=1 || true
else
  dl_warn "生产机上无已知部署基线（.deployed-commit），跳过迁移/依赖差异检查，不执行迁移"
  DEPS_CHANGED=0
fi

if [ "$DRY_RUN" = "1" ]; then
  OLD_DISPLAY="未知"
  [ -n "$OLD_COMMIT" ] && OLD_DISPLAY="${OLD_COMMIT:0:12}"
  cat <<EOF
[dry-run] 将部署到生产 $CONFIRM_WORD（$PROD_HOST:$PROD_DIR）：
  commit   ${COMMIT:0:12} $SUBJECT
  当前部署 $OLD_DISPLAY
  步骤：
  1. 临时 worktree 构建前端产物
  2. 发布新前端 release 到 $FRONTEND_RELEASES_DIR 并原子翻转 release.json 指针
  3. tar 管道同步到 $PROD_DIR（tts_erp_v2 原子替换，留 .prev 回滚副本）
  4. systemctl restart tts-erp.service
  5. 生产机本机 + 公网 $PUBLIC_ORIGIN 只读校验
  6. 裁剪旧前端 release（保留最近 $FRONTEND_KEEP 个与活动版本）
  迁移：正向部署且 alembic/versions 有变化时，重启前自动 alembic upgrade head
  不执行：downgrade、.env/.venv/logs 修改
EOF
  exit 0
fi

# 生产确认门：交互逐字输入主机 IP，或显式 --yes
if [ "$ASSUME_YES" != "1" ]; then
  [ -t 0 ] || dl_die "非交互环境必须显式传 --yes 才允许部署生产"
  printf '即将部署生产 %s（%s），commit %s %s\n' "$CONFIRM_WORD" "$PROD_HOST" "${COMMIT:0:12}" "$SUBJECT"
  read -r -p "请输入 $CONFIRM_WORD 以确认: " answer
  [ "$answer" = "$CONFIRM_WORD" ] || dl_die "确认字符串不匹配，已中止"
fi

trap dl_cleanup EXIT
WT="$(dl_prepare_build_worktree "$COMMIT")"
DL_BUILD_WORKTREE="$WT"
RELEASE_ID="$(dl_build_frontend "$WT")"

publish_frontend_release "$WT" "$RELEASE_ID"

dl_log "同步代码与前端产物到 $PROD_HOST:$PROD_DIR …"
dl_tar_stream "$WT" | ssh "${SSH_OPTS[@]}" "$PROD_HOST" \
  "set -euo pipefail; cd '$PROD_DIR'; rm -rf .deploy-staging; mkdir .deploy-staging; tar -xf - -C .deploy-staging" \
  || dl_die "传输到生产机失败"

ssh "${SSH_OPTS[@]}" "$PROD_HOST" bash -s -- "$COMMIT" "$PROD_DIR" \
  < "$DL_REPO_ROOT/scripts/deploy_remote_apply.sh" \
  || dl_die "生产端替换失败（若代码目录损坏，可用 $PROD_DIR/tts_erp_v2.prev 人工回滚）"

if [ "${DEPS_CHANGED:-0}" = "1" ]; then
  if [ "$SYNC_DEPS" = "1" ]; then
    dl_log "同步生产机 Python 依赖（pip install -e）…"
    ssh "${SSH_OPTS[@]}" "$PROD_HOST" "'$PROD_DIR/.venv/bin/pip' install -e '$PROD_DIR'" >&2 \
      || dl_die "生产机依赖安装失败"
  else
    dl_warn "pyproject/依赖清单有变化；如需安装新依赖请加 --sync-deps 重跑"
  fi
fi

if [ "$MIGRATE" = "1" ]; then
  dl_log "执行生产数据库迁移（alembic upgrade head）…"
  ssh "${SSH_OPTS[@]}" "$PROD_HOST" "PROD_DIR='$PROD_DIR' bash -s" <<'REMOTE_MIGRATE' \
    || dl_die "生产数据库迁移失败（服务未重启，旧代码仍在运行；可人工登录 $PROD_HOST 查 alembic current 后重跑）"
set -euo pipefail
cd "$PROD_DIR"
# .env 提供 TTS_ERP_DB_URL；不在输出中打印密钥
set -a; . ./.env; set +a
ALLOW_PROD_DESTRUCTIVE=1 "$PROD_DIR/.venv/bin/alembic" upgrade head
REMOTE_MIGRATE
fi

dl_log "重启生产 tts-erp.service 并等待就绪 …"
ssh "${SSH_OPTS[@]}" "$PROD_HOST" "PROD_DIR='$PROD_DIR' bash -s" <<'REMOTE_RESTART' \
  || dl_die "生产服务重启后未就绪，请查 ssh $PROD_HOST journalctl -u tts-erp -n 50"
set -u
cd "$PROD_DIR"
port="$(grep -E '^TTS_ERP_PORT=' .env 2>/dev/null | cut -d= -f2)"; port="${port:-9878}"
systemctl restart tts-erp.service
sleep 2
systemctl is-active tts-erp.service | grep -q '^active$' || { echo "[prod][错误] 重启后未 active" >&2; exit 1; }
# 通知进程同时负责提醒与 30 秒批次推进，API 发布后不能让它继续跑旧代码。
# 仅重启已安装的单元；安装与启用仍由人工执行。
if systemctl list-unit-files 2>/dev/null | grep -q '^tts-erp-daily-notifications\.service'; then
  systemctl restart tts-erp-daily-notifications.service     || echo "[prod][警告] 通知服务重启失败，需人工检查" >&2
fi
# uvicorn 启动需要时间，持续探活 60 秒、每 10 秒一次
waited=0
while [ "$waited" -lt 60 ]; do
  curl -fsS --max-time 5 "http://127.0.0.1:$port/healthz" >/dev/null 2>&1 && { echo "[prod] 服务已就绪（等待 ${waited}s）"; exit 0; }
  sleep 10; waited=$((waited + 10))
done
echo "[prod][错误] 60 秒内 healthz 未就绪" >&2
exit 1
REMOTE_RESTART

remote_verify "$RELEASE_ID" || dl_die "生产机本机校验未通过"
dl_verify "公网" "$PUBLIC_ORIGIN" "$RELEASE_ID" /tts/healthz || dl_die "公网校验未通过（nginx 回源或缓存问题）"

prune_frontend_releases

dl_log "完成：生产 $CONFIRM_WORD 已部署 ${COMMIT:0:12}，前端 $RELEASE_ID"
