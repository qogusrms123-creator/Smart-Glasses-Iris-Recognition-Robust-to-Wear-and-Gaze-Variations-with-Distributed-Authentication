#!/usr/bin/env bash
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"
python -c 'import torch; assert torch.cuda.is_available(), "CUDA is unavailable; check the PyTorch image/driver"; print(torch.cuda.get_device_name(0))'
exec python -m iris_ai train \
  --config "${CONFIG:-configs/b0.yaml}" \
  --data-root "${DATA_ROOT:-$PROJECT_DIR/../IRIS_archive}" \
  --manifest "$PROJECT_DIR/manifests/manifest.csv" \
  --device cuda --workers "${WORKERS:-4}" "$@"

