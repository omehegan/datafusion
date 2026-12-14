<!--
SPDX-License-Identifier: Apache-2.0
SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements
-->

# Hosted-agent CPU scaling experiment

This manual experiment separates instrumented compilation, test execution, and coverage reporting on an eight-vCPU, 32-GB Linux hosted agent. It does not change the normal demo pipeline or Apache's CI.

Run `bash .buildkite/scaling.sh 4,8` and `bash .buildkite/scaling.sh 8,4` in separate jobs using the same prepared image and source revision. The runner requires eight allowed logical CPUs arranged as four physical core IDs with two SMT siblings each. The four-CPU condition selects one sibling from each core. The eight-CPU condition uses both siblings. Memory, storage, and VM allocation remain unchanged, so this is an SMT/affinity comparison, not a comparison with a four-vCPU VM.

The runner initializes pinned test-data submodules and fetches dependencies before timing. Each compilation starts with an empty target directory at the same path. The instrumented Cargo scope matches the workspace coverage command in `xtask/src/ci_steps.rs`, with network access disabled during measurements. The separate SLT-only xtask is not repeated as its own workload. The experiment is not a measurement of the entire CI workflow.

For each compiled binary set, Cargo runs the tests at both CPU counts in reverse order of the compilation conditions. Test phases must emit compiler-artifact records, all marked fresh, and a successful build-finished record. This leaves Cargo orchestration and freshness-check overhead in test timings but rejects trials that compile Rust. Raw coverage profiles are cleared before each test run. Each run has a separate Codecov-format report, generated afterward at eight CPUs. Report timings are not a four-versus-eight comparison.

The two job orders counterbalance compilation order and test order. They do not eliminate OS page-cache effects, hosted-machine variation, thermal or frequency effects, or noise. Four compilation measurements and eight test measurements are exploratory evidence, not a statistical performance guarantee. No hosted cache volume is required, and no cross-job artifact reuse is assumed.

Set `BUILDKITE_SCALING_SMOKE=1` for one compilation of `datafusion-common` library tests followed by both affinity conditions and coverage reports. Smoke mode checks the measurement plumbing, not workspace performance, and skips test-data initialization.

Artifacts under `target/buildkite-demo/scaling/` include command logs, GNU time reports, Cargo freshness checks, topology, instrumentation settings, fingerprints, and one-second CPU-counter samples. Process CPU totals come from GNU time and child resource accounting. `/proc/stat` counters describe machine CPU activity, not isolated process activity. Optional cgroup counters have an explicitly uncertain scope. Interrupted runs can have incomplete accounting and must not be compared with completed runs.
