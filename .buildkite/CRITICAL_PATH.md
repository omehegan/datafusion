<!--
SPDX-License-Identifier: Apache-2.0
SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements
-->

# Critical-path go/no-go experiment

This is a bounded Linux prototype, not a complete DataFusion pipeline. It asks whether the hosted-agent demonstration offers enough benefit beyond straightforward Actions dependency cleanup to justify completing the migration.

## Scope

`criticalpath.py` schedules six jobs: the workspace check producer, workspace and SQLLogicTest coverage, all 20 DataFusion feature checks, all four Substrait feature checks, doctests, and both Clippy passes. Commands use the current workflow's xtasks, compiler flags, and pinned Rust toolchain. The prepared image includes the required coverage tools and native dependencies. Coverage reports remain artifacts rather than being sent to Codecov; publication integration is outside this experiment.

The two feature-check jobs retain their dependency on the workspace check. Its same-build handoff contains tracked source with preserved timestamps, Cargo check outputs, and the Cargo registry. Native artifacts, not cache volumes, provide this handoff. Each consumer verifies source revision, lockfile, image, archive sizes, and SHA-256 digests before restoring. The trusted-fork prototype fails on a missing handoff instead of using Actions' best-effort download fallback. Its archives use gzip level 1 rather than Actions' ZIP level 1 wrapper. The dev-profile `target/debug` directory is excluded because the xtask executable embeds its compilation checkout path; each fresh consumer builds that helper locally. All CI-profile check outputs remain in the handoff. Restored files do not prove Cargo reused all outputs, especially when checkout paths differ between workers.

Coverage, Clippy, and the producer have separate best-effort cache volumes, matching their Actions Rust-cache steps (the Clippy cache restore is inside a parallel step group). Doctests and the feature consumers have no persistent volume, matching the absence of a Rust-cache step in those Actions jobs. Consumer artifacts still supply dependencies. No volume is treated as a reliable same-build transfer. The concurrency limit is six, rather than the initial demo's two; actual scheduling and provisioning delays remain part of the measurement. Run trials serially because that limit applies across builds.

Generate a manual pipeline with:

```bash
python3 .buildkite/criticalpath.py \
  --image REGISTRY/IMAGE@sha256:DIGEST \
  --cache-epoch criticalpath-v1
```

Use `--dag cleaned` (the default) to start coverage, doctests, and Clippy independently. `--dag gated` preserves their original producer dependency as a same-platform control. Both modes retain the two real consumer dependencies. `--cache off` disables volumes, and a new cache epoch selects a separate namespace. Changing an epoch does not prove the host or OS page cache is cold.

## Baseline and decision rule

The full historical Rust merge-group run [49200600478](https://github.com/apache/datafusion/actions/runs/49200600478) took 503 seconds from first job creation to final job completion. Its critical path was the workspace check followed by coverage. Both the historical workflow and this prototype use DataFusion source baseline `7869e46db3afde840a4f09f7685a7c4c54d39e11`.

Removing only the unnecessary dependencies does not save the producer's entire duration: the real producer-to-DataFusion-feature path becomes the bottleneck. Replaying each historical job's execution time and creation-to-start delay gives 445 seconds, assuming sufficient capacity and unchanged contention. The corresponding zero-delay model is 402 seconds. These are models, not measurements of an optimized Actions workflow. The simple dependency cleanup therefore accounts for about 58 seconds, or 12%, of the original observation.

The useful screening target is approximately 20% below the 445-second cleaned model, or 356 seconds including provisioning, checkout, setup, artifacts, and finalization. A better time than the original 503 seconds alone does not pass this gate. Even a pass would be a reason to seek a controlled comparison, not proof of a provider advantage: most heavy historical jobs requested 16 CPUs, this prototype uses eight, and hardware, caches, and concurrency are not matched.

Run one unseeded-namespace trial and a repeat, inspecting cache markers rather than assuming hits. If results remain promising, repeat and test a representative source change before expanding scope. If the unchanged-source repeats cannot show a substantial improvement beyond the cleaned model, stop rather than implementing the remaining workflow. A miss without restored cache evidence is inconclusive about warm performance, but is still relevant operational evidence.

Report build creation-to-completion time, dependency-ready-to-start delay, job execution, archive transfer, validation results, and allocated CPU-seconds separately. Downstream dependency waiting is not queueing. The six-job result is not full-workflow time-to-green: macOS, examples, benchmark checks, other feature checks, Extended, and additional required workflows remain outside the prototype. Cost and reliability advantages require separate evidence.

## Results: December 15, 2026

**Decision: stop the migration experiment at this gate.** The prototype works, but the complete trials did not show a substantial latency benefit beyond the modeled Actions cleanup. Completing the remaining workflow is not justified by the current evidence.

| Comparison                                           | Creation to completion |
| ---------------------------------------------------- | ---------------------- |
| Historical full Rust merge-group run                 | 503 seconds, 8m23s     |
| Actions dependency-cleanup model, not a measured run | 445 seconds, 7m25s     |
| Screening target: 20% below that model               | 356 seconds, 5m56s     |
| Buildkite six-job build 16                           | 465.5 seconds, 7m45.5s |
| Buildkite six-job build 17                           | 455.7 seconds, 7m35.7s |

Builds [16](https://buildkite.com/owen-mehegan-1/datafusion-hosted-ci-demo/builds/16) and [17](https://buildkite.com/owen-mehegan-1/datafusion-hosted-ci-demo/builds/17) passed all six jobs, serially, at commit `6175eaddd0ba9edf0f294023da22b5366fc9a702`. They used the same image, source, queue, cache names, and commands. Build durations include initial provisioning, checkout, setup, artifact transfer, and finalization. Coverage finished last in both builds. This subset finishing before the historical full workflow is not evidence of a full-pipeline speed advantage, and neither run beat even the cleaned model.

### Job-level observations

These are job start-to-finish durations, excluding dependency waiting and pre-start provisioning. Hardware and cache contents are not matched across providers. Most historical jobs requested 16 CPUs; every Buildkite job requested eight. The historical check producer requested eight.

| Job                               | Historical Actions | Build 16 | Build 17 |
| --------------------------------- | ------------------ | -------- | -------- |
| Check producer, including handoff | 116s               | 90.8s    | 95.4s    |
| Workspace and SLT coverage        | 349s               | 446.2s   | 441.2s   |
| Doctests                          | 249s               | 176.7s   | 155.2s   |
| Both Clippy passes                | 248s               | 233.6s   | 233.6s   |
| All DataFusion feature checks     | 286s               | 184.7s   | 175.1s   |
| All Substrait feature checks      | 201s               | 143.6s   | 143.9s   |

The artifact-dependent branches and doctests were encouraging, but coverage determined overall latency. The feature-check branch finished about 305–311 seconds after build creation. Coverage required about 441–446 seconds within its job, including 43–46 seconds of test-data initialization. Both new coverage commands together took 389–390 seconds, excluding setup. The earlier, shorter coverage command times did not reproduce in this prototype; these observations do not establish the cause.

Native handoff uploads took about 1.8 seconds after 12.5–13.1 seconds of archive creation. Each consumer downloaded the archives in 3.7–4.3 seconds and extracted them in 7.0–7.8 seconds, with additional checksum and source validation. This is useful evidence that native artifacts work well for this handoff, but it did not produce a sufficient overall improvement.

All cached workloads reported no previous success marker in builds 15, 16, and 17, despite identical cache names across the trials. The logs confirm volume mounts, not restored contents. The serial repeats therefore cannot be labeled confirmed warm-cache trials. This leaves warm performance unresolved and prevents a controlled comparison with the historical producer's known cache hit. It also means repeatable cache reuse was not demonstrated by the configuration tested here.

The nominal allocation proxy for the six jobs was about 10,206 and 9,955 vCPU-seconds on Buildkite, versus 22,256 in the historical six matching Actions jobs. This is requested vCPUs multiplied by job execution duration, not billing or physical CPU consumption. It excludes pre-start instance time, uses unmatched hardware, and does not show what right-sized Actions jobs would achieve. It remains an efficiency lead to investigate, not a demonstrated cost or migration benefit.

### Validation and limits

Both complete trials ran all 20 DataFusion feature variants, all four Substrait variants, both coverage passes, both Clippy passes, and doctests. Each workspace coverage pass reported 14,073 passing libtest tests and 15 ignored tests. Doctests reported 461 passes and 76 ignored tests. Both coverage reports in each build were nonempty. Artifact manifests matched the source revision, lockfile, image, sizes, and hashes, and both consumers verified restored CI-profile outputs and fingerprints. This verifies successful restoration, not complete compiler reuse.

Build [15](https://buildkite.com/owen-mehegan-1/datafusion-hosted-ci-demo/builds/15) exposed a prototype portability bug: the transferred xtask binary embedded the producer's checkout path. The artifact download and validation succeeded, but both feature jobs then tried to enter that missing path. Excluding dev-profile outputs from the handoff fixed the issue without changing DataFusion's Rust source. Build 15 is not an all-green timing observation or a DataFusion test failure.

Build [14](https://buildkite.com/owen-mehegan-1/datafusion-hosted-ci-demo/builds/14) passed the exact required all-features Clippy command, formatting, and 75 Linux Python tests. The subsequent xtask-exclusion regression brings the Python suite to 76 tests; its ten artifact tests passed separately under Linux. ShellCheck, Bash syntax, documentation formatting, and native pipeline parsing passed. The full `dev/rust_lint.sh` suite was not run.

No small-source-change trial or complete workflow port was attempted after the gate failed. Better cache delivery, test-data reuse, different coverage orchestration, or larger machines could change the outcome, but those are unproven next hypotheses rather than benefits established by this experiment. The current recommendation is not to invest further without a new, specific reason to expect a migration benefit. The normal manual pipeline configuration is restored; automatic triggers, commit-status publishing, GitHub Actions on the fork, and upstream repository settings are unchanged.
