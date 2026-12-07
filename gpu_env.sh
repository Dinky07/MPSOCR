# gpu_env.sh (889, 7 Dec 2026): sourced by every launcher that runs PyTorch from /srv/ml/train-venv (numbers_run.sh,
# numbers_pass_run.sh, numbers_all.sh, numbers_ab.sh, numbers_shadow_run.sh).
# Those jobs must see ONLY the RTX 4060 Ti. The RTX 2070 Super belongs to the mps-upright (PaddleOCR) container, which
# keeps almost all of its 8 GB; Unsloth / PyTorch look at every visible card when they load a model, and a card with no
# free memory makes the whole job fail with "CUDA error: out of memory ... cuDevicePrimaryCtxRetain"
# (mps-numbers-weekly, 6 Dec 05:57). The card is named by its UUID, so the order nvidia-smi or CUDA lists them in does
# not matter. If the 4060 Ti is ever replaced: nvidia-smi --query-gpu=uuid,name --format=csv
export CUDA_VISIBLE_DEVICES=GPU-291a2acd-0c23-c04b-69f1-40d320abe91a
