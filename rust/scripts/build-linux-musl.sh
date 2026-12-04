#!/usr/bin/env bash
set -euo pipefail

# Build zero-dependency static x86_64-unknown-linux-musl binaries for Synology SA6400 & overseas VPSes.
# Run inside WSL2 Ubuntu or any Linux host with rustup + musl-tools installed.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUST_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
TARGET="x86_64-unknown-linux-musl"

if ! command -v rustup >/dev/null 2>&1; then
  echo "Installing rustup (minimal profile)..."
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain stable --profile minimal
fi

export PATH="${HOME}/.cargo/bin:${PATH}"
rustup target add "${TARGET}"

if ! command -v musl-gcc >/dev/null 2>&1; then
  if [ "$(id -u)" -eq 0 ] && command -v apt-get >/dev/null 2>&1; then
    echo "Installing musl-tools, gcc, file..."
    DEBIAN_FRONTEND=noninteractive apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq musl-tools gcc file >/dev/null
  else
    echo "ERROR: musl-gcc not found. Install it with: sudo apt-get update && sudo apt-get install -y musl-tools"
    exit 1
  fi
fi

cd "${RUST_ROOT}"
export CC_x86_64_unknown_linux_musl=musl-gcc
export CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_LINKER=musl-gcc

# Build directly in /tmp target dir when mounted on Windows NTFS (/mnt/e/...) for 5x faster I/O
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-/tmp/fognas-musl-target}"

# fognas-agent is intentionally NOT shipped: it lacks remote exec, network probes and
# link reporting, so it cannot replace the Python vpsagg_agent.py (fogagent) on nodes.
echo "Building static musl release binaries (fognas-consumer, fognas-provider)..."
cargo build --release --target "${TARGET}" -p fognas-consumer -p fognas-provider

OUT_DIR="${RUST_ROOT}/dist/linux-x86_64-musl"
mkdir -p "${OUT_DIR}"
rm -f "${OUT_DIR}/fognas-agent"
for bin in fognas-consumer fognas-provider; do
  cp -f "${CARGO_TARGET_DIR}/${TARGET}/release/${bin}" "${OUT_DIR}/${bin}"
  chmod +x "${OUT_DIR}/${bin}"
done

ls -lh "${OUT_DIR}/fognas-consumer" "${OUT_DIR}/fognas-provider"
file "${OUT_DIR}/fognas-consumer" "${OUT_DIR}/fognas-provider" || true
(cd "${OUT_DIR}" && sha256sum fognas-consumer fognas-provider > SHA256SUMS)
cat "${OUT_DIR}/SHA256SUMS"
