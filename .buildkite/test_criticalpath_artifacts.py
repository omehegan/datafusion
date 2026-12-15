#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

"""Native handoff contracts using real git/GNU tar/gzip and stubbed agent/time.

Run with python3 -m unittest discover -s .buildkite -p test_criticalpath_artifacts.py.
On macOS, install GNU tar (gtar); the tests otherwise use only the standard library.
"""

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest


SCRIPT = Path(__file__).with_name('criticalpath-artifacts.sh')
STUB = r'''
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

args = sys.argv[1:]
if Path(sys.argv[0]).name in ('time', 'gtime'):
    if args == ['--version']:
        print('BSD time' if os.environ.get('BAD_TIME') else 'GNU time stub')
        sys.exit(0)
    assert args[:2] == ['-v', '-o'], args
    result = subprocess.call(args[3:])
    Path(args[2]).write_text('GNU time stub: exit status %s\n' % result)
    sys.exit(result)
with open(os.environ['AGENT_LOG'], 'a') as stream:
    stream.write(json.dumps(args) + '\n')
if os.environ.get('FAIL_AGENT') == args[1]:
    sys.exit(37)
assert args[:1] == ['artifact'], args
assert args[2] == 'target/criticalpath-handoff/*', args
store = Path(os.environ['ARTIFACT_STORE'])
local = Path('target/criticalpath-handoff')
if args[1] == 'upload':
    assert len(args) == 3, args
    store.mkdir(exist_ok=True)
    for path in local.iterdir():
        shutil.copy2(path, store / path.name)
elif args[1] == 'download':
    assert args[3:] == ['.', '--step', 'criticalpath-check', '--build', os.environ['BUILDKITE_BUILD_ID']], args
    local.mkdir(parents=True, exist_ok=True)
    for path in store.iterdir():
        shutil.copy2(path, local / path.name)
else:
    raise AssertionError(args)
'''


def gnu_tar():
    for name in ('gtar', 'tar'):
        command = shutil.which(name)
        if command and 'GNU tar' in subprocess.check_output([command, '--version'], text=True):
            return command
    return None


@unittest.skipUnless(gnu_tar(), 'GNU tar is required (gtar on macOS)')
class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='criticalpath-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name in ('time', 'gtime', 'buildkite-agent'):
            path = self.bin / name
            path.write_text(f'#!{sys.executable}\n' + STUB)
            path.chmod(0o755)
        self.producer = self.root / 'producer'
        self.producer.mkdir()
        self.git(self.producer, 'init', '-q')
        self.git(self.producer, 'config', 'user.name', 'Artifact Test')
        self.git(self.producer, 'config', 'user.email', 'test@example.invalid')
        (self.producer / '.buildkite').mkdir()
        shutil.copy2(SCRIPT, self.producer / '.buildkite' / SCRIPT.name)
        (self.producer / 'Cargo.lock').write_text('lock version = 1\n')
        (self.producer / 'source.rs').write_text('fn main() {}\n')
        (self.producer / 'source link').symlink_to('source.rs')
        (self.producer / '.gitignore').write_text('/target\n')
        self.git(self.producer, 'add', '.')
        self.git(self.producer, 'commit', '-qm', 'fixture')
        (self.producer / '.buildkite/local.env').write_text('TOKEN_SECRET_SENTINEL')
        (self.producer / '.env').write_text('TOKEN_SECRET_SENTINEL')
        self.consumer = self.root / 'consumer'
        self.git(self.root, 'clone', '-q', str(self.producer), str(self.consumer))
        self.volume = self.root / 'producer-volume'
        (self.volume / 'ci' / '.fingerprint').mkdir(parents=True)
        (self.volume / 'ci' / '.fingerprint' / 'crate').write_text('fingerprint')
        (self.volume / 'ci' / 'library.rmeta').write_text('compiled check output')
        (self.volume / 'debug' / '.fingerprint').mkdir(parents=True)
        (self.volume / 'debug' / '.fingerprint' / 'xtask').write_text('producer dev metadata')
        (self.volume / 'debug' / 'datafusion-xtask').write_text('producer-root-specific binary')
        (self.producer / 'target').symlink_to(self.volume, target_is_directory=True)
        old = self.volume / 'criticalpath-handoff'
        old.mkdir()
        (old / 'stale.tar.gz').write_text('old archive must not recurse')
        self.home = self.root / 'cargo-producer'
        registry = self.home / 'registry' / 'src' / 'index' / 'crate'
        registry.mkdir(parents=True)
        (registry / 'false').mkdir()
        (registry / 'false' / 'skip').write_text('excluded')
        (registry / 'lib.rs').write_text('crate source')
        (registry / 'nested' / 'false').mkdir(parents=True)
        (registry / 'nested' / 'false' / 'keep').write_text('not the anchored false')
        (self.home / 'credentials.toml').write_text('CARGO_SECRET_SENTINEL')
        self.store = self.root / 'store'
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        CARGO_HOME=str(self.home), ARTIFACT_STORE=str(self.store),
                        AGENT_LOG=str(self.root / 'agent.jsonl'),
                        BUILDKITE_BUILD_ID='same-build-id',
                        BUILDKITE_CRITICALPATH_IMAGE='image@sha256:fixture',
                        BUILDKITE_AGENT_ACCESS_TOKEN='TOKEN_SECRET_SENTINEL')
        self.stamp = 1600000000123456789
        for name in ('source.rs', 'source link'):
            os.utime(self.producer / name, ns=(self.stamp, self.stamp), follow_symlinks=False)

    def git(self, root, *args):
        return subprocess.check_output(['git', '-C', str(root), *args], stderr=subprocess.STDOUT)

    def run_script(self, root, *args, env=None, success=True):
        result = subprocess.run(['bash', str(root / '.buildkite' / SCRIPT.name), *args],
                                cwd=self.root, env=self.env if env is None else env,
                                text=True, capture_output=True)
        self.assertFalse(list((root / 'target').glob('.criticalpath-staging.*')))
        if root == self.producer:
            self.assertTrue((root / 'target').is_symlink())
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def pack(self):
        return self.run_script(self.producer, 'pack')

    def restore(self, success=True, **updates):
        return self.run_script(self.consumer, 'restore',
                               env=dict(self.env, CARGO_HOME=str(self.root / 'cargo-consumer'), **updates),
                               success=success)

    def manifest(self):
        return json.loads((self.store / 'manifest.json').read_text())

    def write_manifest(self, manifest):
        (self.store / 'manifest.json').write_text(json.dumps(manifest))

    def assert_not_extracted(self):
        self.assertFalse((self.consumer / 'target' / 'ci').exists())
        self.assertFalse((self.root / 'cargo-consumer').exists())
        phases = self.consumer / 'target/buildkite-demo/criticalpath-artifacts/phases.tsv'
        if phases.exists():
            self.assertNotIn('restore-restore', phases.read_text())

    def test_round_trip_symlinks_timestamps_scoping_and_secrets(self):
        stale = self.volume / 'buildkite-demo/old-measurements'
        stale.mkdir(parents=True)
        (stale / 'evidence.json').write_text('stale measurement')
        packed = self.pack()
        pack_output = self.producer / 'target/buildkite-demo/criticalpath-artifacts'
        self.assertIn('pack-publish\t0', (pack_output / 'phases.tsv').read_text())
        self.assertTrue((pack_output / 'pack-publish.time.txt').exists())
        consumer_volume = self.root / 'consumer-volume'
        consumer_volume.mkdir()
        (self.consumer / 'target').symlink_to(consumer_volume, target_is_directory=True)
        restored = self.restore()
        self.assertTrue((self.producer / 'target').is_symlink())
        self.assertTrue((self.consumer / 'target').is_symlink())
        self.assertEqual((consumer_volume / 'ci/library.rmeta').read_text(), 'compiled check output')
        self.assertEqual((consumer_volume / 'ci/.fingerprint/crate').read_text(), 'fingerprint')
        self.assertFalse((consumer_volume / 'debug').exists())
        self.assertEqual((self.consumer / 'source.rs').stat().st_mtime_ns, self.stamp)
        self.assertTrue((self.consumer / 'source link').is_symlink())
        self.assertEqual(os.readlink(self.consumer / 'source link'), 'source.rs')
        self.assertEqual((self.consumer / 'source link').lstat().st_mtime_ns, self.stamp)
        registry = self.root / 'cargo-consumer/registry/src/index/crate'
        self.assertTrue((registry / 'lib.rs').exists())
        self.assertFalse((registry / 'false').exists())
        self.assertTrue((registry / 'nested/false/keep').exists())
        self.assertEqual(set(p.name for p in self.store.iterdir()),
                         {'manifest.json', 'check-workspace.tar.gz', 'check-registry.tar.gz'})
        manifest = self.manifest()
        self.assertEqual(manifest['source_sha'], self.git(self.producer, 'rev-parse', 'HEAD').decode().strip())
        self.assertEqual(manifest['producer_checkout_path'], str(self.producer.resolve()))
        self.assertEqual(manifest['lock_sha256'], hashlib.sha256((self.producer / 'Cargo.lock').read_bytes()).hexdigest())
        for name in ('check-workspace.tar.gz', 'check-registry.tar.gz'):
            with tarfile.open(self.store / name) as archive:
                names = archive.getnames()
                self.assertFalse(any('criticalpath-handoff' in n for n in names))
                self.assertFalse(any('.criticalpath-staging.' in n for n in names))
                self.assertFalse(any(n == 'target/buildkite-demo' or n.startswith('target/buildkite-demo/')
                                     for n in names))
                self.assertFalse(any(n == 'target/debug' or n.startswith('target/debug/') for n in names))
                self.assertFalse(any('credentials' in n or '.git/' in n for n in names))
                if 'workspace' in name:
                    self.assertIn('.buildkite/' + SCRIPT.name, names)
                    self.assertFalse(archive.getmember('target').issym())
                contents = b''.join(archive.extractfile(m).read() for m in archive if m.isfile())
                self.assertNotIn(b'TOKEN_SECRET_SENTINEL', contents)
                self.assertNotIn(b'CARGO_SECRET_SENTINEL', contents)
        logs = (self.root / 'agent.jsonl').read_text()
        self.assertEqual([json.loads(line) for line in logs.splitlines()], [
            ['artifact', 'upload', 'target/criticalpath-handoff/*'],
            ['artifact', 'download', 'target/criticalpath-handoff/*', '.', '--step',
             'criticalpath-check', '--build', 'same-build-id'],
        ])
        output = self.consumer / 'target/buildkite-demo/criticalpath-artifacts'
        evidence = json.loads((output / 'restore-evidence.json').read_text())
        self.assertEqual(evidence['consumer_checkout_path'], str(self.consumer.resolve()))
        self.assertTrue(evidence['target_ci_nonempty'])
        self.assertTrue(evidence['target_ci_fingerprint_exists'])
        phases = (output / 'phases.tsv').read_text()
        for phase in ('download', 'verify', 'restore', 'source', 'identity', 'evidence'):
            self.assertIn(f'restore-{phase}\t0', phases)
            self.assertTrue((output / f'restore-{phase}.time.txt').exists())
        self.assertNotIn('SECRET_SENTINEL', packed.stdout + packed.stderr + restored.stdout + restored.stderr + logs)

    def test_dev_profile_is_excluded_not_deleted_on_restore(self):
        self.pack()
        with tarfile.open(self.store / 'check-workspace.tar.gz') as archive:
            names = archive.getnames()
            self.assertFalse(any(n == 'target/debug' or n.startswith('target/debug/') for n in names))
            self.assertIn('target/ci/library.rmeta', names)
            self.assertIn('target/ci/.fingerprint/crate', names)
        consumer_debug = self.consumer / 'target/debug'
        consumer_debug.mkdir(parents=True)
        local_xtask = consumer_debug / 'datafusion-xtask'
        local_xtask.write_text('consumer-local binary')
        self.restore()
        self.assertEqual(local_xtask.read_text(), 'consumer-local binary')
        self.assertFalse((consumer_debug / '.fingerprint/xtask').exists())
        self.assertEqual((self.consumer / 'target/ci/library.rmeta').read_text(), 'compiled check output')

    def test_symlinked_registry_restores_contents_into_regular_registry(self):
        hosted = self.root / 'registry-volume'
        hosted.mkdir()
        registry_volume = hosted / 'registry'
        (self.home / 'registry').rename(registry_volume)
        (self.home / 'registry').symlink_to(registry_volume, target_is_directory=True)
        (hosted / 'credentials.toml').write_text('OUTSIDE_REGISTRY_SECRET_SENTINEL')
        consumer_registry = self.root / 'cargo-consumer/registry'
        consumer_registry.mkdir(parents=True)
        self.pack()
        with tarfile.open(self.store / 'check-registry.tar.gz') as archive:
            self.assertTrue(archive.getmember('registry').isdir())
            self.assertTrue(all(m.name == 'registry' or m.name.startswith('registry/')
                                for m in archive))
            self.assertFalse(any('credentials' in m.name for m in archive))
            contents = b''.join(archive.extractfile(m).read() for m in archive if m.isfile())
            self.assertNotIn(b'CARGO_SECRET_SENTINEL', contents)
            self.assertNotIn(b'OUTSIDE_REGISTRY_SECRET_SENTINEL', contents)
        self.restore()
        self.assertTrue((self.home / 'registry').is_symlink())
        self.assertFalse(consumer_registry.is_symlink())
        self.assertEqual((consumer_registry / 'src/index/crate/lib.rs').read_text(), 'crate source')
        self.assertFalse((consumer_registry / 'src/index/crate/false').exists())
        self.assertEqual((consumer_registry / 'src/index/crate/nested/false/keep').read_text(),
                         'not the anchored false')
        self.assertFalse((consumer_registry.parent / 'credentials.toml').exists())
        source_link = self.consumer / 'source link'
        self.assertTrue(source_link.is_symlink())
        self.assertEqual(os.readlink(source_link), 'source.rs')
        self.assertEqual(source_link.lstat().st_mtime_ns, self.stamp)

    def test_identity_mismatches_stop_before_extraction(self):
        self.pack()
        original = self.manifest()
        for field in ('source_sha', 'lock_sha256', 'image', 'producer_checkout_path'):
            with self.subTest(field=field):
                changed = dict(original, **{field: '' if field == 'producer_checkout_path' else 'wrong'})
                self.write_manifest(changed)
                self.restore(success=False)
                self.assert_not_extracted()
        self.write_manifest(original)
        (self.consumer / 'Cargo.lock').write_text('different lock')
        self.restore(success=False)
        self.assert_not_extracted()

    def test_missing_corrupt_and_wrong_size_artifacts_stop_before_extraction(self):
        self.pack()
        for name in ('manifest.json', 'check-workspace.tar.gz', 'check-registry.tar.gz'):
            path = self.store / name
            saved = path.read_bytes()
            for contents in (None, b'corrupted'):
                with self.subTest(name=name, contents=contents):
                    if contents is None:
                        path.unlink()
                    else:
                        path.write_bytes(contents)
                    self.restore(success=False)
                    self.assert_not_extracted()
                    path.write_bytes(saved)
        manifest = self.manifest()
        manifest['archives']['check-workspace.tar.gz']['size'] += 1
        self.write_manifest(manifest)
        self.restore(success=False)
        self.assert_not_extracted()

    def test_required_environment_bad_arguments_and_agent_failures(self):
        for args in ((), ('unknown',), ('pack', 'extra'), ('restore', 'extra')):
            self.run_script(self.producer, *args, success=False)
        for key, root, action in (('BUILDKITE_CRITICALPATH_IMAGE', self.producer, 'pack'),
                                  ('BUILDKITE_CRITICALPATH_IMAGE', self.consumer, 'restore'),
                                  ('BUILDKITE_BUILD_ID', self.consumer, 'restore')):
            env = dict(self.env)
            del env[key]
            output = root / 'target/buildkite-demo/criticalpath-artifacts'
            output.mkdir(parents=True, exist_ok=True)
            (output / 'restore-evidence.json').write_text('stale evidence')
            (output / 'phases.tsv').write_text('stale phases')
            self.run_script(root, action, env=env, success=False)
            self.assertFalse((output / 'restore-evidence.json').exists())
            self.assertEqual((output / 'phases.tsv').read_text(), 'phase\texit_code\n')
        self.assertFalse((self.root / 'agent.jsonl').exists())
        self.run_script(self.producer, 'pack', env=dict(self.env, FAIL_AGENT='upload'), success=False)
        self.pack()
        self.restore(success=False, FAIL_AGENT='download')
        self.assert_not_extracted()

    def test_missing_fingerprints_fail_with_evidence(self):
        shutil.rmtree(self.volume / 'ci/.fingerprint')
        self.pack()
        self.restore(success=False)
        evidence = json.loads((self.consumer / 'target/buildkite-demo/criticalpath-artifacts/restore-evidence.json').read_text())
        self.assertTrue(evidence['target_ci_nonempty'])
        self.assertFalse(evidence['target_ci_fingerprint_exists'])

    def test_source_diff_is_checked_after_restore(self):
        self.pack()
        archive_path = self.store / 'check-workspace.tar.gz'
        replacement = self.root / 'replacement.tar.gz'
        with tarfile.open(archive_path) as source, tarfile.open(replacement, 'w:gz') as dest:
            for member in source:
                if member.name == 'source.rs':
                    content = b'changed tracked source\n'
                    member.size = len(content)
                    dest.addfile(member, io.BytesIO(content))
                else:
                    dest.addfile(member, source.extractfile(member) if member.isfile() else None)
        shutil.move(replacement, archive_path)
        manifest = self.manifest()
        manifest['archives'][archive_path.name] = {
            'sha256': hashlib.sha256(archive_path.read_bytes()).hexdigest(),
            'size': archive_path.stat().st_size,
        }
        self.write_manifest(manifest)
        self.restore(success=False)
        output = self.consumer / 'target/buildkite-demo/criticalpath-artifacts'
        self.assertIn('restore-source\t1', (output / 'phases.tsv').read_text())
        self.assertFalse((output / 'restore-evidence.json').exists())

    def test_time_preflight_cleans_staging_and_stale_measurements(self):
        output = self.producer / 'target/buildkite-demo/criticalpath-artifacts'
        output.mkdir(parents=True)
        for name in ('restore-evidence.json', 'pack-upload.time.txt', 'phases.tsv'):
            (output / name).write_text('stale evidence')
        result = self.run_script(self.producer, 'pack', env=dict(self.env, BAD_TIME='1'), success=False)
        self.assertIn('GNU time is required', result.stderr)
        self.assertEqual((output / 'phases.tsv').read_text(), 'phase\texit_code\n')
        self.assertFalse((output / 'restore-evidence.json').exists())
        self.assertFalse((output / 'pack-upload.time.txt').exists())
        self.assertFalse(self.store.exists())

    def test_dirty_source_fails_pack_without_upload(self):
        (self.producer / 'source.rs').write_text('changed source')
        self.run_script(self.producer, 'pack', success=False)
        self.assertFalse(self.store.exists())


if __name__ == '__main__':
    unittest.main()
