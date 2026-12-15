<!--
SPDX-License-Identifier: Apache-2.0
SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements
-->

# Initial hosted-agent results

These exploratory measurements were collected on December 14, 2026. The shadow pipeline works, but they do not establish a repeatable overall CI speed advantage over DataFusion's existing configuration.

The December 15 [critical-path follow-up](CRITICAL_PATH.md#results-december-15-2026) did not meet the go/no-go target beyond a modeled Actions dependency cleanup. The current recommendation is to stop the migration experiment rather than extend it to the full workflow. The observations below are the initial findings, not evidence overriding that decision.

## Scope and validation

The source baseline is Apache DataFusion commit `7869e46db3afde840a4f09f7685a7c4c54d39e11`. The fork's `buildkite-hosted-demo` branch changes only `.buildkite/` files. All Buildkite workloads used Linux AMD64 agents with 8 vCPU and 32 GB RAM, with at most two workloads running concurrently.

Successful runs include workspace compilation, both workspace and SQLLogicTest coverage passes, CLI integration, formatting, and both Clippy passes. Both coverage reports were published as artifacts. The first coverage run reported 14,073 passing libtest tests and 15 ignored tests, in addition to the custom SQLLogicTest output. The CLI run reported 120 passing tests across three binaries, with storage integration enabled and a successful RustFS pre-pull. Successful harness output alone does not rule out every helper-level early return.

The supporting scripts have 35 passing contract tests, plus passing ShellCheck, Bash syntax, pipeline parsing, Rust formatting, documentation formatting, and the repository's exact required all-features Clippy command. The full `dev/rust_lint.sh` suite and the separate Extended workflow were not run. This is not a complete migration of DataFusion's CI.

## Command timings

| Workload                             | Buildkite observations, 8 CPU                                          | Existing GHA reference                     |
| ------------------------------------ | ---------------------------------------------------------------------- | ------------------------------------------ |
| Workspace check                      | 39–66 seconds in regular pipeline runs; initial cold check 103 seconds | 32–44 seconds, 8 CPU, confirmed cache hits |
| Workspace plus SQLLogicTest coverage | 4m36s–5m08s across three runs                                          | 4m47s, 16 CPU                              |
| CLI tests                            | 49–73 seconds across three runs                                        | 72 seconds, 16 CPU                         |
| Both Clippy passes                   | 2m55s–2m58s across two runs                                            | 1m42s, 16 CPU                              |

These are command times, not complete build durations. Buildkite measurements use GNU time; GHA references use step timestamps. They exclude queueing, agent startup, checkout, test-data setup, and artifact upload. The historical GHA jobs used ASF infrastructure through Runs-On, not standard GitHub-hosted runners. Their hardware and cache contents were not controlled to match ours.

The most promising observation is that coverage took roughly the same wall time with half the configured CPUs. CLI commands were also faster in the repeat runs. Clippy was slower on the smaller Buildkite agents. These samples justify further measurement, not a general performance or cost claim.

## Cache and setup findings

Workload-specific volumes improved workspace checking and CLI execution in some repeats, but coverage did not consistently improve. A restored success marker proved target-directory reuse in build 8 and the build 9 CLI job. Other repeats had no marker, so they cannot be described as confirmed warm hits. Cache attachment is not proof that all expected outputs were restored or reused.

The image-build path, registry image-reuse path, and prepared-image scheduling override all worked. The initial bootstrap failed because the image lacked protobuf include files. Adding `libprotobuf-dev` fixed that environment issue.

Full-history test-data submodule setup took about 42 seconds per test job. A shallow-fetch experiment increased it to about 77 seconds for these pinned revisions, so the final configuration restores the full-history command. A Git mirror or content-addressed test-data cache is a better next experiment than assuming shallow fetches are faster.

## Evidence and next steps

The subsequent [controlled CPU scaling experiment](SCALING.md#results-december-14-2026) separates fresh compilation, test execution, and coverage reporting on the same eight-vCPU machine. It measures SMT/affinity scaling rather than a cross-provider speed advantage.

- [Build 5: first complete four-workload run](https://buildkite.com/owen-mehegan-1/datafusion-hosted-ci-demo/builds/5).
- [Build 7: repeat run and image reuse](https://buildkite.com/owen-mehegan-1/datafusion-hosted-ci-demo/builds/7).
- [Build 8: prepared-image scheduling and restored cache marker](https://buildkite.com/owen-mehegan-1/datafusion-hosted-ci-demo/builds/8).
- [Build 9: all five selected workloads, including the slower shallow-fetch experiment](https://buildkite.com/owen-mehegan-1/datafusion-hosted-ci-demo/builds/9).
- [GHA merge-group reference at the same source revision](https://github.com/apache/datafusion/actions/runs/49200600478).
- [GHA main-push reference at the same source revision](https://github.com/apache/datafusion/actions/runs/49201606117).

Next, compare heavy workloads on 16 vCPU / 64 GB hosted agents, reduce repeated test-data downloads, and measure controlled incremental Rust changes and cache misses. Full workflow parity, test splitting, and broader reliability comparisons remain untested. Do not compare this five-workload demo's total duration with the full GHA Rust workflow as though their validation scopes matched.

The pipeline remains manual and non-gating. No upstream repository settings were changed, no upstream PR was opened, and the fork had no GitHub Actions runs at the end of the experiment.
