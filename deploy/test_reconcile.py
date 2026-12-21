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
        root = Path(d.name)
        project = root / 'project'
        (root / 'compose.yml').write_text(Path(__file__).with_name('compose.yml').read_text())
        self.digest = app.REPO + '@sha256:' + 'a' * 64
        self.new = app.REPO + '@sha256:' + 'b' * 64
        self.calls = []
        self.current = ''
        self.expect = '0.1.0'
        self.fail = False
        self.cfg = project / 'compose.yml'
        self.root = root
        settings = patch.multiple(app, ROOT=root, CONFIG=self.cfg, PROJECT=project, DATA=root / 'data',
                                  SECRETS=root / 'secret', configure=lambda: None, docker=self.docker,
                                  urlopen=self.health)
        settings.start()
        self.addCleanup(settings.stop)
        chown = patch.object(app.os, 'chown')
        chown.start()
        self.addCleanup(chown.stop)
        fchown = patch.object(app.os, 'fchown')
        fchown.start()
        self.addCleanup(fchown.stop)
        port = patch.object(app.socket, 'socket')
        port.start()
        self.addCleanup(port.stop)

    def docker(self, *args):
        self.calls.append(args)
        if args[0] == 'ps':
            return self.current
        if args[0] == 'inspect':
            return app.CONTAINER if 'Labels' in args[-1] else 'true current'
        if args[:2] == ('image', 'inspect'):
            if '-f' in args:
                return '0.1.0'
            return json.dumps([{'Id': 'current', 'RepoDigests': [self.digest],
                                'Config': {'Labels': {'org.opencontainers.image.version': self.expect}}}])
        if 'up' in args:
            assert '--force-recreate' in args
            self.current = 'container'
        if args[0] == 'exec' and self.fail and self.new in self.cfg.read_text():
            raise RuntimeError('probe failed')
        return ''

    def health(self, *args, **kwargs):
        from io import BytesIO
        version = '0.1.1' if self.new in self.cfg.read_text() else '0.1.0'
        return BytesIO(json.dumps({'status': 'ok', 'version': version}).encode())

    def test_stable_update(self):
        app.reconcile()
        self.assertIn(self.digest, self.cfg.read_text())
        config = app.yaml.safe_load(self.cfg.read_text())
        self.assertEqual(config['services']['agent']['networks'], ['nexus-net'])
        self.assertEqual(config['networks']['nexus-net'], {'external': True, 'name': 'nexus-net'})
        self.assertEqual(config['services']['agent']['ports'], ['127.0.0.1:9001:9001'])
        self.assertIn(('network', 'inspect', 'nexus-net', '-f', '{{.Name}}'), self.calls)
        self.calls.clear()
        app.reconcile()
        self.assertFalse(any('up' in args for args in self.calls))
        self.digest, self.expect = self.new, '0.1.1'
        app.reconcile()
        self.assertIn(self.new, self.cfg.read_text())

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
