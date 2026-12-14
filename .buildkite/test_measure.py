#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

"""Portable measurement tests; no taskset, GNU time, Rust, or Docker required."""

from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location("measure", Path(__file__).with_name("measure.py"))
measure = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(measure)


class InputTests(unittest.TestCase):
    def test_cpu_validation(self):
        with patch.object(measure.sys, "platform", "linux"), patch.object(
            measure.os, "sched_getaffinity", return_value={0, 1, 2, 3}, create=True
        ):
            self.assertEqual(measure.validate_cpus("3,0"), ([3, 0], [0, 1, 2, 3]))
            for value in ("", "-1", "0,0", "0,00", "0,", ",0", "0-3", "0, 1", "4"):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    measure.validate_cpus(value)

    def test_non_linux(self):
        with patch.object(measure.sys, "platform", "darwin"):
            with self.assertRaisesRegex(ValueError, "Linux"):
                measure.validate_cpus("0")

    def test_command_required(self):
        with redirect_stdout(io.StringIO()), patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as result:
                measure.main(["--output", "unused", "--cpus", "0", "--"])
        self.assertEqual(result.exception.code, 2)

    def test_cli(self):
        with patch.object(measure, "validate_cpus", return_value=([0], [0, 1])), patch.object(
            measure, "measure", return_value=23
        ) as run:
            self.assertEqual(measure.main([
                "--output", "out/path", "--cpus", "0", "--", "command", "--flag", "a b"
            ]), 23)
        run.assert_called_once_with("out/path", [0], [0, 1], ["command", "--flag", "a b"])


class SampleTests(unittest.TestCase):
    def test_counter_parsing(self):
        text = "cpu 99 99 99\ncpu0 1 2 3 4 5 6 7 8 9 10\ncpu1 10 20 30 40 50 60 70 80\nintr 123\n"
        parsed = measure.parse_cpu_stat(text, [0])
        self.assertEqual(parsed, {"cpu0": dict(zip(measure.CPU_FIELDS, range(1, 9)))})
        with self.assertRaises(ValueError):
            measure.parse_cpu_stat("cpu0 1 2", [0])

    def test_optional_cgroup_exact_paths_and_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proc = root / "stat"
            proc.write_text("cpu0 1 2 3 4 5 6 7 8\n")
            (root / "cpu.stat").write_text("usage_usec 123\n")
            (root / "memory.current").write_text("456\n")
            (root / "io.stat").write_text("8:0 rbytes=789\n")
            record = measure.sample([0], proc, root)
            self.assertEqual(record["cpu_counters"]["cpu0"]["idle"], 4)
            self.assertEqual(record["proc_stat_path"], str(proc))
            self.assertEqual(record["cgroup_files"][str(root / "memory.current")], {"raw": "456\n"})
            self.assertIn("uncertain", record["cgroup_scope"])
            self.assertIn("not isolated process", record["cpu_scope"])
            self.assertIn("monotonic_seconds", record)
            missing = measure.sample([0], root / "missing", root / "missing-cgroup")
            self.assertIn("cpu_error", missing)
            self.assertEqual(missing["cgroup_files"], {})


class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.prefix = Path(self.directory.name) / "nested" / "phase"
        self.output = io.StringIO()
        self.real_popen = subprocess.Popen
        self.processes = []
        self.invocations = []

    def popen_without_linux_wrappers(self, argv, **kwargs):
        self.invocations.append((argv, kwargs))
        self.assertFalse(Path(argv[6]).exists(), "stale time output must be removed before spawning")
        Path(argv[6]).write_text("stub GNU time output\n")
        process = self.real_popen(argv[7:], **kwargs)
        self.processes.append(process)
        return process

    def run_measurement(self, script, sampler=None):
        with patch.object(measure.subprocess, "Popen", side_effect=self.popen_without_linux_wrappers), patch.object(
            measure, "sample", side_effect=sampler or (lambda cpus: {"cpus": cpus})
        ), redirect_stdout(self.output):
            return measure.measure(self.prefix, [0, 1], [0, 1, 2], [sys.executable, "-c", script])

    def summary(self):
        return json.loads(Path(f"{self.prefix}.summary.json").read_text())

    def test_success_logs_and_summary(self):
        status = self.run_measurement("import sys; print('child stdout'); print('child stderr', file=sys.stderr)")
        self.assertEqual(status, 0)
        log = Path(f"{self.prefix}.log").read_text()
        self.assertIn("child stdout", log)
        self.assertIn("child stderr", log)
        self.assertNotIn("child stdout", self.output.getvalue())
        self.assertEqual(len(self.output.getvalue().splitlines()), 2)
        summary = self.summary()
        self.assertEqual(summary["exit_code"], 0)
        self.assertEqual(summary["cpu_affinity"]["requested"], [0, 1])
        self.assertEqual(summary["command_argv"][0], sys.executable)
        self.assertGreater(summary["elapsed_wall_seconds"], 0)
        self.assertIn("not a delta", summary["rusage_children"]["scope"])
        self.assertIn("whole-process-tree peak", summary["rusage_children"]["scope"])
        self.assertGreaterEqual(summary["rusage_children"]["average_cpu_equivalents"], 0)
        records = Path(f"{self.prefix}.samples.jsonl").read_text().splitlines()
        self.assertEqual(len(records), summary["sample_count"])
        self.assertEqual(json.loads(records[0]), {"cpus": [0, 1, 2]})
        argv, kwargs = self.invocations[0]
        self.assertEqual(argv[:7], ["taskset", "--cpu-list", "0,1", "/usr/bin/time", "-v", "-o", f"{self.prefix}.time.txt"])
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(kwargs["stderr"], subprocess.STDOUT)

    def test_command_endpoints_and_stale_time(self):
        for status in (0, 37):
            with self.subTest(status=status):
                self.processes.clear()
                self.prefix.parent.mkdir(parents=True, exist_ok=True)
                Path(f"{self.prefix}.time.txt").write_text("stale time output\n")
                states = []

                def endpoints(_cpus):
                    state = "before_spawn" if not self.processes else self.processes[-1].poll()
                    states.append(state)
                    return {"state": state}

                self.assertEqual(self.run_measurement(f"raise SystemExit({status})", endpoints), status)
                self.assertEqual(states, ["before_spawn", status])
                summary = self.summary()
                self.assertEqual(summary["exit_code"], status)
                self.assertEqual(summary["sample_count"], 2)
                records = [json.loads(line) for line in
                           Path(f"{self.prefix}.samples.jsonl").read_text().splitlines()]
                self.assertEqual(records, [{"state": "before_spawn"}, {"state": status}])

    def test_child_signal_normalization(self):
        self.assertEqual(self.run_measurement("import os, signal; os.kill(os.getpid(), signal.SIGTERM)"), 143)
        self.assertEqual(measure.exit_status(-signal.SIGINT), 130)

    def test_helper_signals_kill_process_group_and_restore_handlers(self):
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(signum=signum):
                previous = signal.getsignal(signum)
                calls = 0

                def interrupt(_cpus):
                    nonlocal calls
                    calls += 1
                    if calls == 2:
                        os.kill(os.getpid(), signum)
                    return {"interrupted": calls == 2}

                with patch.object(measure.os, "killpg", wraps=os.killpg) as killpg:
                    status = self.run_measurement("import time; time.sleep(30)", interrupt)
                self.assertEqual(status, 128 + signum)
                killpg.assert_called_once_with(self.processes[-1].pid, signal.SIGKILL)
                self.assertEqual(self.processes[-1].returncode, -signal.SIGKILL)
                self.assertEqual(self.summary()["signal_received"], signum)
                self.assertEqual(self.summary()["sample_count"], 2)
                self.assertEqual(signal.getsignal(signum), previous)

    def test_sampler_exception_cleans_up(self):
        calls = 0

        def fail(_cpus):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("sample failed")
            return {"initial": True}

        with patch.object(measure.os, "killpg", wraps=os.killpg) as killpg:
            self.assertEqual(self.run_measurement("import time; time.sleep(30)", fail), 1)
        killpg.assert_called_once_with(self.processes[-1].pid, signal.SIGKILL)
        self.assertEqual(self.processes[-1].returncode, -signal.SIGKILL)
        self.assertIn("sample failed", self.summary()["error"])

    def test_spawn_failure(self):
        self.prefix.parent.mkdir(parents=True, exist_ok=True)
        stale_time = Path(f"{self.prefix}.time.txt")
        stale_time.write_text("stale time output\n")
        with patch.object(measure.subprocess, "Popen", side_effect=FileNotFoundError("taskset")), patch.object(
            measure, "sample", return_value={"initial": True}
        ), redirect_stdout(self.output):
            status = measure.measure(self.prefix, [0], [0], ["unused"])
        self.assertEqual(status, 127)
        self.assertFalse(stale_time.exists())
        self.assertEqual(self.summary()["sample_count"], 1)
        self.assertIn("FileNotFoundError", self.summary()["error"])

    def test_samples_flushed_while_running(self):
        calls = 0

        def sample(_cpus):
            nonlocal calls
            calls += 1
            if calls == 2:
                records = Path(f"{self.prefix}.samples.jsonl").read_text().splitlines()
                self.assertEqual(len(records), 1)
                self.assertIsNone(self.processes[-1].poll())
                os.kill(os.getpid(), signal.SIGTERM)
            return {"sequence": calls}

        self.assertEqual(self.run_measurement("import time; time.sleep(30)", sample), 143)
        self.assertEqual(self.summary()["sample_count"], 2)


if __name__ == "__main__":
    unittest.main()
