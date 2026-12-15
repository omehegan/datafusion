#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

"""Runner contract tests. Cargo, Docker, and GNU time are always stubbed."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = {
    "RUST_BACKTRACE": "1",
    "RUSTFLAGS": "-C debuginfo=line-tables-only",
    "CARGO_INCREMENTAL": "0",
    "CARGO_HTTP_MULTIPLEXING": "false",
    "CARGO_NET_RETRY": "10",
    "CARGO_HTTP_RETRY": "10",
}
WORKSPACE = ["cargo", "xtask", "ci", "step", "test", "workspace", "--coverage"]
SLT = ["cargo", "xtask", "ci", "step", "test", "slt", "--coverage"]
CLI = ["cargo", "xtask", "ci", "step", "test", "cli"]
DOCTEST = ["cargo", "xtask", "ci", "step", "test", "doctest"]
DATAFUSION_VARIANTS = [
    "default", "no-default", "nested_expressions", "array_expressions", "avro", "backtrace",
    "compression", "crypto_expressions", "datetime_expressions", "encoding_expressions",
    "force_hash_collisions", "math_expressions", "parquet", "regex_expressions",
    "recursive_protection", "serde", "sql", "string_expressions", "unicode_expressions",
    "parquet_encryption",
]
SUBSTRAIT_VARIANTS = ["default", "no-default", "physical", "protoc"]
FEATURE_COMMANDS = {
    "datafusion-features": [
        ["cargo", "xtask", "ci", "step", "check", "datafusion", variant]
        for variant in DATAFUSION_VARIANTS
    ],
    "substrait-features": [
        ["cargo", "xtask", "ci", "step", "check", "datafusion-substrait", variant]
        for variant in SUBSTRAIT_VARIANTS
    ],
}
EXTENDED = [
    "cargo", "test", "--profile", "ci",
    "--exclude", "datafusion-examples", "--exclude", "datafusion-benchmarks",
    "--exclude", "datafusion-cli", "--workspace", "--lib", "--tests", "--bins",
    "--features", "avro,json,backtrace,extended_tests,recursive_protection,parquet_encryption",
]
STUB = r'''
import json
import os
from pathlib import Path
import subprocess
import sys

name = Path(sys.argv[0]).name
args = sys.argv[1:]
keys = json.loads(os.environ["RUNTIME_KEYS"])
with open(os.environ["COMMAND_LOG"], "a") as log:
    log.write(json.dumps({"cmd": [name] + args,
                          "env": {key: os.environ.get(key) for key in keys}}) + "\n")
if name == "time":
    assert args[:2] == ["-v", "-o"], args
    status = subprocess.call(args[3:])
    Path(args[2]).write_text("GNU time stub: exit status %s\n" % status)
    sys.exit(status)
if name == "git":
    sys.exit(subprocess.call([os.environ["REAL_GIT"]] + args))
if name in ("timeout", "retry"):
    sys.exit(subprocess.call(args[1:] if name == "timeout" else args))
if os.environ.get("FAIL_COMMAND") == " ".join([name] + args):
    sys.exit(37)
if name == "cargo":
    if args[:1] == ["fmt"] and os.environ.get("MUTATE_FMT"):
        Path("tracked").write_text("changed by formatter\n")
    if args[:4] == ["xtask", "ci", "step", "test"] and "--coverage" in args:
        if os.environ.get("MISSING_REPORT") != args[4]:
            report = "codecov-slt.json" if args[4] == "slt" else "codecov.json"
            Path("target", report).write_text(json.dumps({"suite": args[4]}))
print(name + " stub")
'''


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="buildkite-run-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.real_git = shutil.which("git")
        for command in ("cargo", "rustc", "docker", "git", "time", "retry", "timeout"):
            path = self.bin / command
            path.write_text(f"#!{sys.executable}\n" + STUB)
            path.chmod(0o755)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.log = self.root / "commands.jsonl"
        self.env = os.environ.copy()
        for key in (*RUNTIME, "CARGO_ENCODED_RUSTFLAGS", "CARGO_ENCODED_RUSTDOCFLAGS",
                    "RUSTDOCFLAGS", "CARGO_TARGET_DIR", "BUILDKITE_DEMO_INIT_SUBMODULES",
                    "BUILDKITE_DEMO_PULL_RUSTFS", "BUILDKITE_JOB_ID", "FAIL_COMMAND", "MUTATE_FMT", "MISSING_REPORT"):
            self.env.pop(key, None)
        self.env.update({
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "REAL_GIT": self.real_git,
            "COMMAND_LOG": str(self.log),
            "RUNTIME_KEYS": json.dumps(list(RUNTIME)),
            "AWS_SECRET_ACCESS_KEY": "must-not-be-recorded",
        })
        # Production intentionally requires /usr/bin/time from the Linux image.
        # Replace only that executable in the fixture, so macOS can run tests.
        runner = (ROOT / ".buildkite/run.sh").read_text()
        self.put(".buildkite/run.sh", runner.replace("/usr/bin/time", str(self.bin / "time")))
        for path in ("Cargo.lock", ".github/workflows/rust.yml", "xtask/src/ci_steps.rs",
                     ".github/actions/setup-rust-runtime/action.yaml"):
            self.put(path, "fingerprint fixture\n")
        self.put(".gitignore", "target\n")
        self.put("tracked", "original\n")
        self.put("ci/scripts/rust_clippy.sh", (ROOT / "ci/scripts/rust_clippy.sh").read_text())
        self.put("ci/scripts/utils/git.sh", (ROOT / "ci/scripts/utils/git.sh").read_text())
        (self.repo / "ci/scripts/rust_clippy.sh").chmod(0o755)
        self.put("ci/scripts/retry", f"#!/usr/bin/env bash\nexec '{self.bin / 'retry'}' \"$@\"\n")
        (self.repo / "ci/scripts/retry").chmod(0o755)
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "fixture")

    def put(self, path, content):
        destination = self.repo / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content)

    def git(self, *args):
        subprocess.run([self.real_git, *args], cwd=self.repo, env=self.env,
                       check=True, capture_output=True, text=True)

    def run_workload(self, workload, status=0, **env):
        self.log.write_text("")
        result = subprocess.run(["bash", str(self.repo / ".buildkite/run.sh"), workload],
                                cwd=self.root, env={**self.env, **env},
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.last_stdout = result.stdout
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def cargo_calls(self, calls):
        return [call for call in calls if call["cmd"][0] == "cargo"
                and call["cmd"][1:] != ["--version"]]

    def output(self, workload):
        return self.repo / "target/buildkite-demo" / workload

    def test_dispatch_and_shared_flags(self):
        cases = {
            "check": [["cargo", "xtask", "ci", "step", "check", "workspace"]],
            "coverage": [WORKSPACE, SLT],
            "clippy": [
                ["cargo", "clippy", "--all-targets", "--workspace", "--features",
                 "avro,integration-tests,extended_tests", "--", "-D", "warnings"],
                ["cargo", "clippy", "--all-targets", "--workspace", "--all-features",
                 "--", "-D", "warnings"],
            ],
            "extended-validation": [EXTENDED],
            "doctest": [DOCTEST],
            **FEATURE_COMMANDS,
        }
        for workload, expected in cases.items():
            with self.subTest(workload=workload):
                calls = self.cargo_calls(self.run_workload(
                    workload, **{key: "inherited-value" for key in RUNTIME}))
                self.assertEqual([call["cmd"] for call in calls], expected)
                for call in calls:
                    self.assertEqual(call["env"], RUNTIME)
                output = self.output(workload)
                self.assertTrue(list(output.glob("*.time.txt")))
                fingerprint = (output / "fingerprint.txt").read_text()
                self.assertIn("RUSTFLAGS=" + RUNTIME["RUSTFLAGS"], fingerprint)
                self.assertNotIn("must-not-be-recorded", fingerprint)

    def test_cli_and_compliance_do_not_inject_runtime_flags(self):
        for workload, expected in (
            ("cli", CLI),
            ("compliance-clippy", ["cargo", "clippy", "--all-targets", "--all-features",
                                   "--", "-D", "warnings"]),
        ):
            calls = self.cargo_calls(self.run_workload(workload, RUSTFLAGS="native-flags"))
            self.assertEqual([call["cmd"] for call in calls], [expected])
            self.assertEqual(calls[0]["env"]["RUSTFLAGS"], "native-flags")
            self.assertIsNone(calls[0]["env"]["CARGO_INCREMENTAL"])

    def test_fmt_formats_then_checks_then_checks_diff(self):
        calls = self.run_workload("fmt")
        self.assertEqual([c["cmd"] for c in self.cargo_calls(calls)], [
            ["cargo", "fmt", "--all"], ["cargo", "fmt", "--all", "--", "--check"],
        ])
        self.assertEqual(calls[-1]["cmd"], ["git", "diff", "--exit-code"])
        self.run_workload("fmt", status=1, MUTATE_FMT="1")

    def test_command_failures_propagate_and_stop(self):
        cases = [
            ("fmt", "cargo fmt --all"),
            ("fmt", "cargo fmt --all -- --check"),
            ("check", "cargo xtask ci step check workspace"),
            ("coverage", " ".join(WORKSPACE)),
            ("coverage", " ".join(SLT)),
            ("clippy", "cargo clippy --all-targets --workspace --features avro,integration-tests,extended_tests -- -D warnings"),
            ("cli", " ".join(CLI)),
            ("compliance-clippy", "cargo clippy --all-targets --all-features -- -D warnings"),
            ("extended-validation", " ".join(EXTENDED)),
            ("doctest", " ".join(DOCTEST)),
        ]
        for workload, failed in cases:
            with self.subTest(workload=workload, command=failed):
                calls = self.run_workload(workload, status=37, FAIL_COMMAND=failed)
                self.assertEqual(" ".join(self.cargo_calls(calls)[-1]["cmd"]), failed)
                output = self.output(workload)
                self.assertTrue((output / "phases.tsv").read_text().endswith("\t37\n"))
                self.assertIn("exit status 37", "".join(
                    report.read_text() for report in output.glob("*.time.txt")))
                if workload == "coverage":
                    self.assertEqual(list(output.glob("*.json")), [])

    def test_coverage_copies_both_reports_and_removes_stale_outputs(self):
        self.run_workload("coverage")
        output = self.output("coverage")
        self.assertEqual(json.loads((output / "codecov.json").read_text()), {"suite": "workspace"})
        self.assertEqual(json.loads((output / "codecov-slt.json").read_text()), {"suite": "slt"})
        self.run_workload("coverage", status=37, FAIL_COMMAND=" ".join(WORKSPACE))
        self.assertFalse((self.repo / "target/codecov.json").exists())
        self.assertFalse((output / "codecov.json").exists())

    def test_missing_coverage_report_fails(self):
        self.run_workload("coverage")
        self.run_workload("coverage", status=1, MISSING_REPORT="slt")
        self.assertEqual(list(self.output("coverage").glob("*.json")), [])

    def test_coverage_cleanliness_including_staged_and_untracked_files(self):
        for state in ("untracked", "tracked", "staged"):
            with self.subTest(state=state):
                if state == "untracked":
                    self.put("unexpected", "temporary file\n")
                else:
                    self.put("tracked", "dirty\n")
                    if state == "staged":
                        self.git("add", "tracked")
                self.run_workload("coverage", status=1)
                self.assertFalse((self.output("coverage") / "codecov.json").exists())
                if state == "untracked":
                    (self.repo / "unexpected").unlink()
                self.git("reset", "--hard", "-q")

    def test_coverage_allows_historical_false_and_ignored_outputs(self):
        self.put("false", "historical cache file\n")
        self.run_workload("coverage")
        (self.repo / "false").unlink()
        self.put("false/entry", "historical cache directory\n")
        self.run_workload("coverage")

    def test_submodules_are_opt_in_and_workload_scoped(self):
        for workload in ("fmt", "check", "clippy", "compliance-clippy", "coverage", "cli",
                         "extended-validation", "doctest", *FEATURE_COMMANDS):
            with self.subTest(workload=workload):
                calls = self.run_workload(workload)
                update = ["git", "submodule", "update", "--init", "--recursive"]
                self.assertNotIn(update, [call["cmd"] for call in calls])
                calls = self.run_workload(workload, BUILDKITE_DEMO_INIT_SUBMODULES="1")
                self.assertEqual(update in [call["cmd"] for call in calls],
                                 workload in ("coverage", "cli", "extended-validation", "doctest", "clippy"))

    def test_optional_rustfs_prepull_warns_but_cli_still_runs(self):
        calls = self.run_workload("cli")
        pull = ["docker", "pull", "docker.io/rustfs/rustfs:1.0.0"]
        self.assertNotIn(pull, [call["cmd"] for call in calls])
        calls = self.run_workload("cli", BUILDKITE_DEMO_PULL_RUSTFS="1", FAIL_COMMAND=" ".join(pull))
        self.assertIn(pull, [call["cmd"] for call in calls])
        self.assertEqual(self.cargo_calls(calls)[-1]["cmd"], CLI)
        self.assertIn("rustfs-pull\t37", (self.output("cli") / "phases.tsv").read_text())

    def test_cache_marker_tracks_success_without_advancing_on_failure(self):
        marker = self.repo / "target/.buildkite-demo-cache/check.txt"
        previous = self.output("check") / "previous-cache-success.txt"
        self.run_workload("check", BUILDKITE_JOB_ID="first-job")
        self.assertIn("No previous successful workload marker was found", self.last_stdout)
        self.assertFalse(previous.exists())
        first = marker.read_text()
        sha = subprocess.check_output([self.real_git, "rev-parse", "HEAD"],
                                      cwd=self.repo, text=True).strip()
        self.assertIn("source_sha=" + sha, first)
        self.assertRegex(first, r"utc_time=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
        self.assertIn("workload=check\n", first)
        self.assertIn("buildkite_job_id=first-job\n", first)
        self.assertNotIn("must-not-be-recorded", first)

        self.run_workload("check", BUILDKITE_JOB_ID="second-job")
        self.assertIn("A previous successful workload marker was restored", self.last_stdout)
        self.assertEqual(previous.read_text(), first)
        second = marker.read_text()
        self.assertIn("buildkite_job_id=second-job\n", second)
        self.assertNotEqual(first, second)
        self.assertIn("cache_marker_evidence=previous-cache-success.txt",
                      (self.output("check") / "fingerprint.txt").read_text())

        self.run_workload("check", status=37, BUILDKITE_JOB_ID="failed-job",
                          FAIL_COMMAND="cargo xtask ci step check workspace")
        self.assertEqual(marker.read_text(), second)
        self.assertEqual(previous.read_text(), second)
        self.assertEqual(list(marker.parent.glob("*.tmp.*")), [])

    def test_absent_cache_marker_removes_stale_evidence_even_on_failure(self):
        marker = self.repo / "target/.buildkite-demo-cache/check.txt"
        previous = self.output("check") / "previous-cache-success.txt"
        self.run_workload("check")
        self.assertNotIn("buildkite_job_id=", marker.read_text())
        self.run_workload("check")
        self.assertTrue(previous.exists())
        marker.unlink()
        self.run_workload("check", status=37,
                          FAIL_COMMAND="cargo xtask ci step check workspace")
        self.assertFalse(previous.exists())
        self.assertFalse(marker.exists())
        self.assertIn("No previous successful workload marker was found", self.last_stdout)
        self.assertIn("cache_marker_evidence=none",
                      (self.output("check") / "fingerprint.txt").read_text())

    def test_feature_commands_match_workflow(self):
        workflow = (ROOT / ".github/workflows/rust.yml").read_text()
        for name, variants in (("datafusion", DATAFUSION_VARIANTS),
                               ("datafusion-substrait", SUBSTRAIT_VARIANTS)):
            with self.subTest(name=name):
                workflow_variants = re.findall(
                    rf"run: cargo xtask ci step check {name} (\S+)", workflow)
                self.assertEqual(workflow_variants, variants)
        self.assertIn("run: " + " ".join(DOCTEST) + "\n", workflow)

    def test_feature_phases_are_individually_timed(self):
        for workload, commands in FEATURE_COMMANDS.items():
            with self.subTest(workload=workload):
                calls = self.run_workload(workload)
                output = self.output(workload)
                variants = [command[-1] for command in commands]
                self.assertEqual((output / "phases.tsv").read_text(),
                                 "phase\texit_code\n" + "".join(
                                     variant + "\t0\n" for variant in variants))
                self.assertEqual(sorted(path.name for path in output.glob("*.time.txt")),
                                 sorted(variant + ".time.txt" for variant in variants))
                timed = [call["cmd"][4:] for call in calls if call["cmd"][0] == "time"]
                self.assertEqual(timed, commands)

    def test_each_feature_failure_stops_and_preserves_marker(self):
        for workload, commands in FEATURE_COMMANDS.items():
            marker = self.repo / "target/.buildkite-demo-cache" / (workload + ".txt")
            for index, command in enumerate(commands):
                with self.subTest(workload=workload, variant=command[-1]):
                    marker.parent.mkdir(parents=True, exist_ok=True)
                    marker.write_text("previous successful run\n")
                    calls = self.run_workload(workload, status=37,
                                              FAIL_COMMAND=" ".join(command))
                    self.assertEqual([call["cmd"] for call in self.cargo_calls(calls)],
                                     commands[:index + 1])
                    output = self.output(workload)
                    self.assertTrue((output / "phases.tsv").read_text().endswith(
                        command[-1] + "\t37\n"))
                    self.assertIn("exit status 37",
                                  (output / (command[-1] + ".time.txt")).read_text())
                    self.assertEqual(marker.read_text(), "previous successful run\n")
                    self.assertEqual((output / "previous-cache-success.txt").read_text(),
                                     marker.read_text())
                    self.assertEqual(len(list(output.glob("*.time.txt"))), index + 1)

    def test_new_workload_markers_advance_only_after_success(self):
        for workload, command in [("doctest", DOCTEST)] + [
                (name, commands[-1]) for name, commands in FEATURE_COMMANDS.items()]:
            with self.subTest(workload=workload):
                marker = self.repo / "target/.buildkite-demo-cache" / (workload + ".txt")
                self.run_workload(workload, status=37, FAIL_COMMAND=" ".join(command))
                self.assertFalse(marker.exists())
                self.run_workload(workload, BUILDKITE_JOB_ID="first")
                first = marker.read_text()
                self.assertIn("workload=" + workload + "\n", first)
                self.run_workload(workload, BUILDKITE_JOB_ID="second")
                second = marker.read_text()
                self.assertNotEqual(first, second)
                self.assertIn("buildkite_job_id=second\n", second)
                self.assertEqual((self.output(workload) / "previous-cache-success.txt").read_text(),
                                 first)
                self.run_workload(workload, status=37, FAIL_COMMAND=" ".join(command))
                self.assertEqual(marker.read_text(), second)
                self.assertEqual(list(marker.parent.glob("*.tmp.*")), [])

    def test_doctest_submodules_precede_tests_and_dirty_worktree_fails(self):
        update = ["git", "submodule", "update", "--init", "--recursive"]
        calls = self.run_workload("doctest", BUILDKITE_DEMO_INIT_SUBMODULES="1")
        commands = [call["cmd"] for call in calls]
        self.assertLess(commands.index(update), commands.index(DOCTEST))
        self.assertEqual(commands[-1], ["git", "diff", "--exit-code"])
        self.assertTrue((self.output("doctest") / "submodules.time.txt").exists())
        marker = self.repo / "target/.buildkite-demo-cache/doctest.txt"
        previous = marker.read_text()
        self.put("tracked", "dirty\n")
        self.run_workload("doctest", status=1)
        self.assertEqual(marker.read_text(), previous)
        self.assertTrue((self.output("doctest") / "phases.tsv").read_text().endswith(
            "clean-worktree\t1\n"))

    def test_invalid_workload_fails_without_running_commands(self):
        self.assertEqual(self.run_workload("not-a-workload", status=2), [])


if __name__ == "__main__":
    unittest.main()
