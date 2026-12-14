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

## Results: December 14, 2026

[Build 13](https://buildkite.com/owen-mehegan-1/datafusion-hosted-ci-demo/builds/13) passed both counterbalanced jobs. Four fresh compilations and eight test-only runs completed with the same source, image, and test scope. No hosted cache volume was attached.

| Phase                               | Four threads                                    | Eight threads                                   | Reduction in mean wall time |
| ----------------------------------- | ----------------------------------------------- | ----------------------------------------------- | --------------------------- |
| Fresh instrumented compilation      | 167.5 seconds mean, 163.7–171.2 range, 2 trials | 107.5 seconds mean, 105.5–109.4 range, 2 trials | 36%                         |
| Test execution with fresh artifacts | 133.1 seconds mean, 132.4–134.6 range, 4 trials | 101.3 seconds mean, 100.3–102.1 range, 4 trials | 24%                         |

Each within-binary-set test comparison showed a 23–25% reduction. The compilation result held in both orders: 171.2 versus 109.4 seconds in the four-first job, and 163.7 versus 105.5 seconds in the eight-first job. Report generation took another 13.8–14.3 seconds per run at eight threads and is excluded from the table.

The test runs each reported 14,073 passing libtest tests and 15 ignored tests, plus completion of all 316 SQLLogicTest files. Each test phase emitted 577 fresh compiler-artifact records, zero nonfresh records, and a successful build-finished record. Each fresh compilation emitted 577 nonfresh records. SQLLogicTest logged available parallelism and test-thread counts of four and eight as expected. All eight coverage reports were nonempty.

### What the CPU traces show

Fresh compilation averaged 3.90 process CPU equivalents under the four-thread condition and 7.00 under the eight-thread condition. Machine counters showed the selected CPUs at least 85% busy for about 93% and 82% of compilation time, respectively. Compilation was strongly CPU-limited over most of these runs.

Tests averaged 3.15 and 4.65 process CPU equivalents. At eight threads, the selected CPUs were at least 85% busy for about 25% of test time, while activity fell below two busy CPUs for about 21%. Parallel bursts and lightly parallel periods occurred throughout the run. The lower average does not mean extra threads were useless: eight threads still finished the same tests about 24% sooner. These measurements do not identify the causes of the lightly parallel periods.

![CPU activity during compilation and tests](scaling-timelines.svg)

The chart shows the four-first job. Both test panels use the binaries compiled under the eight-thread condition. Each panel has its own elapsed-time scale. Busy CPU counts come from all eight machine CPU counters, including activity outside the measured process tree. Process CPU averages above come from child resource accounting, not the chart.

### Interpretation and evidence

Enabling both SMT siblings provided a substantial benefit, especially for compilation, but not a twofold improvement. This does not prove wasted compute in the existing GitHub Actions configuration, predict the performance of a separate four-vCPU machine, or establish Buildkite cost savings. Both affinity conditions occupied the same eight-vCPU machine. Larger machines may help compilation, but their benefit remains unmeasured; extending every test job to more CPUs is not justified by these results alone.

The DataFusion Rust source remains at baseline `7869e46db3afde840a4f09f7685a7c4c54d39e11`. Build 13 checked out demo commit `b1c342c9d053f5fa4b5296d455083c552a735988` and installed the experimental scripts before they were committed. SHA-256 fingerprints from both jobs match the script bytes committed in `5f4123d36`. Both jobs used Rust 1.99.1, cargo-llvm-cov 0.9.4, and image `nscr.io/65hva51b3pbn0/datafusion-demo@sha256:890a56826b565629f69fdcfc1478c78a2db05cc84b38d56d44e09616767f4904`.

The job artifacts contain every command log, GNU time report, freshness check, Codecov report, and sampled timeline under `target/buildkite-demo/scaling/`. Artifact names repeat across the two jobs, so download them into separate directories. Build 12 is the successful hosted smoke check. The separate all-features Clippy job in build 11 passed; that build as a whole did not pass because its superseded smoke job was canceled. The 57 Python contract tests passed on Linux, including real taskset/GNU-time integration with stub Cargo.

These results are exploratory: two machines, two compilation observations per condition, and four test observations per condition. Fresh target directories do not imply cold host or page caches. Setup, downloads, checkout, queueing, and artifact upload are excluded. No cross-provider speed or reliability comparison was controlled here. The normal manual pipeline configuration was restored after scheduling the experiment.
