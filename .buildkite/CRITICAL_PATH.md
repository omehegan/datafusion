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
