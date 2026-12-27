#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
runtime_dir="${DH_CLOUD_RUNTIME_DIR:-/srv/digital-human-sdk-service/.cloud-foundation-runtime}"
case "${1:-status}" in
  start)
    mkdir -p "$project_dir/.docker-build" "$project_dir/models" "$project_dir/.server-state"
    for sample in face.jpg test_audio_30s_sync.wav; do
      if [[ ! -e "$project_dir/$sample" ]]; then touch "$project_dir/$sample"; fi
    done
    action=(up -d --build --wait --wait-timeout 180)
    ;;
  stop) action=(down) ;;
  status) action=(ps) ;;
  logs) action=(logs --tail 80) ;;
  test) action=(run --rm --no-deps api python3 -m unittest discover -s tests -p 'test_*.py' -v) ;;
  *) printf 'Usage: %s {start|stop|status|logs|test}\n' "$0" >&2; exit 2 ;;
esac
docker compose --project-name dh-foundation --env-file "$runtime_dir/compose.env" \
  -f "$project_dir/docker-compose.yml" "${action[@]}"
