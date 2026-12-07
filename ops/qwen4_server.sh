#!/usr/bin/env bash
# A llama.cpp server for testing Qwen4-35B-A3B (vision) on the readers' 16 GB card, 7 Dec 2026 (Dino: "test qwen 4 for
# the handwriting OCR"). Ollama's own qwen4 is 37 GB (4-bit), more than the card plus frigate's 16 GB of RAM can hold;
# llama.cpp runs Unsloth's 3-bit build (UD-Q3_K_XL, ~17-19 GB GPU+RAM) with a few experts in RAM (--n-cpu-moe).
# For the regression A/B only: the pipeline reaches it as model "llamacpp/qwen4" (model_call.py), nothing live uses it.
#
#   bash ops/qwen4_server.sh download     # ~19 GB into /srv/ml/gguf/qwen4 (model + vision projector), once
#   bash ops/qwen4_server.sh start        # unloads Ollama's models, starts the server on 127.0.0.1:8081, waits until up
#   bash ops/qwen4_server.sh stop         # stops it (Ollama loads its models again on the next read)
#
# Env: QUANT (UD-Q3_K_XL; UD-IQ2_XS if RAM runs short), CPU_MOE (expert layers kept in RAM, 8), GPU (the card's UUID,
# default the card with the most memory), CTX (49152, as the readers use). Watch `free -h` while it runs: 16 GB RAM.
set -euo pipefail
DIR=/srv/ml/gguf/qwen4
REPO=unsloth/Qwen4-35B-A3B-GGUF
QUANT="${QUANT:-UD-Q3_K_XL}"
CPU_MOE="${CPU_MOE:-8}"
CTX="${CTX:-49152}"
PORT=8081
NAME=mps-qwen4-test
IMG="${IMG:-ghcr.io/ggml-org/llama.cpp:server-cuda}"
OLLAMA="${OLLAMA_URL:-http://127.0.0.1:11434}"
say() { echo "== $(date +%H:%M) $*"; }

case "${1:-}" in
download)
  mkdir -p "$DIR"
  HF=/srv/ml/train-venv/bin/hf; [[ -x $HF ]] || HF=/srv/ml/train-venv/bin/huggingface-cli
  [[ -x $HF ]] || { say "no hf / huggingface-cli in /srv/ml/train-venv: /srv/ml/train-venv/bin/pip install -U huggingface_hub"; exit 1; }
  df -h "$DIR" | tail -1
  "$HF" download "$REPO" --include "*${QUANT}*" "mmproj-F16.gguf" --local-dir "$DIR"
  find "$DIR" -name "*.gguf" -printf "%s %p\n" | awk '{printf "%6.1f GB  %s\n", $1/2^30, $2}'
  ;;
start)
  M=$(find "$DIR" -name "*${QUANT}*.gguf" | sort | head -1)
  MM=$(find "$DIR" -name "mmproj-F16.gguf" | head -1)
  [[ -n "$M" && -n "$MM" ]] || { say "model or mmproj missing in $DIR: run  bash ops/qwen4_server.sh download"; exit 1; }
  GPU="${GPU:-$(nvidia-smi --query-gpu=memory.total,uuid --format=csv,noheader,nounits | sort -n | tail -1 | awk -F', ' '{print $2}')}"
  say "unloading Ollama's models (the card is needed whole)"
  for m in $(curl -sf "$OLLAMA/api/ps" | python3 -c 'import json,sys;[print(m["name"]) for m in json.load(sys.stdin).get("models",[])]'); do
    curl -sf "$OLLAMA/api/generate" -d "{\"model\":\"$m\",\"keep_alive\":0}" >/dev/null && echo "   $m"
  done
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  say "starting $NAME on $GPU: $(basename "$M"), $CPU_MOE expert layers in RAM, ctx $CTX"
  docker run -d --name "$NAME" --gpus "\"device=$GPU\"" -p 127.0.0.1:$PORT:8080 -v "$DIR:$DIR:ro" "$IMG" \
    -m "$M" --mmproj "$MM" -ngl 99 --n-cpu-moe "$CPU_MOE" -c "$CTX" -fa on --jinja -np 1 \
    --host 0.0.0.0 --port 8080 >/dev/null
  for i in $(seq 1 90); do
    curl -sf "http://127.0.0.1:$PORT/health" >/dev/null && { say "up: model name for the test is llamacpp/qwen4"; free -h | head -2; nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv; exit 0; }
    docker ps -q -f name="$NAME" | grep -q . || { say "the server stopped:"; docker logs --tail 30 "$NAME"; exit 1; }
    sleep 10
  done
  say "not up after 15 min:"; docker logs --tail 30 "$NAME"; exit 1
  ;;
stop)
  docker rm -f "$NAME" >/dev/null 2>&1 && say "$NAME stopped" || say "$NAME was not running"
  ;;
*)
  sed -n 2,13p "$0"; exit 1 ;;
esac
