"""Exercise the deployment state machine with Docker and HTTP replaced by local fakes."""
from pathlib import Path
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import reconcile as app


class Deployment(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name).resolve()
        project = root / 'project'
        (root / 'compose.yml').write_text(Path(__file__).with_name('compose.yml').read_text())
        self.digest = app.REPO + '@sha256:' + 'a' * 64
        self.new = app.REPO + '@sha256:' + 'b' * 64
        self.calls = []
        self.current = ''
        self.expect = '0.1.0'
        self.fail = False
        self.panel = False
        self.healthy = True
        self.cfg = project / 'compose.yml'
        self.root = root
        settings = patch.multiple(app, ROOT=root, CONFIG=self.cfg, PROJECT=project, DATA=project / 'data',
                                  SECRETS=project / '.env', LEGACY_DB=root / 'old.sqlite',
                                  configure=lambda: None, docker=self.docker)
        settings.start()
        self.addCleanup(settings.stop)
        chown = patch.object(app.os, 'chown')
        chown.start()
        self.addCleanup(chown.stop)

    def docker(self, *args):
        self.calls.append(args)
        if args[0] == 'ps':
            return self.current
        if args[0] == 'inspect':
            return app.CONTAINER + ' agent' if 'Labels' in args[-1] else 'running current'
        if args[0] == 'compose' and 'ps' in args:
            return '' if self.panel else self.current
        if args[:2] == ('image', 'inspect'):
            if '-f' in args:
                return '0.1.0'
            return json.dumps([{'Id': 'current', 'RepoDigests': [self.digest],
                                'Config': {'Labels': {'org.opencontainers.image.version': self.expect}}}])
        if 'up' in args:
            assert '--force-recreate' in args
            self.current = 'container'
        if args[0] == 'exec':
            if args[-1] == app.HEALTH:
                version = '0.1.1' if self.new in self.cfg.read_text() else '0.1.0'
                return json.dumps({'status': 'ok' if self.healthy else 'error', 'version': version})
            if self.fail and self.new in self.cfg.read_text():
                raise RuntimeError('probe failed')
        return ''

    def test_stable_update(self):
        app.reconcile()
        self.assertIn(self.digest, self.cfg.read_text())
        config = app.yaml.safe_load(self.cfg.read_text())
        self.assertEqual(config['services']['agent']['networks'], ['nexus-net'])
        self.assertEqual(config['networks']['nexus-net'], {'external': True, 'name': 'nexus-net'})
        service = config['services']['agent']
        self.assertNotIn('ports', service)
        self.assertEqual(service['env_file'], ['.env'])
        self.assertEqual(service['volumes'], ['./data:/data'])
        self.assertTrue((self.cfg.parent / 'data').is_dir())
        self.assertIn(('exec', app.CONTAINER, 'node', 'build/check-sandbox.mjs'), self.calls)
        self.assertIn(('network', 'inspect', 'nexus-net', '-f', '{{.Name}}'), self.calls)
        self.calls.clear()
        app.reconcile()
        self.assertFalse(any('up' in args for args in self.calls))
        self.assertIn(('exec', app.CONTAINER, 'node', '-e', app.HEALTH), self.calls)
        self.digest, self.expect = self.new, '0.1.1'
        app.reconcile()
        self.assertIn(self.new, self.cfg.read_text())
        self.assertNotIn(('stop', 'container'), self.calls)

    def test_panel_upgrade(self):
        app.reconcile()
        self.panel = True
        self.digest, self.expect = self.new, '0.1.1'
        app.reconcile()
        self.assertIn(('rename', 'container', app.CONTAINER + '-rollback-container'), self.calls)
        self.assertIn(('start', app.CONTAINER), self.calls)
        self.assertTrue(any('create' in args for args in self.calls))
        self.assertIn(('rm', 'container'), self.calls)
        self.assertIn(self.new, self.cfg.read_text())

    def test_panel_rollback(self):
        app.reconcile()
        old = self.cfg.read_text()
        self.panel = self.fail = True
        self.digest, self.expect = self.new, '0.1.1'
        with self.assertRaisesRegex(RuntimeError, 'probe failed'):
            app.reconcile()
        self.assertEqual(old, self.cfg.read_text())
        self.assertIn(('rename', 'container', app.CONTAINER), self.calls)
        self.assertIn(('start', 'container'), self.calls)
        self.assertNotIn(('rm', 'container'), self.calls)

    @patch('reconcile.time.sleep')
    def test_same_digest_checks_real_health(self, _sleep):
        app.reconcile()
        self.healthy = False
        with self.assertRaisesRegex(RuntimeError, 'health check failed'):
            app.reconcile()

    def test_refuse_symlink(self):
        self.cfg.parent.mkdir()
        (self.cfg.parent / 'data').symlink_to(self.root)
        with self.assertRaisesRegex(RuntimeError, 'symlink'):
            app.reconcile()
        self.assertFalse(self.calls)

    def test_require_migration_if_legacy_database_exists(self):
        app.LEGACY_DB.touch()
        with self.assertRaisesRegex(RuntimeError, 'migrate the legacy SQLite'):
            app.reconcile()
        self.assertFalse(any('up' in args for args in self.calls))

    def test_bad_release_rollback(self):
        app.reconcile()
        old = self.cfg.read_text()
        self.digest, self.expect, self.fail = self.new, '0.1.1', True
        with self.assertRaisesRegex(RuntimeError, 'probe failed'):
            app.reconcile()
        self.assertEqual(old, self.cfg.read_text())
        with self.assertRaisesRegex(RuntimeError, 'quarantined'):
            app.reconcile()

    def test_reject_rc(self):
        self.expect = '0.1.0-rc.1'
        with self.assertRaises(ValueError):
            app.reconcile()
        self.assertFalse(self.cfg.exists())


if __name__ == '__main__':
    unittest.main()
