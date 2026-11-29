#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

native=/root/projects/nanobot-native-pilot
mvp=/root/projects/flex-a01-14d9650
native_python="$native/.venv/bin/python"
mvp_python="$mvp/nanobot/.a01-venv/bin/python"
batch="runs/experiment3-long-$(date +%Y%m%d-%H%M%S)"

if [[ -z "${MVP_MEMORY_API_KEY:-}" ]]; then
  read -rsp "DeepSeek API key: " MVP_MEMORY_API_KEY
  echo
fi
export MVP_MEMORY_API_KEY

"$native_python" fact_version_cases.py prepare-long "$batch/cases"
echo "Run directory: $batch"

for case in V01 V02 V03 V04 V05; do
  echo "=== $case · 原生组 ==="
  "$native_python" run_a01.py \
    --data "$batch/cases/$case" --config "$native/config.json" \
    --backend native --out "$batch/$case/native" --timeout 600

  echo "=== $case · 插件组 ==="
  "$mvp_python" run_a01.py \
    --data "$batch/cases/$case" --config "$native/config.json" \
    --backend flexamem --out "$batch/$case/flexamem" \
    --flex-project "$mvp/Flex-Amem" --memory-models memory-models.json
done

"$native_python" fact_version_cases.py report "$batch"
