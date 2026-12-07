#!/usr/bin/env bash
# Try another vision model on the handwriting readers (orders po, job transfers jt, workshop sheets ws) against the
# regression set, without changing config.json or anything the worker uses. 7 Dec 2026 (Dino: "test qwen 4 for the
# handwriting OCR"; Qwen4 is 37 GB and does not fit frigate, qwen3.5:9b is the newest Qwen that does).
#
#   bash ops/model_ab.sh qwen3.5:9b               # current setup, then the new model with and without worked examples
#   bash ops/model_ab.sh qwen3.5:9b po,jt         # only some types
#   SKIP_CURRENT=1 bash ops/model_ab.sh qwen3-vl:8b-instruct   # reuse the current-setup report of an earlier run
#   SKIP_CURRENT=1 bash ops/model_ab.sh llamacpp/qwen4        # Qwen4 through llama.cpp: ops/qwen4_server.sh is started
#                                                             # after the current-setup pass and stopped at the end
#
# Run it from a checkout of this branch (a git worktree beside the live folder is fine); it reads the live config via
# MPS_OCR_CONFIG (default /srv/ocr/pipeline/config.json) and only writes reports under <root>/regression/reports/.
# It holds the worker with the PAUSE file for the whole test and removes it at the end (only if it made it).
# Prints the compare lines at the end; the reports keep per-document results and seconds per read.
set -uo pipefail

MODEL="${1:?usage: bash ops/model_ab.sh MODEL [types]}"
TYPES="${2:-po,jt,ws}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
export MPS_OCR_CONFIG="${MPS_OCR_CONFIG:-/srv/ocr/pipeline/config.json}"
ROOT=$(python3 -c 'import json,os;print(json.load(open(os.environ["MPS_OCR_CONFIG"]))["root"])')
URL=$(python3 -c 'import json,os;print(json.load(open(os.environ["MPS_OCR_CONFIG"])).get("ollama_url","http://127.0.0.1:11434"))')
REG="python3 $HERE/regression.py"
TAG=$(echo "$MODEL" | tr ':/' '__')
say() { echo "== $(date +%H:%M) $*"; }

# --- look first -------------------------------------------------------------------------------------------------
[[ -e "$ROOT/PAUSE" ]] && { say "PAUSE is held already (training, a test or a runner script): not starting. $(cat "$ROOT/PAUSE")"; exit 1; }
for u in mps-ocr-training mps-train-now mps-weekend-train mps-jt-night mps-numbers-weekly; do
  systemctl is-active --quiet "$u.service" && { say "$u is running (GPU): not starting"; exit 1; }
done
LLAMA=; [[ "$MODEL" == llamacpp/* ]] && LLAMA=1
if [[ -n "$LLAMA" ]]; then
  find /srv/ml/gguf/qwen4 -name "*.gguf" 2>/dev/null | grep -q . || { say "no GGUF in /srv/ml/gguf/qwen4: bash ops/qwen4_server.sh download"; exit 1; }
else
  curl -sf "$URL/api/tags" | grep -q "\"$MODEL\"" || { say "$MODEL is not pulled yet: docker exec ollama ollama pull $MODEL"; exit 1; }
fi
say "Ollama $(curl -sf "$URL/api/version")  model $MODEL  types $TYPES"
n=$($REG list 2>/dev/null | grep -cE "^(po|jt|ws) " || true)
[[ "$n" -gt 0 ]] || say "the regression set looks empty: run  python3 $HERE/regression.py build  first (see list)"

# --- hold the worker and wait until it is idle -----------------------------------------------------------------
echo "model A/B $MODEL (ops/model_ab.sh, $(date -Is))" > "$ROOT/PAUSE"
trap '[[ -n "$LLAMA" ]] && bash "$HERE/ops/qwen4_server.sh" stop; rm -f "$ROOT/PAUSE"; say "PAUSE removed, worker resumes"' EXIT
say "PAUSE set, waiting for the worker to finish its current document"
for i in $(seq 1 60); do
  python3 -c 'import json,sys;sys.exit(0 if not json.load(open(sys.argv[1])).get("current") else 1)' "$ROOT/status.json" 2>/dev/null && break
  sleep 10
done

# --- the runs ---------------------------------------------------------------------------------------------------
last() { ls -t "$ROOT/regression/reports/"*"-$1.json" 2>/dev/null | head -1; }
if [[ -z "${SKIP_CURRENT:-}" || -z "$(last current)" ]]; then
  say "1/3 current setup"; $REG run --types "$TYPES" --label current
fi
if [[ -n "$LLAMA" ]]; then
  bash "$HERE/ops/qwen4_server.sh" start || exit 1
fi
say "2/3 $MODEL with the worked examples";    $REG run --types "$TYPES" --label "$TAG-few"  --model "$MODEL"
say "3/3 $MODEL without worked examples";     $REG run --types "$TYPES" --label "$TAG-zero" --model "$MODEL" --fewshot none

# --- results ----------------------------------------------------------------------------------------------------
CUR=$(last current)
for v in few zero; do
  say "current -> $MODEL ($v)"
  $REG compare "$CUR" "$(last "$TAG-$v")"
done
say "reports:"; printf '   %s\n' "$CUR" "$(last "$TAG-few")" "$(last "$TAG-zero")"
