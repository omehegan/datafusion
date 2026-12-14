#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

"""Scaling contracts: synthetic sysfs and Cargo; never compile real Rust code."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / '.buildkite/scaling.sh').read_text()
HELPER = SCRIPT.split("<<'SCALING_PY'\n", 1)[1].split('\nSCALING_PY', 1)[0]
PARSERS = {'__name__': 'contract_parsers'}
exec(compile(HELPER, 'scaling.sh:SCALING_PY', 'exec'), PARSERS)
FEATURES = 'serde,avro,json,backtrace,integration-tests,parquet_encryption,substrait'
SCOPE = ['--profile', 'ci', '--exclude', 'datafusion-examples', '--exclude',
         'ffi_example_table_provider', '--exclude', 'datafusion-cli', '--workspace',
         '--lib', '--tests', '--bins', '--features', FEATURES]
SMOKE_SCOPE = ['--profile', 'ci', '-p', 'datafusion-common', '--lib']
RUNTIME = {
    'RUST_BACKTRACE': '1', 'CARGO_INCREMENTAL': '0',
    'CARGO_HTTP_MULTIPLEXING': 'false', 'CARGO_NET_RETRY': '10', 'CARGO_HTTP_RETRY': '10',
}
KEYS = [*RUNTIME, 'RUSTFLAGS', 'RUSTDOCFLAGS', 'CARGO_ENCODED_RUSTFLAGS',
        'CARGO_TARGET_DIR', 'CARGO_LLVM_COV_TARGET_DIR', 'CARGO_LLVM_COV_BUILD_DIR',
        'LLVM_PROFILE_FILE', 'CARGO_LLVM_COV_STALE', 'ARROW_TEST_DATA', 'PARQUET_TEST_DATA']
STUB = r'''
import json
import os
from pathlib import Path
import shlex
import sys

name = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ['COMMAND_LOG'], 'a') as output:
    output.write(json.dumps(dict(cmd=[name] + args, env={
        key: os.environ.get(key) for key in json.loads(os.environ['ENV_KEYS'])})) + '\n')
if name == 'cargo' and args[:2] == ['llvm-cov', 'show-env']:
    assert os.environ['RUSTFLAGS'] == '-C debuginfo=line-tables-only'
    assert 'LLVM_PROFILE_FILE' not in os.environ
    assert 'CARGO_LLVM_COV_STALE' not in os.environ
    build = os.environ['CARGO_TARGET_DIR']
    print('show-env warning goes to stderr only', file=sys.stderr)
    for key, value in {
        'CARGO_LLVM_COV_TARGET_DIR': build,
        'CARGO_LLVM_COV_BUILD_DIR': build + ('/wrong' if os.environ.get('WRONG_DIR') else ''),
        'LLVM_PROFILE_FILE': build + '/profiles/%p-%m.profraw',
        'RUSTFLAGS': os.environ['RUSTFLAGS'] + ' -C instrument-coverage',
    }.items():
        print('export ' + key + '=' + shlex.quote(value))
elif name == 'cargo' and args[:1] == ['test']:
    build = Path(os.environ['CARGO_TARGET_DIR'])
    marker = build / 'compiled'
    if '--no-run' in args:
        assert not marker.exists(), 'compile must use an empty build directory'
        build.mkdir(parents=True, exist_ok=True)
        marker.write_text('compiled')
    else:
        assert marker.exists(), 'test must use the compiled binary set'
    assert os.environ['RUSTFLAGS'].count('instrument-coverage') == 1
    if os.environ.get('FAIL_TEST') and '--no-run' not in args:
        print('FAILED PHASE DIAGNOSTIC', flush=True)
        sys.exit(37)
    if not os.environ.get('NO_ARTIFACTS'):
        print(json.dumps(dict(reason='compiler-artifact', fresh=(
            '--no-run' not in args and not os.environ.get('REBUILD')), executable='test-binary')))
    if not os.environ.get('NO_FINISHED'):
        print(json.dumps(dict(reason='build-finished', success=True)))
elif name == 'cargo' and args[:2] == ['llvm-cov', 'report']:
    if not os.environ.get('NO_REPORT'):
        Path(args[args.index('--output-path') + 1]).write_text('{"coverage": {}}')
elif name == 'git' and args == ['rev-parse', 'HEAD']:
    print('0123456789abcdef')
else:
    print('stub ' + name)
'''
MEASURE = r'''
import json
import os
from pathlib import Path
import subprocess
import sys

args = sys.argv[1:]
assert args[0] == '--output' and args[2] == '--cpus' and args[4] == '--'
with open(os.environ['COMMAND_LOG'], 'a') as output:
    output.write(json.dumps(dict(cmd=['measure'] + args)) + '\n')
with open(args[1] + '.log', 'w') as log:
    status = subprocess.call(args[5:], stdout=log, stderr=subprocess.STDOUT)
Path(args[1] + '.summary.json').write_text(json.dumps(dict(exit_code=status)))
sys.exit(status)
'''


def make_topology(directory, cpus):
    for index, cpu in enumerate(cpus):
        topo = directory / f'cpu{cpu}' / 'topology'
        topo.mkdir(parents=True)
        pair = cpus[index // 2 * 2:index // 2 * 2 + 2]
        for name, value in {'physical_package_id': index // 4, 'core_id': (index // 2) % 2,
                            'thread_siblings_list': ','.join(map(str, pair))}.items():
            (topo / name).write_text(str(value))


class ParserTests(unittest.TestCase):
    def test_topology_selection_and_rejections(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            cpus = [2, 10, 3, 11, 4, 12, 5, 13]
            make_topology(directory, cpus)
            select = PARSERS['topology']
            result = select(cpus, directory)
            self.assertEqual(result['cpus_4'], [2, 3, 4, 5])
            self.assertEqual(result['cpus_8'], sorted(cpus))
            for invalid in (cpus[:7], cpus + [14], cpus[:7] + [cpus[0]]):
                with self.assertRaises(ValueError):
                    select(invalid, directory)
            sibling = directory / 'cpu2/topology/thread_siblings_list'
            sibling.write_text('2,10,18')
            with self.assertRaises(ValueError):
                select(cpus, directory)
            sibling.write_text('2,10')
            (directory / 'cpu2/topology/core_id').write_text('99')
            with self.assertRaises(ValueError):
                select(cpus, directory)

    def test_freshness_requires_artifacts_and_success(self):
        parse = PARSERS['freshness']
        artifact = {'reason': 'compiler-artifact', 'fresh': True}
        finished = {'reason': 'build-finished', 'success': True}

        def log(*messages):
            return 'test output\n' + '\n'.join(map(json.dumps, messages))

        self.assertTrue(parse(log(artifact, finished), True)['valid'])
        for messages in ((finished,), (artifact,), (artifact, {**finished, 'success': False}),
                         ({**artifact, 'fresh': False}, finished),
                         ({'reason': 'compiler-artifact'}, finished),
                         (artifact, finished, finished)):
            with self.subTest(messages=messages):
                self.assertFalse(parse(log(*messages), True)['valid'])
        cold = log({**artifact, 'fresh': False}, finished)
        self.assertTrue(parse(cold, False)['valid'])
        self.assertFalse(parse(log(artifact, finished) + '\n{bad json', True)['valid'])


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='scaling-contract-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.cpus = [2, 10, 3, 11, 4, 12, 5, 13]
        self.sysfs = self.root / 'sysfs'
        make_topology(self.sysfs, self.cpus)
        self.log = self.root / 'commands.jsonl'
        for command in ('cargo', 'rustc', 'git'):
            path = self.bin / command
            path.write_text(f'#!{sys.executable}\n' + STUB)
            path.chmod(0o755)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(('CARGO_', 'LLVM_', 'RUST', 'BUILDKITE_SCALING_'))}
        self.env.update(PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        COMMAND_LOG=str(self.log), ENV_KEYS=json.dumps(KEYS),
                        CARGO_LLVM_COV_STALE='inherited-coverage',
                        LLVM_PROFILE_FILE='inherited.profraw',
                        RUSTFLAGS='inherited instrumentation',
                        CARGO_ENCODED_RUSTFLAGS='inherited encoded instrumentation',
                        AWS_SECRET_ACCESS_KEY='must-not-be-recorded',
                        ARROW_TEST_DATA=str(self.root / 'custom-arrow'),
                        PARQUET_TEST_DATA='custom-parquet')
        for directory in (self.root / 'custom-arrow', self.repo / 'custom-parquet'):
            directory.mkdir()
        self.put('.buildkite/measure.py', MEASURE)
        self.put('.buildkite/test_scaling.py', Path(__file__).read_text())
        for name in ('Cargo.lock', 'rust-toolchain.toml', 'xtask/src/ci_steps.rs',
                     '.github/actions/setup-rust-runtime/action.yaml', '.buildkite/run.sh'):
            self.put(name, 'fingerprint fixture\n')
        self.install_runner()

    def put(self, name, contents):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)

    def install_runner(self):
        # Only the OS/affinity input is substituted. All production topology
        # validation, shell orchestration and JSON validation remain intact.
        fixture = SCRIPT.replace("if sys.platform != 'linux' or not hasattr(os, 'sched_getaffinity'):",
                                 'if False:')
        fixture = fixture.replace("topology(os.sched_getaffinity(0), '/sys/devices/system/cpu')",
                                  f'topology({self.cpus!r}, {str(self.sysfs)!r})')
        self.put('.buildkite/scaling.sh', fixture)

    def run_scaling(self, order='4,8', status=0, **env):
        self.log.write_text('')
        result = subprocess.run(['bash', str(self.repo / '.buildkite/scaling.sh'), order],
                                cwd=self.root, env={**self.env, **env},
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.stdout = result.stdout + result.stderr
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    @property
    def output(self):
        return self.repo / 'target/buildkite-demo/scaling'

    def test_full_orders_scope_affinity_environment_and_cleanup(self):
        for order in ('4,8', '8,4'):
            with self.subTest(order=order):
                calls = self.run_scaling(order)
                commands = [call['cmd'] for call in calls]
                self.assertEqual(commands.count(['git', 'submodule', 'update', '--init', '--recursive']), 1)
                self.assertEqual(commands.count(['cargo', 'fetch', '--locked']), 1)
                measured = [call['cmd'] for call in calls if call['cmd'][0] == 'measure']
                expected = []
                for compile_cpu in order.split(','):
                    expected.append((f'compile-{compile_cpu}', compile_cpu, 'compile'))
                    for test_cpu in reversed(order.split(',')):
                        name = f'compile-{compile_cpu}-test-{test_cpu}'
                        expected.extend([(name, test_cpu, 'test'), (name + '-report', '8', 'report')])
                self.assertEqual(len(measured), 10)
                for call, (name, cpu, kind) in zip(measured, expected):
                    self.assertEqual(call[2], str(self.output / name))
                    self.assertEqual(call[4], '2,3,4,5' if cpu == '4' else '2,3,4,5,10,11,12,13')
                    command = call[6:]
                    if kind in ('compile', 'test'):
                        tail = (['--no-run'] if kind == 'compile' else []) + [
                            '--message-format=json-render-diagnostics', '--locked', '--offline']
                        self.assertEqual(command, ['cargo', 'test', *SCOPE, *tail])
                    else:
                        self.assertEqual(command[:5], ['cargo', 'llvm-cov', 'report', '--profile', 'ci'])
                        self.assertIn('--offline', command)
                        self.assertTrue(Path(command[command.index('--output-path') + 1]).is_file())
                clean = ['cargo', 'llvm-cov', 'clean', '--profraw-only']
                self.assertEqual(commands.count(clean), 4)
                for index, command in enumerate(commands):
                    if command[:2] == ['cargo', 'test'] and '--no-run' not in command:
                        self.assertEqual(commands[index - 2], clean)
                tests = [call for call in calls if call['cmd'][:2] == ['cargo', 'test']]
                for call in tests:
                    for key, value in RUNTIME.items():
                        self.assertEqual(call['env'][key], value)
                    self.assertEqual(call['env']['ARROW_TEST_DATA'], str(self.root / 'custom-arrow'))
                    self.assertEqual(call['env']['PARQUET_TEST_DATA'], str(self.repo / 'custom-parquet'))
                    self.assertIsNone(call['env']['CARGO_LLVM_COV_STALE'])
                    self.assertIsNone(call['env']['CARGO_ENCODED_RUSTFLAGS'])
                    self.assertEqual(call['env']['CARGO_TARGET_DIR'], str(self.repo / 'target/scaling-build'))
                self.assertEqual(len(list(self.output.glob('*.freshness.json'))), 6)
                self.assertEqual(len(list(self.output.glob('*.codecov.json'))), 4)
                self.assertFalse((self.repo / 'target/scaling-build').exists())
                for artifact in self.output.iterdir():
                    self.assertNotIn('must-not-be-recorded', artifact.read_text())

    def test_smoke_has_one_compile_both_tests_and_no_submodule_update(self):
        calls = self.run_scaling('8,4', BUILDKITE_SCALING_SMOKE='1')
        commands = [call['cmd'] for call in calls]
        tests = [command for command in commands if command[:2] == ['cargo', 'test']]
        self.assertEqual(len(tests), 3)
        self.assertEqual(sum('--no-run' in command for command in tests), 1)
        for command in tests:
            self.assertEqual(command[2:2 + len(SMOKE_SCOPE)], SMOKE_SCOPE)
        self.assertNotIn(['git', 'submodule', 'update', '--init', '--recursive'], commands)
        self.assertEqual(len(list(self.output.glob('*.codecov.json'))), 2)

    def test_freshness_failures_preserve_build_and_explain_failure(self):
        for key in ('REBUILD', 'NO_ARTIFACTS', 'NO_FINISHED'):
            with self.subTest(key=key):
                self.run_scaling(status=1, **{key: '1'})
                self.assertTrue((self.repo / 'target/scaling-build/compiled').exists())
                self.assertIn('Cargo artifact validation failed', self.stdout)
                results = list(self.output.glob('*.freshness.json'))
                self.assertTrue(any(not json.loads(path.read_text())['valid'] for path in results))

    def test_measure_failure_prints_log_tail_and_stops(self):
        calls = self.run_scaling(status=37, FAIL_TEST='1')
        self.assertIn('FAILED PHASE DIAGNOSTIC', self.stdout)
        self.assertTrue((self.repo / 'target/scaling-build').exists())
        self.assertFalse(any(call['cmd'][:3] == ['cargo', 'llvm-cov', 'report'] for call in calls))

    def test_missing_report_and_wrong_show_env_paths_fail(self):
        self.run_scaling(status=1, NO_REPORT='1')
        self.assertTrue((self.repo / 'target/scaling-build').exists())
        self.run_scaling(status=1, WRONG_DIR='1')
        self.assertIn('fixed scaling build directory', self.stdout)

    def test_invalid_order_runs_no_commands(self):
        self.assertEqual(self.run_scaling('4', status=2), [])

    @unittest.skipUnless(sys.platform == 'linux' and shutil.which('taskset')
                         and Path('/usr/bin/time').exists(), 'real helper requires Linux')
    def test_linux_smoke_with_real_measure_helper_and_stub_cargo(self):
        allowed = sorted(os.sched_getaffinity(0))
        if len(allowed) < 8:
            self.skipTest('real helper integration needs eight allowed CPUs')
        self.cpus = allowed[:8]
        shutil.rmtree(self.sysfs)
        make_topology(self.sysfs, self.cpus)
        self.install_runner()
        self.put('.buildkite/measure.py', (ROOT / '.buildkite/measure.py').read_text())
        self.run_scaling(BUILDKITE_SCALING_SMOKE='1')
        summaries = list(self.output.glob('*.summary.json'))
        self.assertEqual(len(summaries), 5)
        for summary in summaries:
            data = json.loads(summary.read_text())
            self.assertEqual(data['exit_code'], 0)
            self.assertGreaterEqual(data['sample_count'], 1)
            for artifact in data['artifacts'].values():
                self.assertTrue(Path(artifact).is_file())


if __name__ == '__main__':
    unittest.main()
