<!--
SPDX-License-Identifier: Apache-2.0
SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements
-->

# DataFusion hosted CI demo

This is a non-gating Linux AMD64 shadow pipeline for a controlled fork. It runs selected DataFusion checks on Buildkite hosted agents without changing GitHub Actions, required checks, or Apache's repository settings. It is not a complete replacement for the Rust and Extended workflows.

## Setup

Create a native Buildkite pipeline connected to the fork and assign it to a cluster with Linux AMD64 hosted queues:

- `linux-hosted`: 8 vCPU and 32 GB RAM for workspace checks and image preparation.
- `datafusion-large`: 16 vCPU and 64 GB RAM for coverage, Clippy, and integration tests.

The pipeline's initial command is:

```bash
buildkite-agent pipeline upload .buildkite/pipeline.yml
```

Disable automatic branch, pull request, fork, tag, and merge-group builds in the pipeline's GitHub settings. Keep commit-status publishing disabled. Do not add a repository webhook for this demo. Branch builds can remain disabled when creating manual builds through the API with `ignore_pipeline_branch_filters: true`.

For example, replace `COMMIT_SHA` with the full commit containing this directory:

```bash
bk api --org owen-mehegan-1 --method POST \
  /pipelines/datafusion-hosted-ci-demo/builds --data '{
    "commit": "COMMIT_SHA",
    "branch": "buildkite-hosted-demo",
    "message": "🤖 Run DataFusion hosted CI demo",
    "ignore_pipeline_branch_filters": true,
    "env": {
      "BUILDKITE_DEMO_WORKLOADS": "fmt,check",
      "BUILDKITE_DEMO_CACHE_EPOCH": "trial-1"
    }
  }'
```

The initial default-agent job generates an image-build step. That step builds or reuses an image in the cluster's internal registry, resolves its digest, and uploads the selected workload steps. Workloads share a pipeline-scoped concurrency limit of two. They do not wait for the workspace check before starting.

For repeated measurements, set `BUILDKITE_DEMO_IMAGE` to the digest-pinned reference in the image step's `image.txt` artifact. The initial uploader then schedules workloads directly, avoiding another image-inspection job. The reference must belong to the current cluster's registry or a public registry. Remove this override when updating the Dockerfile.

The Dockerfile pins the Rust base image by digest and verifies the coverage tool download. Debian packages are resolved when the image is first built. Repeated runs reuse the published image for the same Dockerfile, so the workload image stays constant within an experiment. Update the Dockerfile to select a new image and refresh its packages.

## Workloads

| Workload              | Validation                                                                                  |
| --------------------- | ------------------------------------------------------------------------------------------- |
| `fmt`                 | Rust formatting and a clean tracked worktree                                                |
| `check`               | The existing workspace check xtask, including `--locked`                                    |
| `coverage`            | Workspace and SQLLogicTest coverage, followed by cleanliness and report checks              |
| `clippy`              | Both passes in the existing Clippy script                                                   |
| `cli`                 | CLI tests with storage integration enabled and RustFS pre-pull                              |
| `compliance-clippy`   | The exact all-targets, all-features command required by the repository's agent instructions |
| `extended-validation` | The extended workspace test command required by the repository's agent instructions         |

`BUILDKITE_DEMO_WORKLOADS` selects a comma-separated list and defaults to `fmt,check`. Coverage explicitly uses `--coverage` with both current xtask commands. The CLI workload does not inherit the compiler flags from the container-based GitHub jobs. Test workloads initialize test-data submodules at their recorded commits.

The CLI tests need a working Docker daemon and reachable container ports. Inspect their output for skipped storage tests, even when the command passes. Coverage reports are stored as artifacts, not uploaded to Codecov. This demo does not configure Test Engine collection or automatic test splitting.

`BUILDKITE_DEMO_QUEUE` and `BUILDKITE_DEMO_LARGE_QUEUE` override generated step queues. The initial uploader still uses `linux-hosted`, as configured in `pipeline.yml`.

## Cache experiments

`BUILDKITE_DEMO_CACHE=volume` is the default. Each compilation workload has its own hosted cache volume containing `target`, Cargo's registry directory, and Cargo's Git database. The whole Cargo home is not cached because it can contain credentials. Formatting does not use a volume.

Volume names include the workload, platform, toolchain, lockfile, image digest, and `BUILDKITE_DEMO_CACHE_EPOCH`. To compare an unseeded run with a warm candidate, choose a new epoch for the first run and repeat it for the second. `BUILDKITE_DEMO_CACHE=off` disables volume attachment and does not seed a later run.

Volumes are best-effort snapshots, not guaranteed storage or a live shared directory. A successful job publishes its snapshot; a failed job does not. Check the hosted-agent logs for actual cache attachment before calling a run warm. A volume hit also does not guarantee that Cargo reuses every build output. Checkout paths and source timestamps can invalidate workspace artifacts.

This configuration is only for trusted, manually selected fork commits. Do not enable arbitrary contributor builds against these writable caches or the image-publishing step. A public-project rollout needs separate trust boundaries and externally enforced credentials and cache policies.

## Measurements and local checks

The [critical-path go/no-go experiment](CRITICAL_PATH.md) adds a separately scheduled six-job prototype with verified artifact handoffs. It evaluates improvement beyond an explicitly modeled Actions dependency cleanup before investing in full workflow parity.

The separate [CPU scaling experiment](SCALING.md) measures compilation, test execution, and reporting under topology-aware four- and eight-thread affinity limits on the same hosted machine. It is manually scheduled and does not change the normal workload selector.

Each workload writes an allowlisted environment fingerprint, per-command GNU time reports, and exit statuses under `target/buildkite-demo/WORKLOAD/`. A successful workload also saves a marker in `target/.buildkite-demo-cache/`. Later runs copy a restored marker to the artifacts as evidence of previous successful work in that target directory. Marker presence does not establish that every relevant cached file was restored, and absence does not prove a volume miss. Coverage also publishes both Codecov JSON reports. Failed commands keep their exit status, and artifact collection still runs through Buildkite's `artifact_paths` handling.

Use Buildkite job timestamps to include checkout, cache attachment, and finalization in job-level comparisons. The command reports alone exclude that overhead. Compare the same source revision and validation scope, distinguish seeded and unseeded runs, and report the queue size and cache state. GitHub runs using Runs-On are not standard GitHub-hosted runner baselines.

The generator and runner contract tests do not compile Rust or start Docker:

```bash
python3 -B -m unittest discover -s .buildkite -p 'test_*.py' -v
bash -n .buildkite/run.sh .buildkite/build-image.sh
shellcheck .buildkite/run.sh .buildkite/build-image.sh
```

These tests complement, rather than replace, the repository's required formatting, lint, and test checks.
