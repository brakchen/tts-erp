#!/usr/bin/env bash
# scripts/envsetup/dump-base-schema.sh — 从生产库重新生成 alembic/base_schema.sql。
#
# base_schema.sql 是测试模板库(tts_erp_test_template)的离线基线:CI 和干净
# 开发机用它从零建模板,不再需要生产库可达(见 scripts/test_isolated.sh 的
# refresh_template_from_base)。迁移链只保留增量,本文件承载链基。
#
# 何时重跑:基线明显落后于 head(大量迁移依赖 IF NOT EXISTS 兼容旧基线)、
# 或迁移历史被整理时。平时不需要——restore 后 alembic upgrade head 会补增量。
#
# 用法(在能访问生产库的机器上,仓库根目录):
#   bash scripts/envsetup/dump-base-schema.sh            # 生成并打印校验信息
#   bash scripts/envsetup/dump-base-schema.sh --check    # 只校验现有文件与生产是否一致
#
# 安全:只读 pg_dump;输出只含结构,不含业务数据与密钥;不修改任何数据库。
set -euo pipefail
cd "$(dirname "$0")/../.."

OUT="alembic/base_schema.sql"
CHECK=0
[[ "${1:-}" == "--check" ]] && CHECK=1

read_env_key() {
  python3 - "$1" "$2" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
if p.exists():
    for raw in p.read_text().splitlines():
        key, sep, value = raw.strip().partition("=")
        if sep and key.strip() == sys.argv[2]:
            print(value.strip().strip('"').strip("'"))
            break
PY
}

PROD_URL="${TTS_ERP_DB_URL:-$(read_env_key .env TTS_ERP_DB_URL)}"
[[ -n "$PROD_URL" ]] || { echo '[base-schema] 需要 TTS_ERP_DB_URL(env 或 .env)' >&2; exit 1; }
PLAIN_URL="${PROD_URL/postgresql+psycopg:\/\//postgresql://}"

command -v pg_dump >/dev/null || { echo '[base-schema] 缺少 pg_dump(需 >= 服务端主版本)' >&2; exit 1; }

REVISION="$(psql --no-psqlrc --tuples-only --no-align "$PLAIN_URL" \
  --command 'SELECT version_num FROM alembic_version LIMIT 1')" \
  || { echo '[base-schema] 无法读取生产 alembic_version' >&2; exit 1; }
[[ "$REVISION" =~ ^[A-Za-z0-9_]+$ ]] || { echo '[base-schema] 异常 revision' >&2; exit 1; }

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
# \restrict/\unrestrict 是 PG18 psql 的元命令,剔除以兼容旧版 psql 客户端。
# 注意:必须保留 COMMENT ON(测试会校验关键列注释),不能用 --no-comments。
pg_dump --schema-only --no-owner --no-privileges "$PLAIN_URL" \
  | grep -v '^\\restrict \|^\\unrestrict ' > "$TMP"

if [[ "$CHECK" == "1" ]]; then
  grep -v '^--' "$OUT" | grep -v '^INSERT INTO public.alembic_version' > "$TMP.ref" || true
  trap 'rm -f "$TMP" "$TMP.ref"' EXIT
  if grep -v '^--' "$TMP" | diff -q - "$TMP.ref" >/dev/null; then
    echo '[base-schema] 与生产 schema 一致'
  else
    echo '[base-schema] 与生产 schema 存在差异,请重跑本脚本刷新' >&2
    exit 1
  fi
  exit 0
fi

{
  cat <<HEADER
-- ============================================================================
-- tts-erp 测试基线 schema(base_schema.sql)
--
-- 用途:从零构建 tts_erp_test_template,使测试不再依赖生产库可达性
--       (CI / GitHub Actions / 干净开发机)。构建流程:
--         createdb tts_erp_test_template
--         psql -d tts_erp_test_template -f alembic/base_schema.sql
--         alembic upgrade head        # 应用本文件之后的增量迁移
--         python -m tts_erp_v2.accounts.cli sync-permissions
--
-- 来源:生产库 pg_dump --schema-only --no-owner --no-privileges(含 COMMENT ON)
--       (PostgreSQL $(psql --no-psqlrc --tuples-only --no-align "$PLAIN_URL" --command 'SHOW server_version_num'),已剔除 \restrict / \unrestrict(兼容旧版 psql)。
-- 基线 alembic 版本:${REVISION}(见文件末尾 INSERT)
-- 生成日期:$(date -u +%F)(scripts/envsetup/dump-base-schema.sh)
--
-- 只含结构,不含任何业务数据与密钥。需要刷新基线时由运维重跑本脚本。
-- ============================================================================

HEADER
  cat "$TMP"
  cat <<FOOTER

-- ── 基线 alembic 版本戳(由生成脚本写入;upgrade head 从此之后应用增量)──
INSERT INTO public.alembic_version (version_num) VALUES ('${REVISION}');
FOOTER
} > "$OUT"

echo "[base-schema] 已生成 $OUT(revision: $REVISION,$(wc -l < "$OUT") 行)"
