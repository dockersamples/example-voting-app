#!/usr/bin/env bash
set -euo pipefail
case "$(uname -s)/$(uname -m)" in
  Linux/x86_64) platform=Linux-64bit; checksum=c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6 ;;
  Linux/aarch64) platform=Linux-ARM64; checksum=fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595 ;;
  Darwin/arm64) platform=macOS-ARM64; checksum=83a0ed9b360e31c07b9bdfed3dadea01136f83fbe3b7f6f57112b2aa033783c5 ;;
  *) echo 'Unsupported Trivy installation platform.' >&2; exit 1 ;;
esac
destination="${TRIVY_BIN_DIR:-$HOME/.local/bin}"
mkdir -p "$destination"
archive="$(mktemp)"
trap 'unlink "$archive"' EXIT
curl --fail --silent --show-error --location   "https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_${platform}.tar.gz" -o "$archive"
printf '%s  %s\n' "$checksum" "$archive" | shasum -a 256 -c >/dev/null
tar -xOf "$archive" trivy > "$destination/trivy"
chmod 0755 "$destination/trivy"
"$destination/trivy" --version
