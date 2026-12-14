#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

"""Generate native Buildkite JSON for the supervised, Linux AMD64 fork demo."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]
PLATFORM = "linux-amd64"
CACHE_SCHEMA = "v1"
TIMEOUTS = {
    "fmt": 10,
    "check": 45,
    "coverage": 90,
    "clippy": 60,
    "compliance-clippy": 120,
    "cli": 30,
    "extended-validation": 90,
}
HEAVY = set(TIMEOUTS) - {"fmt", "check"}
SUBMODULES = {"coverage", "cli", "extended-validation"}
CACHE_PATHS = ["target", "/usr/local/cargo/registry", "/usr/local/cargo/git/db"]
SAFE_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
# Fully qualified public or cluster-internal registry; no credentials or expansion.
IMAGE = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)*"
    r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?::[0-9]{1,5})?/"
    r"[a-z0-9]+(?:(?:[._]|__|[-]+)[a-z0-9]+)*"
    r"(?:/[a-z0-9]+(?:(?:[._]|__|[-]+)[a-z0-9]+)*)*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?@sha256:[0-9a-f]{64}"
)


def safe_name(value, name, maximum=100):
    if len(value) > maximum or not SAFE_NAME.fullmatch(value):
        raise ValueError(
            f"{name} must be 1-{maximum} letters, digits, or hyphens, "
            "starting and ending with a letter or digit"
        )
    return value


def settings(env):
    """Validate every supported environment input, including in image-build mode."""
    queue = safe_name(env.get("BUILDKITE_DEMO_QUEUE", "linux-hosted"),
                      "BUILDKITE_DEMO_QUEUE")
    large_queue = safe_name(env.get("BUILDKITE_DEMO_LARGE_QUEUE", "datafusion-large"),
                            "BUILDKITE_DEMO_LARGE_QUEUE")
    slug = safe_name(env.get("BUILDKITE_PIPELINE_SLUG", "datafusion-demo"),
                     "BUILDKITE_PIPELINE_SLUG")
    epoch = safe_name(env.get("BUILDKITE_DEMO_CACHE_EPOCH", "default"),
                      "BUILDKITE_DEMO_CACHE_EPOCH", 24).lower()
    mode = env.get("BUILDKITE_DEMO_CACHE", "volume")
    if mode not in {"volume", "off"}:
        raise ValueError("BUILDKITE_DEMO_CACHE must be volume or off")
    raw = env.get("BUILDKITE_DEMO_WORKLOADS", "fmt,check")
    if len(raw) > 200:
        raise ValueError("BUILDKITE_DEMO_WORKLOADS is too long")
    workloads = [item.strip() for item in raw.split(",")]
    if any(item not in TIMEOUTS for item in workloads):
        raise ValueError("BUILDKITE_DEMO_WORKLOADS must be a nonempty comma-separated "
                         "list of known workloads: " + ", ".join(TIMEOUTS))
    if len(workloads) != len(set(workloads)):
        raise ValueError("BUILDKITE_DEMO_WORKLOADS must not contain duplicates")
    return queue, large_queue, slug, epoch, mode, workloads


def cache_name(workload, image, epoch, root=ROOT):
    digest = hashlib.sha256()
    for value in (CACHE_SCHEMA.encode(), image.encode(),
                  (root / "rust-toolchain.toml").read_bytes(),
                  (root / "Cargo.lock").read_bytes()):
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)
    return f"df-demo-{workload}-{PLATFORM}-{epoch}-{digest.hexdigest()[:20]}"


def generate(image, env, root=ROOT):
    queue, large_queue, slug, epoch, mode, workloads = settings(env)
    if image is None:
        image = env.get("BUILDKITE_DEMO_IMAGE")
    if image is not None and (len(image) > 512 or not IMAGE.fullmatch(image)):
        raise ValueError("--image requires a registry/repository@sha256:<64 lowercase "
                         "hex digits> reference (an optional tag is allowed)")

    def step(key, command, selected_queue, timeout):
        return {
            "key": key,
            "label": key,
            "command": command,
            "agents": {"queue": selected_queue},
            "checkout": {"submodules": False},
            "timeout_in_minutes": timeout,
            "concurrency": 2,
            "concurrency_group": f"{slug}/datafusion-demo",
        }

    if image is None:
        build = step("build-image", "bash .buildkite/build-image.sh", queue, 45)
        build["artifact_paths"] = "target/buildkite-demo/image/*"
        return {"steps": [build]}

    steps = []
    for workload in workloads:
        current = step(workload, f"bash .buildkite/run.sh {workload}",
                       large_queue if workload in HEAVY else queue, TIMEOUTS[workload])
        current["image"] = image
        current["artifact_paths"] = f"target/buildkite-demo/{workload}/*"
        flags = {}
        if workload in SUBMODULES:
            flags["BUILDKITE_DEMO_INIT_SUBMODULES"] = "1"
        if workload == "cli":
            flags["BUILDKITE_DEMO_PULL_RUSTFS"] = "1"
        if flags:
            current["env"] = flags
        if mode == "volume" and workload != "fmt":
            current["cache"] = {
                "name": cache_name(workload, image, epoch, root),
                "paths": list(CACHE_PATHS),
                "size": "100g",
            }
        steps.append(current)
    return {"steps": steps}


def main():
    parser = argparse.ArgumentParser(
        description="Emit Buildkite JSON. Run from the repository root and pipe to "
                    "buildkite-agent pipeline upload.",
        epilog="BUILDKITE_DEMO_WORKLOADS defaults to fmt,check. Queue overrides: "
               "BUILDKITE_DEMO_QUEUE and BUILDKITE_DEMO_LARGE_QUEUE. "
               "BUILDKITE_DEMO_CACHE=volume|off (default volume). "
               "A new BUILDKITE_DEMO_CACHE_EPOCH selects an unseeded namespace; "
               "reuse the epoch for best-effort warm volumes, not guaranteed hits.",
    )
    parser.add_argument("--image", help="digest-pinned public or internal registry image; "
                        "overrides BUILDKITE_DEMO_IMAGE; omit both to build the image first")
    args = parser.parse_args()
    try:
        pipeline = generate(args.image, os.environ)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    json.dump(pipeline, sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
