#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

"""Measure a Linux command without sending its output to the CI console."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import resource
import signal
import subprocess
import sys
import time


CPU_FIELDS = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")
CPU_SCOPE = (
    "Per-logical-CPU machine/VM counters from /proc/stat, not isolated process "
    "usage. Other workloads on these CPUs contribute. Counters are raw clock ticks."
)
CGROUP_SCOPE = (
    "Root/current cgroup filesystem view; relationship to this job is uncertain. "
    "These values are not claimed to measure only this command or job."
)


def validate_cpus(value):
    if not re.fullmatch(r"[0-9]+(?:,[0-9]+)*", value):
        raise ValueError("--cpus must be a nonempty comma-separated list of nonnegative integers")
    cpus = [int(item) for item in value.split(",")]
    if len(cpus) != len(set(cpus)):
        raise ValueError("--cpus must not contain duplicates")
    if sys.platform != "linux" or not hasattr(os, "sched_getaffinity"):
        raise ValueError("measurement requires Linux sched_getaffinity")
    allowed = sorted(os.sched_getaffinity(0))
    if not set(cpus).issubset(allowed):
        raise ValueError(f"requested CPUs must be a subset of allowed CPUs {allowed}")
    return cpus, allowed


def parse_cpu_stat(text, cpus):
    """Keep the first eight counters; guest time is already included in user/nice."""
    wanted = {f"cpu{cpu}" for cpu in cpus}
    result = {}
    for line in text.splitlines():
        fields = line.split()
        if fields and fields[0] in wanted:
            if len(fields) < 9:
                raise ValueError(f"incomplete /proc/stat counters for {fields[0]}")
            result[fields[0]] = dict(zip(CPU_FIELDS, map(int, fields[1:9])))
    return result


def sample(cpus, proc_stat=Path("/proc/stat"), cgroup=Path("/sys/fs/cgroup")):
    record = {
        "wall_time_utc": datetime.now(timezone.utc).isoformat(),
        "monotonic_seconds": time.monotonic(),
        "cpu_scope": CPU_SCOPE,
        "proc_stat_path": str(proc_stat),
    }
    try:
        record["cpu_counters"] = parse_cpu_stat(proc_stat.read_text(), cpus)
    except (OSError, ValueError) as error:
        record["cpu_error"] = str(error)
    record["cgroup_scope"] = CGROUP_SCOPE
    record["cgroup_files"] = {}
    for name in ("cpu.stat", "memory.current", "io.stat"):
        path = cgroup / name
        try:
            record["cgroup_files"][str(path)] = {"raw": path.read_text()}
        except OSError:
            pass  # These optional files may be absent or inaccessible.
    return record


def exit_status(returncode):
    return 128 - returncode if returncode < 0 else returncode


def measure(prefix, cpus, allowed, command):
    prefix = Path(prefix)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    paths = {name: Path(f"{prefix}.{name}") for name in
             ("log", "time.txt", "samples.jsonl", "summary.json")}
    wrapped = ["taskset", "--cpu-list", ",".join(map(str, cpus)),
               "/usr/bin/time", "-v", "-o", str(paths["time.txt"]), *command]
    interrupted = None

    def on_signal(signum, _frame):
        nonlocal interrupted
        interrupted = signum

    previous_handlers = {}
    process = None
    count = 0
    code = 1
    error = None
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic()
    wall_started = datetime.now(timezone.utc).isoformat()
    print(f"measurement start: {prefix}", flush=True)
    try:
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous_handlers[signum] = signal.signal(signum, on_signal)
        paths["time.txt"].unlink(missing_ok=True)
        with paths["log"].open("wb") as log, paths["samples.jsonl"].open("w") as samples:
            def write_sample():
                nonlocal count
                samples.write(json.dumps(sample(allowed)) + "\n")
                samples.flush()
                count += 1

            write_sample()
            if interrupted is None:
                process = subprocess.Popen(wrapped, stdout=log, stderr=subprocess.STDOUT,
                                           start_new_session=True)
            while process is not None and interrupted is None:
                try:
                    code = exit_status(process.wait(timeout=1.0))
                    if interrupted is None:
                        write_sample()
                    break
                except subprocess.TimeoutExpired:
                    if interrupted is None:
                        write_sample()
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        code = 127 if isinstance(exc, FileNotFoundError) else 1
    finally:
        try:
            if process is not None:
                # Kill the group even if its leader exited: descendants can outlive it.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
        finally:
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
    if interrupted is not None:
        code = 128 + interrupted
    elapsed = time.monotonic() - started
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    user = after.ru_utime - before.ru_utime
    system = after.ru_stime - before.ru_stime
    summary = {
        "command_argv": command,
        "cpu_affinity": {"requested": cpus, "parent_allowed": allowed,
                         "enforcement": "taskset --cpu-list (inherited; command can change it)"},
        "started_at_utc": wall_started,
        "elapsed_wall_seconds": elapsed,
        "exit_code": code,
        "signal_received": interrupted,
        "rusage_children": {
            "user_seconds_delta": user,
            "system_seconds_delta": system,
            "average_cpu_equivalents": (user + system) / elapsed if elapsed else None,
            "max_child_rss_kib": after.ru_maxrss,
            "scope": "RUSAGE_CHILDREN of the helper (reaped children, including wrappers). "
                     "CPU times are deltas. RSS is the cumulative maximum child RSS, "
                     "not a delta or a simultaneous whole-process-tree peak; prior "
                     "children can affect it.",
        },
        "sample_count": count,
        "sampler_scope": CPU_SCOPE + " " + CGROUP_SCOPE,
        "artifacts": {name: str(path) for name, path in paths.items()},
    }
    if error:
        summary["error"] = error
    paths["summary.json"].write_text(json.dumps(summary, indent=2) + "\n")
    print(f"measurement end: exit={code} elapsed={elapsed:.3f}s samples={count}", flush=True)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, help="artifact path prefix")
    parser.add_argument("--cpus", required=True, help="unique logical CPU IDs, e.g. 0,1,2,3")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("a command is required after --")
    try:
        cpus, allowed = validate_cpus(args.cpus)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    return measure(args.output, cpus, allowed, command)


if __name__ == "__main__":
    sys.exit(main())
