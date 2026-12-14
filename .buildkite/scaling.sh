#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

set -Eeuo pipefail

usage() {
  echo "Usage: bash $0 {4,8|8,4} (BUILDKITE_SCALING_SMOKE=1: one datafusion-common compile)" >&2
  exit 2
}
[[ $# == 1 ]] || usage
case "$1" in 4,8|8,4) ;; *) usage ;; esac
ORDER=$1
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
cd "$ROOT"
OUTPUT="$ROOT/target/buildkite-demo/scaling"
BUILD="$ROOT/target/scaling-build"
mkdir -p "$OUTPUT"
# A retry must never publish a previous attempt's reports or measurements.
find "$OUTPUT" -maxdepth 1 -type f -delete
phase_log=''
on_error() {
  local status=$?
  trap - ERR
  echo "Scaling failed (exit $status); phase log: ${phase_log:-none}" >&2
  if [[ -n "$phase_log" && -f "$phase_log" ]]; then tail -n 100 "$phase_log" >&2; fi
  exit "$status"
}
trap on_error ERR

# Kept in one heredoc so contract tests can exercise the production parsers.
scaling_helper() {
  python3 - "$@" <<'SCALING_PY'
import hashlib
import json
import os
from pathlib import Path
import sys


def cpu_list(text):
    result = set()
    for part in text.strip().split(','):
        bounds = list(map(int, part.split('-')))
        if len(bounds) == 1:
            result.add(bounds[0])
        elif len(bounds) == 2 and bounds[0] <= bounds[1]:
            result.update(range(bounds[0], bounds[1] + 1))
        else:
            raise ValueError('invalid sibling CPU list')
    return result


def topology(allowed, sys_cpu):
    allowed = sorted(allowed)
    if len(allowed) != 8 or len(set(allowed)) != 8:
        raise ValueError('exactly eight allowed logical CPUs are required')
    cores = {}
    records = []
    for cpu in allowed:
        directory = Path(sys_cpu) / f'cpu{cpu}' / 'topology'
        package = int((directory / 'physical_package_id').read_text())
        core = int((directory / 'core_id').read_text())
        siblings = sorted(cpu_list((directory / 'thread_siblings_list').read_text()))
        if package < 0 or core < 0:
            raise ValueError('physical package/core IDs must be known')
        cores.setdefault((package, core), []).append(cpu)
        records.append(dict(cpu=cpu, physical_package_id=package, core_id=core,
                            thread_siblings=siblings))
    if len(cores) != 4 or any(len(cpus) != 2 for cpus in cores.values()):
        raise ValueError('expected four physical cores, each with two allowed siblings')
    for record in records:
        key = record['physical_package_id'], record['core_id']
        if record['thread_siblings'] != cores[key]:
            raise ValueError('allowed CPUs must contain both and only the two hardware siblings')
    return dict(allowed=allowed, cpus_4=sorted(min(cpus) for cpus in cores.values()),
                cpus_8=allowed, logical_cpus=records)


def freshness(log, require_fresh):
    artifacts = []
    finished = []
    malformed = 0
    for line in log.splitlines():
        # Cargo/test diagnostics are interleaved with JSON on the merged log.
        if not line.startswith('{'):
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            malformed += 1
            continue
        if not isinstance(message, dict):
            continue
        if message.get('reason') == 'compiler-artifact':
            artifacts.append(message)
        elif message.get('reason') == 'build-finished':
            finished.append(message.get('success'))
    not_fresh = sum(message.get('fresh') is not True for message in artifacts)
    valid = (bool(artifacts) and finished == [True] and malformed == 0
             and (not require_fresh or not_fresh == 0))
    return dict(valid=valid, require_fresh=require_fresh, artifact_count=len(artifacts),
                nonfresh_artifact_count=not_fresh, build_finished=finished,
                malformed_json_lines=malformed)


if __name__ == '__main__':
    mode, *args = sys.argv[1:]
    if mode == 'topology':
        if sys.platform != 'linux' or not hasattr(os, 'sched_getaffinity'):
            raise RuntimeError('CPU scaling requires Linux sched_getaffinity')
        result = topology(os.sched_getaffinity(0), '/sys/devices/system/cpu')
        Path(args[0]).write_text(json.dumps(result, indent=2) + '\n')
        for key in ('cpus_4', 'cpus_8'):
            print(','.join(map(str, result[key])))
    elif mode == 'freshness':
        log, output, kind = args
        result = freshness(Path(log).read_text(errors='replace'), kind == 'test')
        Path(output).write_text(json.dumps(result, indent=2) + '\n')
        if not result['valid']:
            raise RuntimeError(f'Cargo artifact validation failed: {result}')
    elif mode == 'paths':
        expected = Path(args[0]).resolve()
        for name in ('CARGO_LLVM_COV_TARGET_DIR', 'CARGO_LLVM_COV_BUILD_DIR'):
            value = os.environ.get(name)
            if not value or not Path(value).is_absolute() or Path(value).resolve() != expected:
                raise RuntimeError(f'{name} does not resolve to the fixed scaling build directory')
    elif mode == 'data-path':
        print(Path(args[0]).resolve())
    elif mode == 'hashes':
        for name in args:
            print(hashlib.sha256(Path(name).read_bytes()).hexdigest(), name)
    else:
        raise ValueError(f'unknown helper mode: {mode}')
SCALING_PY
}

reset_runtime() {
  local name
  # show-env appends instrumentation flags, so never reuse a sourced environment.
  for name in ${!CARGO_LLVM_COV_@} ${!CARGO_TARGET_@}; do
    case "$name" in CARGO_LLVM_COV_*|*_RUSTFLAGS) unset "$name" ;; esac
  done
  unset RUSTC RUSTC_WRAPPER RUSTC_WORKSPACE_WRAPPER RUSTC_WORKSPACE_WRAPPER_ARGS \
    __CARGO_LLVM_COV_RUSTC_WRAPPER __CARGO_LLVM_COV_RUSTC_WRAPPER_RUSTFLAGS \
    __CARGO_LLVM_COV_RUSTC_WRAPPER_CRATE_NAMES \
    LLVM_PROFILE_FILE LLVM_PROFILE_FILE_NAME LLVM_COV LLVM_PROFDATA \
    LLVM_COV_FLAGS LLVM_PROFDATA_FLAGS RUSTDOCFLAGS \
    CARGO_ENCODED_RUSTFLAGS CARGO_ENCODED_RUSTDOCFLAGS \
    CARGO_BUILD_RUSTFLAGS CARGO_BUILD_RUSTDOCFLAGS CARGO_BUILD_BUILD_DIR \
    CARGO_BUILD_JOBS RUST_TEST_THREADS
  export RUST_BACKTRACE=1 RUSTFLAGS='-C debuginfo=line-tables-only'
  export CARGO_INCREMENTAL=0 CARGO_HTTP_MULTIPLEXING=false
  export CARGO_NET_RETRY=10 CARGO_HTTP_RETRY=10
  export CARGO_TARGET_DIR="$BUILD"
}

logged() {
  local name=$1
  shift
  phase_log="$OUTPUT/$name.log"
  echo "--- $name"
  "$@" > "$phase_log" 2>&1
}

measured() {
  local name=$1 cpus=$2
  shift 2
  phase_log="$OUTPUT/$name.log"
  python3 "$ROOT/.buildkite/measure.py" --output "$OUTPUT/$name" --cpus "$cpus" -- "$@"
}

reset_runtime
phase_log="$OUTPUT/topology.log"
scaling_helper topology "$OUTPUT/topology.json" > "$OUTPUT/cpu-sets.txt" 2> "$phase_log"
mapfile -t cpu_sets < "$OUTPUT/cpu-sets.txt"
cpus4=${cpu_sets[0]}
cpus8=${cpu_sets[1]}
# Cargo changes directories for individual crates. Preserve overrides, but make
# relative values absolute before any command can change the working directory.
export ARROW_TEST_DATA
ARROW_TEST_DATA=$(scaling_helper data-path "${ARROW_TEST_DATA:-$ROOT/testing/data}")
export PARQUET_TEST_DATA
PARQUET_TEST_DATA=$(scaling_helper data-path "${PARQUET_TEST_DATA:-$ROOT/parquet-testing/data}")

scope=(--profile ci --exclude datafusion-examples --exclude ffi_example_table_provider
  --exclude datafusion-cli --workspace --lib --tests --bins --features
  'serde,avro,json,backtrace,integration-tests,parquet_encryption,substrait')
IFS=, read -r -a compile_order <<< "$ORDER"
test_order=("${compile_order[1]}" "${compile_order[0]}")
if [[ ${BUILDKITE_SCALING_SMOKE:-0} == 1 ]]; then
  scope=(--profile ci -p datafusion-common --lib)
  compile_order=("${compile_order[0]}")
else
  # No --remote: use only the submodule revisions pinned by this checkout.
  logged submodules git submodule update --init --recursive
  [[ -d "$ARROW_TEST_DATA" && -d "$PARQUET_TEST_DATA" ]]
fi
logged fetch cargo fetch --locked
phase_log="$OUTPUT/fingerprint.log"
{
  date -u '+%Y-%m-%dT%H:%M:%SZ'
  uname -a
  printf 'source_sha='; git rev-parse HEAD
  git status --porcelain
  git submodule status --recursive
  rustc -vV
  cargo --version
  cargo llvm-cov --version
  printf 'compile_order=%s\nsmoke=%s\n' "$ORDER" "${BUILDKITE_SCALING_SMOKE:-0}"
  printf 'scope='; printf ' %q' "${scope[@]}"; printf '\n'
  printf '%s\n' 'report_timing=separate, always 8 CPUs; not a 4-vs-8 comparison'
  scaling_helper hashes Cargo.lock rust-toolchain.toml xtask/src/ci_steps.rs \
    .github/actions/setup-rust-runtime/action.yaml .buildkite/run.sh \
    .buildkite/scaling.sh .buildkite/test_scaling.py .buildkite/measure.py
} > "$OUTPUT/fingerprint.txt" 2> "$phase_log"

for compile_cpu in "${compile_order[@]}"; do
  # Each condition starts with fresh dependencies and workspace artifacts at
  # exactly the same path. The parent never sources coverage instrumentation.
  (
    reset_runtime
    rm -rf "$BUILD"
    phase_log="$OUTPUT/show-env-$compile_cpu.log"
    echo "--- show-env-$compile_cpu"
    cargo llvm-cov show-env --sh > "$OUTPUT/show-env-$compile_cpu.sh" 2> "$phase_log"
    # shellcheck disable=SC1090 # Generated by the pinned cargo-llvm-cov binary.
    source "$OUTPUT/show-env-$compile_cpu.sh"
    scaling_helper paths "$BUILD"
    if [[ "$compile_cpu" == 4 ]]; then compile_cpus=$cpus4; else compile_cpus=$cpus8; fi
    measured "compile-$compile_cpu" "$compile_cpus" cargo test "${scope[@]}" \
      --no-run --message-format=json-render-diagnostics --locked --offline
    scaling_helper freshness "$phase_log" "$OUTPUT/compile-$compile_cpu.freshness.json" compile
    for test_cpu in "${test_order[@]}"; do
      name="compile-$compile_cpu-test-$test_cpu"
      logged "$name-clean" cargo llvm-cov clean --profraw-only
      if [[ "$test_cpu" == 4 ]]; then test_cpus=$cpus4; else test_cpus=$cpus8; fi
      measured "$name" "$test_cpus" cargo test "${scope[@]}" \
        --message-format=json-render-diagnostics --locked --offline
      scaling_helper freshness "$phase_log" "$OUTPUT/$name.freshness.json" test
      report="$OUTPUT/$name.codecov.json"
      measured "$name-report" "$cpus8" cargo llvm-cov report --profile ci \
        --codecov --output-path "$report" --offline
      [[ -s "$report" ]]
    done
  )
done
# Retain failed builds for diagnosis; remove only after all required phases pass.
rm -rf "$BUILD"
echo 'Scaling experiment complete.'
