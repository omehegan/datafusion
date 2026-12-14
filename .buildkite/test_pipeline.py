#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

"""Standard-library tests for the demo's native Buildkite pipeline generator."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().with_name("pipeline.py")
SPEC = importlib.util.spec_from_file_location("demo_pipeline", SCRIPT)
pipeline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pipeline)
IMAGE = "ghcr.io/example/datafusion@sha256:" + "a" * 64


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "rust-toolchain.toml").write_text('channel = "1.99.1"\n')
        (self.root / "Cargo.lock").write_text("lock fixture\n")

    def generate(self, image=IMAGE, **env):
        return pipeline.generate(image, env, self.root)

    def all_steps(self, **env):
        return self.generate(BUILDKITE_DEMO_WORKLOADS=",".join(pipeline.TIMEOUTS),
                             **env)["steps"]

    def cli(self, *args, **env):
        clean = {key: value for key, value in os.environ.items()
                 if not key.startswith("BUILDKITE_DEMO_") and key != "BUILDKITE_PIPELINE_SLUG"}
        return subprocess.run([sys.executable, "-B", str(SCRIPT), *args],
                              env={**clean, **env}, cwd=self.root,
                              capture_output=True, text=True)

    def test_build_image_only(self):
        result = self.generate(None, BUILDKITE_DEMO_QUEUE="custom-hosted")
        self.assertEqual(len(result["steps"]), 1)
        step = result["steps"][0]
        self.assertEqual(step["key"], "build-image")
        self.assertEqual(step["command"], "bash .buildkite/build-image.sh")
        self.assertEqual(step["agents"], {"queue": "custom-hosted"})
        self.assertEqual(step["timeout_in_minutes"], 45)
        self.assertNotIn("image", step)
        self.assertNotIn("cache", step)
        self.assertEqual(step["checkout"], {"submodules": False})
        self.assertEqual(step["artifact_paths"], "target/buildkite-demo/image/*")

    def test_default_workloads_and_queues(self):
        result = self.generate()
        self.assertEqual([s["key"] for s in result["steps"]], ["fmt", "check"])
        for step in result["steps"]:
            self.assertEqual(step["agents"], {"queue": "linux-hosted"})
        for step in self.all_steps():
            expected = "linux-hosted" if step["key"] in {"fmt", "check"} else "datafusion-large"
            self.assertEqual(step["agents"], {"queue": expected})

    def test_all_workload_contracts(self):
        steps = self.all_steps(BUILDKITE_DEMO_QUEUE="small", BUILDKITE_DEMO_LARGE_QUEUE="large")
        for step in steps:
            workload = step["key"]
            self.assertEqual(step["command"], f"bash .buildkite/run.sh {workload}")
            self.assertEqual(step["image"], IMAGE)
            self.assertEqual(step["agents"]["queue"],
                             "large" if workload in pipeline.HEAVY else "small")
            self.assertEqual(step["artifact_paths"], f"target/buildkite-demo/{workload}/*")
            self.assertEqual(step["timeout_in_minutes"], pipeline.TIMEOUTS[workload])
            self.assertGreater(step["timeout_in_minutes"], 0)
            self.assertLessEqual(step["timeout_in_minutes"], 120)
            flags = step.get("env", {})
            expected = {}
            if workload in {"coverage", "cli", "extended-validation"}:
                expected["BUILDKITE_DEMO_INIT_SUBMODULES"] = "1"
            if workload == "cli":
                expected["BUILDKITE_DEMO_PULL_RUSTFS"] = "1"
            self.assertEqual(flags, expected)
        self.assertNotIn("env", self.generate())

    def test_concurrency_has_no_dependency_gate(self):
        for image in (None, IMAGE):
            result = self.generate(image, BUILDKITE_PIPELINE_SLUG="fork-demo")
            for step in result["steps"]:
                self.assertEqual(step["concurrency"], 2)
                self.assertEqual(step["concurrency_group"], "fork-demo/datafusion-demo")
                self.assertNotIn("depends_on", step)
            self.assertNotIn("wait", json.dumps(result))

    def test_volume_paths_sizes_and_isolation(self):
        names = []
        for step in self.all_steps():
            if step["key"] == "fmt":
                self.assertNotIn("cache", step)
                continue
            cache = step["cache"]
            self.assertEqual(cache["paths"],
                             ["target", "/usr/local/cargo/registry", "/usr/local/cargo/git/db"])
            self.assertEqual(cache["size"], "100g")
            self.assertLessEqual(len(cache["name"]), 100)
            self.assertRegex(cache["name"], r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
            self.assertIn(step["key"], cache["name"])
            self.assertIn("linux-amd64", cache["name"])
            names.append(cache["name"])
        self.assertEqual(len(names), len(set(names)))

    def test_off_is_not_seeded_or_cold(self):
        result = self.all_steps(BUILDKITE_DEMO_CACHE="off")
        for step in result:
            self.assertNotIn("cache", step)
        self.assertNotRegex(json.dumps(result).lower(), r"seeded|cold|warm")

    def test_namespace_changes_and_reuse(self):
        def name(image=IMAGE, **env):
            return self.generate(image, **env)["steps"][1]["cache"]["name"]

        original = name()
        self.assertEqual(original, name())
        cold = name(BUILDKITE_DEMO_CACHE_EPOCH="Trial-2")
        self.assertNotEqual(original, cold)
        self.assertEqual(cold, name(BUILDKITE_DEMO_CACHE_EPOCH="trial-2"))
        self.assertNotEqual(original, name(IMAGE.replace("a" * 64, "b" * 64)))
        for filename in ("rust-toolchain.toml", "Cargo.lock"):
            path = self.root / filename
            before = path.read_bytes()
            path.write_bytes(before + b"changed")
            self.assertNotEqual(original, name())
            path.write_bytes(before)
        with patch.object(pipeline, "CACHE_SCHEMA", "v2"):
            self.assertNotEqual(original, name())
        with patch.object(pipeline, "PLATFORM", "linux-arm64"):
            self.assertNotEqual(original, name())
        longest = self.all_steps(BUILDKITE_DEMO_CACHE_EPOCH="Z" * 24)
        self.assertTrue(all(len(s["cache"]["name"]) <= 100 for s in longest if "cache" in s))

    def test_prebuilt_image_environment_skips_builder(self):
        result = self.generate(None, BUILDKITE_DEMO_IMAGE=IMAGE)
        self.assertEqual([step["key"] for step in result["steps"]], ["fmt", "check"])
        self.assertTrue(all(step["image"] == IMAGE for step in result["steps"]))
        self.assertEqual(self.generate(IMAGE, BUILDKITE_DEMO_IMAGE="invalid"), self.generate(IMAGE))
        for invalid in ("", "rust:latest", "${REGISTRY}/image"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.generate(None, BUILDKITE_DEMO_IMAGE=invalid)
        result = self.cli(BUILDKITE_DEMO_IMAGE=IMAGE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["steps"][0]["image"], IMAGE)

    def test_valid_images(self):
        for reference in (IMAGE, "docker.io/library/rust:1.99.1@sha256:" + "1" * 64,
                          "registry.internal:5000/team/demo@sha256:" + "0" * 64):
            with self.subTest(reference=reference):
                self.assertEqual(self.generate(reference)["steps"][0]["image"], reference)

    def test_invalid_images(self):
        for reference in ("", "rust:latest", "ghcr.io/example/demo", IMAGE + "\n",
                          IMAGE[:-1], IMAGE.upper(), "https://" + IMAGE,
                          "user:password@" + IMAGE, "${REGISTRY}/demo@sha256:" + "a" * 64,
                          "ghcr.io/../demo@sha256:" + "a" * 64, "x" * 513):
            with self.subTest(reference=reference), self.assertRaises(ValueError):
                self.generate(reference)

    def test_invalid_environment_in_both_modes(self):
        cases = {
            "BUILDKITE_DEMO_WORKLOADS": ["", " ", ",", "fmt,", "fmt,,check", "unknown",
                                         "fmt,fmt", "fmt, fmt", "x" * 201],
            "BUILDKITE_DEMO_QUEUE": ["", "-bad", "bad-", "a/b", "a b", "q\n", "x" * 101],
            "BUILDKITE_DEMO_LARGE_QUEUE": ["", "$(whoami)", "x" * 101],
            "BUILDKITE_PIPELINE_SLUG": ["", "org/pipeline", "x" * 101],
            "BUILDKITE_DEMO_CACHE_EPOCH": ["", "a_b", "../../", " a ", "-bad", "a" * 25],
            "BUILDKITE_DEMO_CACHE": ["", "cold", "warm", "OFF", "false"],
        }
        for key, values in cases.items():
            for value in values:
                for image in (None, IMAGE):
                    with self.subTest(key=key, value=value, image=image), self.assertRaises(ValueError):
                        self.generate(image, **{key: value})

    def test_workload_order_and_whitespace(self):
        steps = self.generate(BUILDKITE_DEMO_WORKLOADS=" check, fmt ")["steps"]
        self.assertEqual([s["key"] for s in steps], ["check", "fmt"])

    def test_cli_json_and_hashes_are_independent_of_cwd(self):
        for args in ([], ["--image", IMAGE]):
            result = self.cli(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            self.assertIsInstance(json.loads(result.stdout)["steps"], list)
        self.assertEqual(json.loads(self.cli("--image", IMAGE).stdout),
                         pipeline.generate(IMAGE, {}))

    def test_cli_errors_never_emit_partial_json(self):
        for args, env in ((["--image", "bad"], {}),
                          ([], {"BUILDKITE_DEMO_WORKLOADS": ""}),
                          (["--image", IMAGE], {"BUILDKITE_DEMO_CACHE": "cold"})):
            result = self.cli(*args, **env)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertIn("error:", result.stderr)

    def test_help_and_secret_environment(self):
        self.assertIn("--image", self.cli("--help").stdout)
        result = self.cli("--image", IMAGE, AWS_SECRET_ACCESS_KEY="never-print-this")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("never-print-this", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
