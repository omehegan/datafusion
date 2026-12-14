#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

"""Image bootstrap contract tests with stubbed Docker and Buildkite commands."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
DIGEST = "sha256:" + "a" * 64
STUB = r'''
import json
import os
from pathlib import Path
import sys

name = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ["COMMAND_LOG"], "a") as log:
    log.write(json.dumps([name] + args) + "\n")
if name == "docker":
    if args[:3] == ["buildx", "imagetools", "inspect"]:
        print(os.environ["MANIFEST"])
        print(os.environ.get("INSPECT_ERROR", ""), file=sys.stderr, end="")
        sys.exit(int(os.environ.get("INSPECT_STATUS", "0")))
    assert args[:2] == ["buildx", "build"], args
    if os.environ.get("BUILD_STATUS"):
        sys.exit(int(os.environ["BUILD_STATUS"]))
    if not os.environ.get("OMIT_METADATA"):
        Path(args[args.index("--metadata-file") + 1]).write_text(os.environ["METADATA"])
else:
    assert args[:3] == ["pipeline", "upload", "--no-interpolation"], args
    pipeline = json.loads(Path(args[3]).read_text())
    assert pipeline["steps"]
'''


class BuildImageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="buildkite-image-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        (self.repo / ".buildkite").mkdir(parents=True)
        for name in ("build-image.sh", "pipeline.py", "Dockerfile"):
            shutil.copyfile(ROOT / ".buildkite" / name, self.repo / ".buildkite" / name)
        for name in ("Cargo.lock", "rust-toolchain.toml"):
            (self.repo / name).write_text("fixture\n")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in ("docker", "buildkite-agent"):
            path = self.bin / name
            path.write_text(f"#!{sys.executable}\n" + STUB)
            path.chmod(0o755)
        self.log = self.root / "commands.jsonl"
        # Keep CI/demo settings from the invoking shell out of the fixture.
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith("BUILDKITE_") and key not in {
                        "INSPECT_ERROR", "INSPECT_STATUS", "BUILD_STATUS", "OMIT_METADATA"}}
        self.env.update({
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "COMMAND_LOG": str(self.log),
            "BUILDKITE_HOSTED_REGISTRY_URL": "registry.internal:5000/team",
            "MANIFEST": json.dumps({"digest": DIGEST,
                                    "mediaType": "application/vnd.oci.image.index.v1+json"}),
            "METADATA": json.dumps({"containerimage.digest": DIGEST}),
        })
        self.output = self.repo / "target/buildkite-demo/image"
        self.output.mkdir(parents=True)
        # Failed invocations must never consume artifacts from a prior run.
        for name, value in {"build.json": self.env["METADATA"],
                            "manifest.json": self.env["MANIFEST"],
                            "image.txt": "stale", "pipeline.json": "stale",
                            "pipeline.json.tmp": "stale"}.items():
            (self.output / name).write_text(value)
        checksum = hashlib.sha256((self.repo / ".buildkite/Dockerfile").read_bytes()).hexdigest()
        self.repository = self.env["BUILDKITE_HOSTED_REGISTRY_URL"] + "/datafusion-demo"
        self.image = self.repository + ":dockerfile-" + checksum

    def run_script(self, **env):
        self.env.update(env)
        result = subprocess.run(["bash", str(self.repo / ".buildkite/build-image.sh")],
                                cwd=self.root, env=self.env, capture_output=True, text=True)
        self.commands = [json.loads(line) for line in self.log.read_text().splitlines()] \
            if self.log.exists() else []
        return result

    def assert_not_uploaded(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(any(cmd[0] == "buildkite-agent" for cmd in self.commands))
        for name in ("image.txt", "pipeline.json"):
            self.assertFalse((self.output / name).exists(), name)

    def assert_uploaded(self, result, built=False):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.commands[0], ["docker", "buildx", "imagetools", "inspect",
                                           self.image, "--format", "{{json .Manifest}}"])
        self.assertEqual(len(self.commands), 3 if built else 2)
        self.assertEqual(self.commands[-1], ["buildkite-agent", "pipeline", "upload",
                                           "--no-interpolation",
                                           "target/buildkite-demo/image/pipeline.json"])
        pinned = self.repository + "@" + DIGEST
        self.assertEqual((self.output / "image.txt").read_text(), pinned + "\n")
        pipeline = json.loads((self.output / "pipeline.json").read_text())
        self.assertEqual([step["key"] for step in pipeline["steps"]], ["fmt", "check"])
        self.assertTrue(all(step["image"] == pinned for step in pipeline["steps"]))

    def test_published_image_reused(self):
        self.assert_uploaded(self.run_script())
        self.assertFalse((self.output / "build.json").exists())

    def test_manifest_not_found_builds_and_pushes(self):
        errors = [f"ERROR: {self.image}: not found\n",
                  f"ERROR: {self.image}: manifest unknown\n",
                  "ERROR: manifest unknown: manifest unknown\n",
                  f"ERROR: no such manifest: {self.image}\n",
                  "ERROR: MANIFEST_UNKNOWN: requested manifest missing\n"]
        for error in errors:
            with self.subTest(error=error):
                self.log.unlink(missing_ok=True)
                self.assert_uploaded(self.run_script(INSPECT_STATUS="1", INSPECT_ERROR=error),
                                     built=True)
                self.assertEqual(self.commands[1], [
                    "docker", "buildx", "build", "--platform", "linux/amd64",
                    "--file", ".buildkite/Dockerfile", "--tag", self.image,
                    "--metadata-file", "target/buildkite-demo/image/build.json",
                    "--progress", "plain", "--push", ".buildkite"])
                self.assertEqual((self.output / "inspect.stderr").read_text(), error)

    def test_registry_errors_do_not_build(self):
        for error in ("unauthorized: authentication required", "denied: access forbidden",
                      "dial tcp: lookup registry.internal: no such host",
                      "connection refused", "TLS handshake timeout",
                      "unexpected status: 500 Internal Server Error",
                      "ERROR: unexpected status: 500: manifest unknown",
                      "unexpected status: 404 Not Found", "repository not found", ""):
            with self.subTest(error=error):
                self.log.unlink(missing_ok=True)
                result = self.run_script(INSPECT_STATUS="1", INSPECT_ERROR=error)
                self.assert_not_uploaded(result)
                self.assertEqual(len(self.commands), 1)
                self.assertIn("refusing to rebuild", result.stderr)
                self.assertIn(error, result.stderr)
                self.assertEqual((self.output / "inspect.stderr").read_text(), error)

    def test_build_failure(self):
        result = self.run_script(INSPECT_STATUS="1", INSPECT_ERROR="ERROR: manifest unknown\n",
                                 BUILD_STATUS="37")
        self.assert_not_uploaded(result)
        self.assertEqual(result.returncode, 37)
        self.assertEqual(len(self.commands), 2)
        self.assertFalse((self.output / "build.json").exists())

    def test_invalid_manifest_or_digest(self):
        for manifest in ("not json", "[]", "null", "{}", '{"digest": null}',
                         '{"digest": 1}', '{"digest": "sha256:abc"}',
                         json.dumps({"digest": "sha256:" + "A" * 64}),
                         json.dumps({"digest": DIGEST + "\n"})):
            with self.subTest(manifest=manifest):
                self.log.unlink(missing_ok=True)
                result = self.run_script(MANIFEST=manifest)
                self.assert_not_uploaded(result)
                self.assertEqual(len(self.commands), 1)
                self.assertIn("Invalid image metadata", result.stderr)

    def test_invalid_or_missing_build_metadata(self):
        for metadata in ("not json", "{}", json.dumps({"containerimage.digest": "bad"}), None):
            with self.subTest(metadata=metadata):
                self.log.unlink(missing_ok=True)
                result = self.run_script(INSPECT_STATUS="1",
                                         INSPECT_ERROR="ERROR: manifest unknown\n",
                                         METADATA=metadata or "{}",
                                         OMIT_METADATA="1" if metadata is None else "")
                self.assert_not_uploaded(result)
                self.assertEqual(len(self.commands), 2)
                self.assertIn("Invalid image metadata", result.stderr)

    def test_missing_registry(self):
        self.env.pop("BUILDKITE_HOSTED_REGISTRY_URL")
        result = self.run_script()
        self.assert_not_uploaded(result)
        self.assertEqual(self.commands, [])
        self.assertIn("Buildkite Linux hosted agent", result.stderr)


if __name__ == "__main__":
    unittest.main()
