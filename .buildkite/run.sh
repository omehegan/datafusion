#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

set -euo pipefail

usage() {
  echo "Usage: $0 {fmt|check|coverage|clippy|compliance-clippy|cli|extended-validation|doctest|datafusion-features|substrait-features}" >&2
  echo "Optional: BUILDKITE_DEMO_INIT_SUBMODULES=1, BUILDKITE_DEMO_PULL_RUSTFS=1 (CLI only)." >&2
  exit 2
}

[[ $# -eq 1 ]] || usage
workload=$1
case "$workload" in
  fmt|check|coverage|clippy|compliance-clippy|cli|extended-validation|doctest|datafusion-features|substrait-features) ;;
  *) usage ;;
esac

cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
output="target/buildkite-demo/$workload"
mkdir -p "$output"
cache_marker="target/.buildkite-demo-cache/$workload.txt"
if [[ -f "$cache_marker" ]]; then
  cp "$cache_marker" "$output/previous-cache-success.txt"
  echo 'A previous successful workload marker was restored; this does not establish an entire-volume cache hit.'
else
  rm -f "$output/previous-cache-success.txt"
  echo 'No previous successful workload marker was found; this does not establish an entire-volume cache miss.'
fi
# Do not let artifacts from a previous successful attempt describe a failed retry.
rm -f "$output"/*.time.txt "$output"/*.json
printf 'phase\texit_code\n' > "$output/phases.tsv"

# Match setup-rust-runtime, which the CLI workflow deliberately does not use.
case "$workload" in
  check|coverage|clippy|extended-validation|doctest|datafusion-features|substrait-features)
    export RUST_BACKTRACE=1
    export RUSTFLAGS='-C debuginfo=line-tables-only'
    export CARGO_INCREMENTAL=0
    export CARGO_HTTP_MULTIPLEXING=false
    export CARGO_NET_RETRY=10
    export CARGO_HTTP_RETRY=10
    ;;
esac

run_phase() {
  local phase=$1
  local status
  shift
  printf '\n--- %s\n' "$phase"
  printf ' %q' "$@"
  printf '\n'
  if /usr/bin/time -v -o "$output/$phase.time.txt" "$@"; then
    status=0
  else
    status=$?
  fi
  printf '%s\t%s\n' "$phase" "$status" >> "$output/phases.tsv"
  return "$status"
}

source_sha=$(git rev-parse HEAD)

# An explicit allowlist keeps Buildkite, registry, AWS, and Codecov secrets out
# of artifacts. Never collect the full environment or Cargo configuration.
{
  date -u '+%Y-%m-%dT%H:%M:%SZ'
  uname -a
  getconf _NPROCESSORS_ONLN
  if command -v lscpu >/dev/null 2>&1; then lscpu; fi
  if [[ -r /proc/meminfo ]]; then cat /proc/meminfo; fi
  if [[ -r /etc/os-release ]]; then cat /etc/os-release; fi
  df -h .
  printf 'source_sha=%s\n' "$source_sha"
  if [[ -f "$output/previous-cache-success.txt" ]]; then
    echo 'cache_marker_evidence=previous-cache-success.txt'
  else
    echo 'cache_marker_evidence=none'
  fi
  git status --porcelain
  git submodule status --recursive
  git hash-object Cargo.lock .github/workflows/rust.yml xtask/src/ci_steps.rs \
    .github/actions/setup-rust-runtime/action.yaml .buildkite/run.sh
  rustc -vV
  cargo --version
  for name in RUSTFLAGS RUSTDOCFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_ENCODED_RUSTDOCFLAGS \
    RUST_BACKTRACE CARGO_INCREMENTAL CARGO_BUILD_JOBS CARGO_TARGET_DIR \
    CARGO_HTTP_MULTIPLEXING CARGO_NET_RETRY CARGO_HTTP_RETRY \
    BUILDKITE_DEMO_INIT_SUBMODULES BUILDKITE_DEMO_PULL_RUSTFS; do
    printf '%s=%s\n' "$name" "${!name-}"
  done
} > "$output/fingerprint.txt"

case "$workload" in
  coverage|cli|extended-validation|doctest|clippy)
    if [[ ${BUILDKITE_DEMO_INIT_SUBMODULES:-0} == 1 ]]; then
      run_phase submodules git submodule update --init --recursive
    fi
    ;;
esac

case "$workload" in
  fmt)
    run_phase fmt cargo fmt --all
    run_phase fmt-check cargo fmt --all -- --check
    run_phase clean-worktree git diff --exit-code
    ;;
  check)
    run_phase check cargo xtask ci step check workspace
    ;;
  doctest)
    run_phase doctest cargo xtask ci step test doctest
    run_phase clean-worktree git diff --exit-code
    ;;
  datafusion-features)
    for variant in default no-default nested_expressions array_expressions avro backtrace \
      compression crypto_expressions datetime_expressions encoding_expressions \
      force_hash_collisions math_expressions parquet regex_expressions recursive_protection \
      serde sql string_expressions unicode_expressions parquet_encryption; do
      run_phase "$variant" cargo xtask ci step check datafusion "$variant"
    done
    ;;
  substrait-features)
    for variant in default no-default physical protoc; do
      run_phase "$variant" cargo xtask ci step check datafusion-substrait "$variant"
    done
    ;;
  coverage)
    # Remove stale producer outputs too: a successful but incomplete run must
    # not accidentally publish a report from an earlier checkout.
    rm -f target/codecov.json target/codecov-slt.json
    run_phase workspace cargo xtask ci step test workspace --coverage
    run_phase slt cargo xtask ci step test slt --coverage
    run_phase clean-worktree git diff --exit-code
    # shellcheck disable=SC2016 # Expanded by the child shell, not this shell.
    run_phase clean-untracked bash -euo pipefail -c '
      status="$(git status --porcelain | sed -e "/^?? false\\/$/d" -e "/^?? false$/d")"
      if [[ -n "$status" ]]; then
        printf "%s\n" "$status" >&2
        exit 1
      fi
    '
    # shellcheck disable=SC2016
    run_phase coverage-artifacts bash -euo pipefail -c '
      test -s target/codecov.json
      test -s target/codecov-slt.json
      cp target/codecov.json target/codecov-slt.json "$1/"
    ' bash "$output"
    ;;
  clippy)
    run_phase clippy ci/scripts/rust_clippy.sh
    ;;
  compliance-clippy)
    run_phase compliance-clippy cargo clippy --all-targets --all-features -- -D warnings
    ;;
  cli)
    if [[ ${BUILDKITE_DEMO_PULL_RUSTFS:-0} == 1 ]]; then
      # As in rust.yml, pre-pull failure is a warning; the tests retry it.
      if run_phase rustfs-pull ci/scripts/retry timeout 120 docker pull docker.io/rustfs/rustfs:1.0.0; then
        :
      else
        echo 'WARNING: Could not pre-pull RustFS; CLI tests will pull it themselves.' >&2
      fi
    fi
    run_phase cli cargo xtask ci step test cli
    run_phase clean-worktree git diff --exit-code
    ;;
  extended-validation)
    run_phase extended-validation env RUST_BACKTRACE=1 cargo test --profile ci \
      --exclude datafusion-examples --exclude datafusion-benchmarks --exclude datafusion-cli \
      --workspace --lib --tests --bins \
      --features avro,json,backtrace,extended_tests,recursive_protection,parquet_encryption
    ;;
esac

# Publish only after every required phase succeeds. Rename within the same
# directory so a failed write cannot replace the last successful marker.
mkdir -p "$(dirname "$cache_marker")"
marker_time=$(date -u '+%Y-%m-%dT%H:%M:%SZ')
marker_tmp=$(mktemp "$cache_marker.tmp.XXXXXX")
trap 'rm -f "$marker_tmp"' EXIT
{
  printf 'source_sha=%s\n' "$source_sha"
  printf 'utc_time=%s\n' "$marker_time"
  printf 'workload=%s\n' "$workload"
  if [[ -n ${BUILDKITE_JOB_ID:-} ]]; then
    printf 'buildkite_job_id=%q\n' "$BUILDKITE_JOB_ID"
  fi
} > "$marker_tmp"
mv -f "$marker_tmp" "$cache_marker"
