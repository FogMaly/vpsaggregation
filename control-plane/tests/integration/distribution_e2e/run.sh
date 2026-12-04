#!/usr/bin/env bash
set -Eeuo pipefail
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export VPSAGG_FULL_CHAIN_DISTRIBUTION=1
exec bash "$SCRIPT_DIR/../full_chain_e2e/run.sh" "$@"
