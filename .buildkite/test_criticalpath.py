#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

"""Contract tests for the critical-path job graph, not Rust execution."""

import importlib.util
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("criticalpath", Path(__file__).with_name("criticalpath.py"))
criticalpath = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(criticalpath)
IMAGE = "ghcr.io/example/datafusion@sha256:" + "a" * 64


class CriticalPathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "Cargo.lock").write_text("lock")
        (self.root / "rust-toolchain.toml").write_text("toolchain")

    def steps(self, **kwargs):
        return criticalpath.generate(IMAGE, root=self.root, **kwargs)["steps"]

    def test_cleaned_graph_retains_both_real_dependencies(self):
        steps = self.steps()
        self.assertEqual(len(steps), 6)
        for step, workload in zip(steps, criticalpath.WORKLOADS):
            self.assertEqual(step["key"], "criticalpath-" + workload)
            self.assertEqual(step.get("depends_on", []),
                             ["criticalpath-check"] if workload in criticalpath.CONSUMERS else [])
            self.assertIn("set -euo pipefail", step["command"])
            self.assertIn("bash .buildkite/run.sh " + workload, step["command"])
            self.assertEqual(step["concurrency"], 6)
            self.assertEqual(step["image"], IMAGE)
            self.assertEqual(step["agents"], {"queue": "linux-hosted"})
            self.assertEqual(step["checkout"], {"submodules": False})
            self.assertEqual(step["env"].get("BUILDKITE_DEMO_INIT_SUBMODULES"),
                             "1" if workload in {"coverage", "doctest", "clippy"} else None)
            self.assertNotIn("target/criticalpath-handoff", str(step["artifact_paths"]))
        self.assertTrue(steps[0]["command"].endswith("criticalpath-artifacts.sh pack"))
        for step in steps[-2:]:
            self.assertLess(step["command"].index("criticalpath-artifacts.sh restore"),
                            step["command"].index("run.sh"))

    def test_gated_control_changes_only_dependency_edges(self):
        clean, gated = self.steps(), self.steps(dag="gated")
        for first, second in zip(clean, gated):
            self.assertEqual({k:v for k,v in first.items() if k != "depends_on"},
                             {k:v for k,v in second.items() if k != "depends_on"})
            if second["key"] != "criticalpath-check":
                self.assertEqual(second["depends_on"], ["criticalpath-check"])

    def test_cache_policy_preserves_consumer_handoff_and_doc_cold_start(self):
        for step, workload in zip(self.steps(), criticalpath.WORKLOADS):
            self.assertEqual("cache" in step, workload in criticalpath.CACHED)
            if "cache" in step:
                self.assertEqual(step["cache"]["paths"], criticalpath.pipeline.CACHE_PATHS)
        first = [s.get("cache") for s in self.steps()]
        self.assertEqual(first, [s.get("cache") for s in self.steps()])
        self.assertNotEqual(first, [s.get("cache") for s in self.steps(epoch="another-epoch")])
        self.assertTrue(all("cache" not in s for s in self.steps(cache="off")))

    def test_invalid_inputs(self):
        for kwargs in [{"queue":"../bad"}, {"epoch":"invalid name"}, {"cache":"bad"}, {"dag":"bad"}]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.steps(**kwargs)
        for image in ["rust:latest", IMAGE + "$SECRET", ""]:
            with self.assertRaises(ValueError):
                criticalpath.generate(image, root=self.root)


if __name__ == "__main__":
    unittest.main()
