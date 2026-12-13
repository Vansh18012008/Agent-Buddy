#!/usr/bin/env bash
set -euo pipefail

DEST="${AGENT_BUDDY_BENCH_REPOS:-../Agent_Agent-benchmarks/repos}"
mkdir -p "$DEST"

clone_pinned() {
  local name="$1"
  local url="$2"
  local commit="$3"
  local target="$DEST/$name"
  if [ -d "$target/.git" ]; then
    echo "$name already exists at $target"
    return 0
  fi
  git init "$target"
  git -C "$target" remote add origin "$url"
  git -C "$target" fetch --depth 1 origin "$commit"
  git -C "$target" checkout --detach FETCH_HEAD
}

clone_pinned "flask" "https://github.com/pallets/flask.git" "49943b5a94413a530761350f04e896f76e8d620e"
clone_pinned "typescript-eslint" "https://github.com/typescript-eslint/typescript-eslint.git" "9d219b51a1d7136b89735d88e9432167a8301f38"
