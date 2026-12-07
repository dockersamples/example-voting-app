#!/usr/bin/env bash
set -euo pipefail

if docker scout version >/dev/null 2>&1; then
  exit 0
fi
case "$(uname -s)/$(uname -m)" in
  Linux/x86_64) arch=amd64; checksum=47917e325d7dd29f33678c7be7fc07dcbc1f424799f5397ce2cb3274c0421a72 ;;
  Linux/aarch64) arch=arm64; checksum=aeddeca10e51be71430f49edf8b313915f4d4ab092297a6e42ddbe188dfb6caa ;;
  *) echo 'Install Docker Scout on this trusted agent first.' >&2; exit 1 ;;
esac
dest="${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins"
mkdir -p "$dest"
archive="$(mktemp)"
trap 'unlink "$archive"' EXIT
curl --fail --silent --show-error --location   "https://github.com/docker/scout-cli/releases/download/v1.28.0/docker-scout_1.28.0_linux_${arch}.tar.gz" -o "$archive"
printf '%s  %s\n' "$checksum" "$archive" | sha256sum --check --status
tar -xOf "$archive" docker-scout > "$dest/docker-scout"
chmod 0755 "$dest/docker-scout"
docker scout version
