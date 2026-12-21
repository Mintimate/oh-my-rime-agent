"""Exercise the CNB Tag deployment gates without credentials, Docker or network access."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
DIGEST = 'sha256:' + 'd' * 64
REVISION = 'a' * 40


class TagDeploy(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bin = Path(tmp.name)
        self.env = {
            'PATH': str(self.bin) + ':/usr/bin:/bin',
            'CNB_BRANCH': 'v1.2.3', 'tag_name': 'v1.2.3',
            'CNB_EVENT': 'tag_deploy.production', 'CNB_COMMIT': REVISION,
            'CNB_DOCKER_REGISTRY': 'docker.cnb.cool',
            'CNB_REPO_SLUG_LOWERCASE': 'mintimate/rime/oh-my-rime-agent',
            'TEST_DIGEST': DIGEST, 'TEST_REVISION': REVISION,
            'TEST_HEALTH': '{"status":"ok","version":"1.2.3"}',
        }
        self.stub('docker', '''
            [ "$1 $2 $3" = "buildx imagetools inspect" ] || exit 2
            if [ "$4" = --format ]; then
              [ "$6" = "$CNB_DOCKER_REGISTRY/$CNB_REPO_SLUG_LOWERCASE@$TEST_DIGEST" ] || exit 3
              echo "linux/amd64 1.2.3 $TEST_REVISION"
            else
              [ "$4" = "$CNB_DOCKER_REGISTRY/$CNB_REPO_SLUG_LOWERCASE:1.2.3" ] || exit 4
              echo "Digest: $TEST_DIGEST"
            fi
        ''')
        self.stub('sleep', 'exit 0')
        self.stub('curl', 'echo "$TEST_HEALTH"')

    def stub(self, name, script):
        path = self.bin / name
        path.write_text('#!/bin/sh\nset -eu\n' + script)
        path.chmod(0o700)

    def script(self, step='prepare', **env):
        return subprocess.run(['sh', '.cnb/deploy.sh', step], cwd=ROOT,
                              env={**self.env, **env}, text=True, capture_output=True, timeout=10)

    def test_release_tags(self):
        self.stub('docker', '''
            case "$1" in
              run) echo test-container ;;
              tag|push) echo "$*" ;;
            esac
        ''')
        repo = self.env['CNB_DOCKER_REGISTRY'] + '/' + self.env['CNB_REPO_SLUG_LOWERCASE']
        for version in ('1.2.3', '1.2.3-rc.1'):
            with self.subTest(version=version):
                env = {**self.env, 'CNB_EVENT': 'tag_push', 'CNB_BRANCH': 'v' + version}
                result = subprocess.run(['sh', '.cnb/release.sh'], cwd=ROOT, env=env,
                                        text=True, capture_output=True, timeout=10, check=True)
                commands = [line for line in result.stdout.splitlines() if line.startswith(('tag ', 'push '))]
                expected = [f'push {repo}:{version}']
                if version == '1.2.3':
                    expected.extend([f'tag {repo}:{version} {repo}:latest', f'push {repo}:latest'])
                self.assertEqual(commands, expected)

    def test_production_is_manual_and_scoped(self):
        ci = yaml.safe_load((ROOT / '.cnb.yml').read_text())
        target, = yaml.safe_load((ROOT / '.cnb/tag_deploy.yml').read_text())['environments']
        self.assertEqual(target['name'], 'production')
        self.assertEqual(set(target['permissions']['roles']), {'master', 'owner'})
        self.assertEqual(target['env']['tag_name'], '$CNB_BRANCH')
        for rule in ('v*', '$'):
            pipeline, = ci[rule]['tag_deploy.production']
            self.assertNotIn('imports', pipeline)
            self.assertNotIn(pipeline, ci[rule]['tag_push'])
            pre, plugin, post = pipeline['stages']
            self.assertEqual(pre['exports']['image_tag'], 'OMR_IMAGE_TAG')
            self.assertEqual(plugin['settings']['container'], 'oh-my-rime-agent')
            self.assertEqual(plugin['settings']['service_name'], 'agent')
            self.assertEqual(plugin['settings']['tag'], '$OMR_IMAGE_TAG')
            self.assertEqual(plugin['settings']['image_prune'], 'false')
            self.assertRegex(plugin['image'], r'@sha256:[a-f0-9]{64}$')
            self.assertNotIn('imports', pre)
            self.assertNotIn('imports', post)

    def test_exact_image(self):
        result = self.script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '##[set-output image_tag=1.2.3@' + DIGEST + ']')

    def test_refuse_wrong_inputs(self):
        for tag in ('latest', 'v1.2.3-rc.1', 'v01.2.3', '1.2.3', 'v1.2.3\nv1.2.4', 'v1.2.3;false'):
            with self.subTest(tag=tag):
                self.assertNotEqual(self.script(CNB_BRANCH=tag, tag_name=tag).returncode, 0)
        for change in ({'CNB_EVENT': 'tag_push'}, {'tag_name': 'v1.2.2'},
                       {'CNB_REPO_SLUG_LOWERCASE': 'another/repo'},
                       {'TEST_REVISION': 'b' * 40}, {'TEST_DIGEST': 'bad'}):
            with self.subTest(change=change):
                self.assertNotEqual(self.script(**change).returncode, 0)

    def test_missing_image(self):
        self.stub('docker', 'exit 1')
        self.assertNotEqual(self.script().returncode, 0)

    def test_verify_exact_version(self):
        self.assertEqual(self.script('verify').returncode, 0)
        for response in ('{"status":"ok","version":"1.2.30"}', '{"status":"error","version":"1.2.3"}'):
            self.assertNotEqual(self.script('verify', TEST_HEALTH=response).returncode, 0)


if __name__ == '__main__':
    unittest.main()
