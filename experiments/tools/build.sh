#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
case $(uname -s) in Darwin) TARGET_OS=darwin;; Linux) TARGET_OS=linux;; *) exit 1;; esac
case $(uname -m) in arm64|aarch64) TARGET_ARCH=arm64;; x86_64) TARGET_ARCH=amd64;; *) exit 1;; esac
mkdir -p "$ROOT/experiments/bin"
docker run --rm --mount "type=bind,source=$ROOT,target=/work" -e GOOS="$TARGET_OS" -e GOARCH="$TARGET_ARCH" -e CGO_ENABLED=0 golang:1.26.4-alpine sh -c 'cd /work/experiments && go build -o bin/exprun ./cmd/exprun && cd /work/telemetry/collector && go build -o collector .'
docker compose -f "$ROOT/testbed/compose.yaml" build
