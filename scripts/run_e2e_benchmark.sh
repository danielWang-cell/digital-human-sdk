#!/usr/bin/env bash
set -euo pipefail

# Keep the original entry point and resolve inputs relative to the caller.
exec python3 "$(dirname "${BASH_SOURCE[0]}")/run_e2e_benchmark.py" "$@"
