#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

"""Generate the bounded six-job Linux critical-path experiment."""

import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pipeline


WORKLOADS = ("check", "coverage", "doctest", "clippy", "datafusion-features", "substrait-features")
CONSUMERS = {"datafusion-features", "substrait-features"}
CACHED = {"check", "coverage", "clippy"}
TIMEOUTS = {"check": 45, "coverage": 90, "doctest": 45, "clippy": 60,
            "datafusion-features": 60, "substrait-features": 60}


def generate(image, queue="linux-hosted", epoch="criticalpath-v1", cache="volume", dag="cleaned", root=pipeline.ROOT):
    if not pipeline.IMAGE.fullmatch(image) or len(image) > 512:
        raise ValueError("--image requires a digest-pinned registry/repository reference")
    pipeline.safe_name(queue, "queue")
    pipeline.safe_name(epoch, "cache epoch", 24)
    if cache not in {"volume", "off"} or dag not in {"cleaned", "gated"}:
        raise ValueError("invalid cache or DAG mode")
    slug = pipeline.safe_name(os.environ.get("BUILDKITE_PIPELINE_SLUG", "datafusion-hosted-ci-demo"), "pipeline slug")
    steps = []
    for workload in WORKLOADS:
        command = f"bash .buildkite/run.sh {workload}"
        if workload == "check":
            command += "\nbash .buildkite/criticalpath-artifacts.sh pack"
        elif workload in CONSUMERS:
            command = "bash .buildkite/criticalpath-artifacts.sh restore\n" + command
        step = {
            "key": f"criticalpath-{workload}", "label": f"criticalpath-{workload}",
            "image": image, "agents": {"queue": queue}, "checkout": {"submodules": False},
            "command": "set -euo pipefail\n" + command,
            "timeout_in_minutes": TIMEOUTS[workload],
            "concurrency": 6, "concurrency_group": f"{slug}/criticalpath",
            "env": {"BUILDKITE_CRITICALPATH_IMAGE": image},
            "artifact_paths": [f"target/buildkite-demo/{workload}/*",
                               "target/buildkite-demo/criticalpath-artifacts/*"],
        }
        if workload in {"coverage", "doctest", "clippy"}:
            step["env"]["BUILDKITE_DEMO_INIT_SUBMODULES"] = "1"
        if workload in CONSUMERS or (dag == "gated" and workload != "check"):
            step["depends_on"] = ["criticalpath-check"]
        if cache == "volume" and workload in CACHED:
            step["cache"] = {"name": pipeline.cache_name(workload, image, epoch, root),
                             "paths": list(pipeline.CACHE_PATHS), "size": "100g"}
        steps.append(step)
    return {"steps": steps}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--queue", default="linux-hosted")
    parser.add_argument("--cache-epoch", default="criticalpath-v1")
    parser.add_argument("--cache", choices=["volume", "off"], default="volume")
    parser.add_argument("--dag", choices=["cleaned", "gated"], default="cleaned")
    args = parser.parse_args()
    try:
        result = generate(args.image, args.queue, args.cache_epoch, args.cache, args.dag)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    json.dump(result, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
