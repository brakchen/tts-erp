#!/usr/bin/env bash
# Compare ONE fast-suite run against the committed master failure baseline.
#
# Why this exists
# ---------------
# The DoD used to read "compare against the master baseline, zero new stable
# failures", which in practice meant an agent had to run the whole suite at
# least twice (once to capture the master baseline, once after the change) plus
# one rerun per failure. At ~7 min per suite run that is 15-30 min of pure test
# execution and it is what pushed worker sessions past their wall-clock cap.
#
# The master baseline is a property of *master*, not of your lane, so it does
# not need to be re-measured per lane. It is committed once and only changes
# when master changes. A lane therefore needs exactly ONE suite run.
#
# Usage
# -----
#   bash scripts/test_baseline.sh                 # run fast once, compare, verdict
#   bash scripts/test_baseline.sh --scope unit    # any test_isolated.sh selection
#   bash scripts/test_baseline.sh --scope auto --base REV [--plan]  # scoped run or preview
#   bash scripts/test_baseline.sh --show          # print the committed baseline
#   bash scripts/test_baseline.sh --update        # regenerate the baseline (master only)
#   bash scripts/test_baseline.sh --keep-log PATH # also save the raw pytest output
#
# Exit codes
#   0  no new stable failures (this is the DoD pass condition)
#   1  new failures present, or the baseline file is missing/stale
#   2  usage error
#
# Safety: every run goes through scripts/test_isolated.sh, so the per-session
# ephemeral database clone and the production-shaped-name guard still apply.
set -euo pipefail

cd "$(dirname "$0")/.."
# shellcheck source=scripts/envsetup/test-runtime.sh
. scripts/envsetup/test-runtime.sh

BASELINE_FILE="docs/testing/baseline-fast.txt"
SCOPE="fast"
MODE="compare"
KEEP_LOG=""
BASE=""
PLAN=0
REFRESH_TEMPLATE=0
SCENARIOS=()
RUN_LOG=""
RUN_TMP=""

usage() {
  sed -n '2,30p' "$0"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --scope)
      SCOPE="${2:-}"
      shift 2
      ;;
    --base)
      [[ $# -ge 2 ]] || { usage >&2; exit 2; }
      BASE="$2"
      shift 2
      ;;
    --plan) PLAN=1; shift ;;
    --refresh-template) REFRESH_TEMPLATE=1; shift ;;
    --scenario)
      [[ $# -ge 2 ]] || { usage >&2; exit 2; }
      SCENARIOS+=(--scenario "$2")
      shift 2
      ;;
    --update) MODE="update"; shift ;;
    --show) MODE="show"; shift ;;
    --keep-log)
      KEEP_LOG="${2:-}"
      shift 2
      ;;
    -h | --help | help)
      usage
      exit 0
      ;;
    *)
      echo "[test-baseline] unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

[[ -n "$SCOPE" ]] || {
  echo "[test-baseline] --scope requires a value" >&2
  exit 2
}

fail() {
  echo "[test-baseline] ERROR: $*" >&2
  exit 2
}

SCOPED=0
case "$SCOPE" in
  auto|frontend|backend)
    [[ "$MODE" == compare ]] || fail 'scoped runs require compare mode'
    if [[ "$SCOPE" == auto ]]; then
      [[ -n "$BASE" ]] || fail 'auto requires --base'
    else
      BASE="${BASE:-origin/master}"
      [[ "${#SCENARIOS[@]}" -eq 0 ]] || fail '--scenario requires --scope auto'
    fi
    SCOPED=1
    if [[ "$PLAN" -eq 1 ]]; then
      exec "${PYTHON:-python3}" scripts/_test_selection.py --scope "$SCOPE" --base "$BASE" "${SCENARIOS[@]}"
    fi
    ;;
  fast)
    [[ "$PLAN" -eq 0 && "${#SCENARIOS[@]}" -eq 0 ]] ||
      fail 'fast does not accept --plan or --scenario'
    if [[ -n "$BASE" || "$REFRESH_TEMPLATE" -eq 1 ]]; then
      [[ "$MODE" == compare ]] || fail 'fast with --base or --refresh-template requires compare mode'
    fi
    if [[ "$MODE" == compare ]]; then BASE="${BASE:-HEAD}"; SCOPED=1; fi
    ;;
  all|coverage|migration|domain_migration)
    fail 'historical migration suites are not supported by the baseline driver'
    ;;
  *)
    [[ "$PLAN" -eq 0 && -z "$BASE" && "$REFRESH_TEMPLATE" -eq 0 && "${#SCENARIOS[@]}" -eq 0 ]] ||
      fail '--base, --plan and --refresh-template require a scoped run'
    ;;
esac

RUN_ROOT="$(git rev-parse --path-format=absolute --git-path test-runs)"
mkdir -p "$RUN_ROOT"
RUN_TMP="$(mktemp -d "$RUN_ROOT/run.XXXXXXXX")"
RUN_LOG="$RUN_TMP/pytest.log"
echo "[test-baseline] artifacts: $RUN_TMP"
cleanup() {
  local rc=$?
  if [[ -n "$KEEP_LOG" ]]; then
    cp "$RUN_LOG" "$KEEP_LOG" 2>/dev/null || true
    echo "[test-baseline] raw pytest output: $KEEP_LOG"
  fi
  # Keep reports/logs after failures and cancellation; links printed in component
  # and phase reports must remain usable. This is worktree-private Git storage.
  echo "[test-baseline] retained artifacts: $RUN_TMP"
  exit "$rc"
}
trap cleanup EXIT

# Extract failing test ids from raw pytest output.
#
# We deliberately keep only the ``FAILED``/``ERROR`` short-summary lines and drop
# the " - <reason>" tail: reason text is unstable across runs (line numbers,
# assertion reprs, timings) and would make every diff look like churn. Only
# "which test id is red" is the DoD signal.
#
# Do NOT broaden this to a loose "any line mentioning a test id" match. pytest's
# warnings summary prints bare ``tests/foo.py::test_bar`` lines that are warning
# *sources*, not failures — matching them would invent failures that never
# happened.
pytest_failure_ids() {
  sed -n -E 's/^(FAILED|ERROR) ([^ ]+).*/\2/p' "$1" | LC_ALL=C sort -u
}

# Read an already-normalized baseline file: one bare test id per line, ``#``
# comments and blank lines ignored.
baseline_ids() {
  sed -n -E '/^[^#]/ { /^tests\/[^ ]*::[^ ]+$/ p }' "$1" | LC_ALL=C sort -u
}

if [[ "$SCOPED" -eq 1 ]]; then
  SELECT_PYTHON="${PYTHON:-.venv/bin/python}"
  [[ -z "$(git status --porcelain --untracked-files=all)" ]] ||
    fail 'scoped runs require a clean committed worktree'
  "$SELECT_PYTHON" scripts/_test_selection.py --scope "$SCOPE" --base "$BASE" "${SCENARIOS[@]}" >"$RUN_TMP/plan.json"
  cat "$RUN_TMP/plan.json"
  BASE="$("$SELECT_PYTHON" -c 'import json, sys; print(json.load(sys.stdin)["base"])' <"$RUN_TMP/plan.json")"
  HEAD_SHA="$("$SELECT_PYTHON" -c 'import json, sys; print(json.load(sys.stdin)["head"])' <"$RUN_TMP/plan.json")"
  git diff --check "$BASE" "$HEAD_SHA" --
  # A frontend-only selection can legitimately leave zero phases when CI runs
  # vitest in its own job (TTS_ERP_TEST_EXTERNAL_VITEST=1): the page vitest
  # filter and the external vitest job already cover the change, so there is no
  # pytest phase left. Ask phase_plan instead of re-deriving that rule here.
  PHASES_EMPTY="$("$SELECT_PYTHON" - "$RUN_TMP/plan.json" "$SCOPE" <<'PYTHON'
import json
import sys
from pathlib import Path

from scripts._run_selected_tests import phase_plan
from scripts._test_selection import Selection

plan = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
selection = Selection(**{key: value for key, value in plan.items() if key in Selection.__dataclass_fields__})
print("true" if not phase_plan(selection, sys.argv[2]) else "false")
PYTHON
)"
  if [[ "$PHASES_EMPTY" == "true" ]]; then
    if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
      echo 'has_phases=false' >> "$GITHUB_OUTPUT"
    fi
    echo '[test-baseline] no application tests selected; perform any indicated documentation checks'
    exit 0
  fi
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    echo 'has_phases=true' >> "$GITHUB_OUTPUT"
  fi
  # The baseline is read from the lane's own HEAD commit, not from the base:
  # master can lag behind the failure set it actually carries (its committed
  # baseline is only refreshed by --update), so the base revision's file would
  # report every known master failure as "new". Guarding against a lane
  # forgiving its own regressions by editing the baseline is a PR-review
  # responsibility (the file diff is small and explicit), not something the
  # base revision can enforce while master's baseline is stale.
  git show "$HEAD_SHA:$BASELINE_FILE" >"$RUN_TMP/target-baseline.txt" ||
    fail 'committed baseline is unavailable at HEAD'
  if "$SELECT_PYTHON" -c 'import json, sys; sys.exit(not json.load(sys.stdin)["refresh_template"])' <"$RUN_TMP/plan.json" &&
    [[ "$REFRESH_TEMPLATE" -ne 1 ]]; then
    fail 'schema changes require --refresh-template'
  fi
  options=()
  if [[ "$REFRESH_TEMPLATE" -eq 1 ]]; then options+=(--refresh-template); fi
  rc=0
  if "$SELECT_PYTHON" -m scripts._test_phases "${options[@]}" --scope "$SCOPE" --base "$BASE" --head "$HEAD_SHA" --report "$RUN_TMP/report.json" \
    "${SCENARIOS[@]}" 2>&1 | tee "$RUN_LOG"; then rc=0
  else
    statuses=("${PIPESTATUS[@]}")
    rc="${statuses[0]}"
    if [[ "$rc" -eq 0 ]]; then rc=70; fi
  fi
  "$SELECT_PYTHON" - "$RUN_TMP/report.json" "$RUN_TMP/target-baseline.txt" "$rc" <<'PYTHON'
import json
import sys
from pathlib import Path

result, baseline, status = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
if status not in {0, 1} or not result.is_file():
    sys.exit(f"[test-baseline] scoped runner failed or produced no results (exit {status})")
report = json.loads(result.read_text(encoding="utf-8"))
if report["status"] != status or not report["ran"] or report["missing"] or bool(report["failed"]) != bool(status):
    sys.exit(f"[test-baseline] selected tests incomplete: {report}")
known = {line for line in baseline.read_text(encoding="utf-8").splitlines() if line.startswith("tests/")}
new = sorted(set(report["failed"]) - known)
if new:
    sys.exit("[test-baseline] new failures:\n" + "\n".join(new))
print(f"[test-baseline] {report['ran']} selected cases executed; no new failures")
PYTHON
  exit 0
fi

case "$MODE" in
  show)
    [[ -f "$BASELINE_FILE" ]] || fail "baseline not found: $BASELINE_FILE"
    cat "$BASELINE_FILE"
    exit 0
    ;;
  update)
    ;;
  compare)
    [[ -f "$BASELINE_FILE" ]] || fail "baseline not found: $BASELINE_FILE — run 'bash scripts/test_baseline.sh --update' on master"
    ;;
esac

TRUSTED_BASELINE="$BASELINE_FILE"
if [[ -n "$BASE" ]]; then
  BASE="$(git rev-parse --verify --end-of-options "${BASE}^{commit}")"
  git merge-base --is-ancestor "$BASE" HEAD || fail 'base must be an ancestor of HEAD'
  TRUSTED_BASELINE="$RUN_TMP/target-baseline.txt"
  git show "$BASE:$BASELINE_FILE" >"$TRUSTED_BASELINE" || fail 'trusted target baseline is unavailable'
fi
options=()
if [[ "$REFRESH_TEMPLATE" -eq 1 ]]; then options+=(--refresh-template); fi

echo "[test-baseline] running scope '$SCOPE' once through the isolated runner"
echo "[test-baseline] this single run replaces the old capture-baseline + rerun-the-suite procedure"

# A failing suite is an expected outcome here (the baseline is non-empty), so
# do not let `set -e` abort before we get to read the summary.
rc=0
# shellcheck disable=SC2086
bash scripts/test_isolated.sh "${options[@]}" "$SCOPE" -p no:cacheprovider >"$RUN_LOG" 2>&1 || rc=$?
sed -n '/^\[test-timing\]/p' "$RUN_LOG"

pytest_failure_ids "$RUN_LOG" >"$RUN_TMP/current.txt"

# Sanity-check that pytest actually ran and produced a summary section.
# pytest 9's `-q` output has no trailing "N passed, M failed" count line, so we
# key off the short-summary header / durations header instead. A missing header
# means the run aborted (collection error, wrapper failure) and any diff we
# computed from it would be silently empty — which would read as "zero new
# failures" and wrongly pass the DoD.
if [[ "$rc" -gt 1 ]] ||
  [[ "$rc" -eq 1 && ! -s "$RUN_TMP/current.txt" ]] ||
  grep -qE '^\[isolated-test\] ERROR:|no tests ran' "$RUN_LOG" ||
  ! grep -qE "short test summary info|slowest .* durations" "$RUN_LOG"; then
  fail "the suite did not produce a recognizable pytest summary; inspect the run output"
fi

echo "[test-baseline] suite exit code: $rc"

if [[ "$MODE" == "update" ]]; then
  mkdir -p "$(dirname "$BASELINE_FILE")"
  {
    echo "# tts-erp committed test baseline"
    echo "#"
    echo "# Known-failing / erroring test ids for the selection below, measured on"
    echo "# master. This is a property of master, NOT of any feature lane."
    echo "#"
    echo "# Lane workflow (one suite run per lane):"
    echo "#   bash scripts/test_baseline.sh            # run + compare, exit 0 = pass"
    echo "#"
    echo "# Regenerate ONLY when master itself changes the failure set, and only"
    echo "# from a clean master worktree:"
    echo "#   bash scripts/test_baseline.sh --update"
    echo "#"
    echo "# scope:   $SCOPE"
    echo "# master:  $(git rev-parse HEAD)"
    echo "# updated: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "# count:   $(wc -l <"$RUN_TMP/current.txt" | tr -d ' ')"
    echo "#"
    echo "# One normalized pytest test id per line. Sorted; no reason text."
    cat "$RUN_TMP/current.txt"
  } >"$BASELINE_FILE"
  echo "[test-baseline] wrote $BASELINE_FILE ($(wc -l <"$RUN_TMP/current.txt" | tr -d ' ') failing ids)"
  exit 0
fi

# compare mode
baseline_ids "$TRUSTED_BASELINE" >"$RUN_TMP/base.txt"

LC_ALL=C comm -13 "$RUN_TMP/base.txt" "$RUN_TMP/current.txt" >"$RUN_TMP/new.txt"
LC_ALL=C comm -23 "$RUN_TMP/base.txt" "$RUN_TMP/current.txt" >"$RUN_TMP/fixed.txt"

new_count="$(wc -l <"$RUN_TMP/new.txt" | tr -d ' ')"
fixed_count="$(wc -l <"$RUN_TMP/fixed.txt" | tr -d ' ')"
base_count="$(wc -l <"$RUN_TMP/base.txt" | tr -d ' ')"

echo
echo "[test-baseline] baseline failing ids: $base_count"
echo "[test-baseline] this run failing ids:  $(wc -l <"$RUN_TMP/current.txt" | tr -d ' ')"
echo "[test-baseline] NEW stable failures:   $new_count"
echo "[test-baseline] newly passing:         $fixed_count"

if [[ "$fixed_count" -gt 0 ]]; then
  echo
  echo "Newly passing (master baseline is stale — regenerate on master):"
  sed 's/^/  + /' "$RUN_TMP/fixed.txt"
fi

if [[ "$new_count" -gt 0 ]]; then
  echo
  echo "NEW failures introduced by this lane:"
  sed 's/^/  - /' "$RUN_TMP/new.txt"
  echo
  echo "Classify each one before completing:"
  echo "  1. rerun the single smallest selection once through the isolated runner"
  echo "  2. if it passes in isolation it is an order/pollution flake, not a regression"
  echo "  3. if it fails consistently, it is real — fix it before completing"
  exit 1
fi

echo
echo "[test-baseline] PASS — zero new stable failures against the committed baseline"
exit 0
