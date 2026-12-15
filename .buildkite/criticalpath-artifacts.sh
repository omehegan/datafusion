#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

# Trusted-fork, same-build experiment only. Like the GitHub Actions handoff, this
# carries tracked source, target, and the Cargo registry. Unlike its uncompressed
# tar wrapped in zip -1, these artifacts use tar wrapped in gzip -1.
set -euo pipefail
[[ $# == 1 && ( $1 == pack || $1 == restore ) ]] || {
  echo "Usage: $0 {pack|restore}" >&2
  exit 2
}
mode=$1
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export CARGO_HOME="${CARGO_HOME:-$HOME/.cargo}"
output=target/buildkite-demo/criticalpath-artifacts
handoff=target/criticalpath-handoff
# Never remove target itself: hosted agents mount their cache through a symlink.
rm -rf -- target/criticalpath-handoff target/buildkite-demo/criticalpath-artifacts
mkdir -p "$output"
printf 'phase\texit_code\n' > "$output/phases.tsv"
: "${BUILDKITE_CRITICALPATH_IMAGE:?BUILDKITE_CRITICALPATH_IMAGE is required}"
if [[ $mode == restore ]]; then
  : "${BUILDKITE_BUILD_ID:?BUILDKITE_BUILD_ID is required}"
fi
tmp=$(mktemp -d target/.criticalpath-staging.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
cp "$output/phases.tsv" "$tmp/phases.tsv"
tar_bin=$(command -v gtar || command -v tar)
time_bin=$(command -v gtime || type -P time || true)
if [[ -z $time_bin ]] || ! time_version=$("$time_bin" --version 2>&1) || [[ $time_version != *GNU* ]]; then
  echo 'GNU time is required (install gtime on macOS)' >&2
  exit 1
fi
[[ $("$tar_bin" --version) == *'GNU tar'* ]] || {
  echo 'GNU tar is required' >&2
  exit 1
}
phase() {
  local name=$1 status
  shift
  if "$time_bin" -v -o "$tmp/$mode-$name.time.txt" "$@"; then
    status=0
  else
    status=$?
  fi
  printf '%s-%s\t%s\n' "$mode" "$name" "$status" >> "$tmp/phases.tsv"
  cp "$tmp/phases.tsv" "$tmp/"*.time.txt "$output/"
  return "$status"
}
cat > "$tmp/metadata.py" <<'PY'
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

handoff = Path('target/criticalpath-handoff')
archives = ('check-workspace.tar.gz', 'check-registry.tar.gz')


def digest(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def identity():
    return {
        'source_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        'lock_sha256': digest(Path('Cargo.lock')),
        'image': os.environ['BUILDKITE_CRITICALPATH_IMAGE'],
    }


def archive_metadata():
    return {name: {'sha256': digest(handoff / name), 'size': (handoff / name).stat().st_size}
            for name in archives}


mode = sys.argv[1]
if mode == 'create':
    manifest = dict(identity(), producer_checkout_path=str(Path.cwd()), archives=archive_metadata())
    (handoff / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
elif mode == 'verify':
    manifest = json.loads((handoff / 'manifest.json').read_text())
    for key, value in identity().items():
        if manifest[key] != value:
            raise SystemExit('Handoff identity mismatch: ' + key)
    if not isinstance(manifest['producer_checkout_path'], str) or not manifest['producer_checkout_path']:
        raise SystemExit('Missing producer checkout path')
    if manifest['archives'] != archive_metadata():
        raise SystemExit('Handoff archive checksum/size mismatch')
elif mode == 'evidence':
    manifest = json.loads((handoff / 'manifest.json').read_text())
    profile = Path('target/ci')
    fingerprint = profile / '.fingerprint'
    evidence = {
        'producer_checkout_path': manifest['producer_checkout_path'],
        'consumer_checkout_path': str(Path.cwd()),
        'target_ci_nonempty': profile.is_dir() and not profile.is_symlink() and any(profile.iterdir()),
        'target_ci_fingerprint_exists': fingerprint.is_dir(),
        'note': 'Different checkout paths may invalidate Rust fingerprints; restored files do not prove reuse.',
    }
    Path('target/buildkite-demo/criticalpath-artifacts/restore-evidence.json').write_text(
        json.dumps(evidence, indent=2) + '\n')
    if not evidence['target_ci_nonempty'] or not evidence['target_ci_fingerprint_exists']:
        raise SystemExit('Restored target/ci or .fingerprint is missing')
PY

if [[ $mode == pack ]]; then
  git diff --exit-code HEAD -- >/dev/null
  # Cache archives dereference hosted volume symlinks, while the separate
  # tracked-source pass preserves source symlinks and timestamps. Exclude the
  # dev profile because xtask embeds its producer checkout path at compile time.
  # shellcheck disable=SC2016 # Positional parameters belong to the child shell.
  phase pack bash -euo pipefail -c '
    git ls-files -z | "$1" --format=posix --null -T - -cf "$2/check-workspace.tar"
    "$1" --dereference --anchored --exclude="target/.criticalpath-staging.*" \
      --exclude="target/buildkite-demo" --exclude="target/debug" \
      -rf "$2/check-workspace.tar" target
    gzip -1 "$2/check-workspace.tar"
    "$1" --dereference -C "$CARGO_HOME" --anchored --no-wildcards-match-slash \
      --exclude="registry/src/*/*/false" -cf - registry | gzip -1 > "$2/check-registry.tar.gz"
  ' _ "$tar_bin" "$tmp"
  mkdir -p "$handoff"
  phase publish mv "$tmp/check-workspace.tar.gz" "$tmp/check-registry.tar.gz" "$handoff/"
  phase manifest python3 "$tmp/metadata.py" create
  phase upload buildkite-agent artifact upload 'target/criticalpath-handoff/*'
else
  phase download buildkite-agent artifact download 'target/criticalpath-handoff/*' . \
    --step criticalpath-check --build "$BUILDKITE_BUILD_ID"
  # Both archives must pass verification before either is extracted.
  phase verify python3 "$tmp/metadata.py" verify
  # shellcheck disable=SC2016 # Positional parameters belong to the child shell.
  phase restore bash -euo pipefail -c '
    "$1" --keep-directory-symlink -xzf target/criticalpath-handoff/check-workspace.tar.gz
    mkdir -p "$CARGO_HOME"
    "$1" --keep-directory-symlink -C "$CARGO_HOME" -xzf target/criticalpath-handoff/check-registry.tar.gz
  ' _ "$tar_bin"
  phase source bash -c 'git diff --exit-code HEAD -- > /dev/null'
  phase identity python3 "$tmp/metadata.py" verify
  phase evidence python3 "$tmp/metadata.py" evidence
fi
