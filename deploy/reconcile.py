#!/usr/bin/env python3
"""iSrvd scheduled job. Deploy only a newer stable version from the trusted CNB image."""
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time
from urllib.request import urlopen

import yaml

ROOT = Path(__file__).resolve().parent
PROJECT = Path('/srv/isrvd/container/oh-my-rime-agent')
CONFIG = PROJECT / 'compose.yml'
SECRETS = Path('/etc/oh-my-rime-agent/agent.env')
DATA = Path('/srv/oh-my-rime-agent/data')
REPO = 'docker.cnb.cool/mintimate/rime/oh-my-rime-agent'
CONTAINER = 'oh-my-rime-agent'
HEALTH = 'http://127.0.0.1:9001/health'


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True, timeout=360).strip()


def version(label):
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', label):
        raise ValueError('not a stable release')
    return tuple(map(int, label.split('.')))


def atomic_write(path, text, uid=0):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', delete=False) as f:
        f.write(text)
        os.fchown(f.fileno(), uid, uid)
    os.replace(f.name, path)


def configure():
    """Import the operator's private runtime env once. Read the Dify key only on this host."""
    supplied = ROOT / 'agent-runtime.env'
    if not supplied.exists():
        if not SECRETS.is_file():
            raise RuntimeError('missing agent-runtime.env')
        return
    names = {'AI_GATEWAY_API_KEY', 'AI_GATEWAY_MODEL', 'AI_GATEWAY_BASE_URL',
             'CNB_KNOWLEDGE_BASE_URL', 'CNB_KNOWLEDGE_BASE_TOKEN', 'ENABLE_MODEL_TOOLS'}
    if supplied.is_symlink() or not supplied.is_file():
        raise RuntimeError('invalid runtime env file')
    lines = [line for line in supplied.read_text().splitlines() if line.partition('=')[0] in names]
    if len(lines) != len(names) or {line.partition('=')[0] for line in lines if line.partition('=')[2].strip()} != names:
        raise RuntimeError('missing model or knowledge base settings')
    sandbox = yaml.safe_load(Path('/opt/dify-sandbox/config.yaml').read_text())
    key = sandbox['app']['key']
    if not re.fullmatch('[0-9a-f]{64}', key) or sandbox['enable_network']:
        raise RuntimeError('expected a private, network-disabled sandbox')
    lines.extend(['SANDBOX_BASE_URL=http://dify-sandbox-local:8194', 'SANDBOX_API_KEY=' + key])
    SECRETS.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(SECRETS, '\n'.join(lines) + '\n', 10001)
    supplied.unlink()


def start(text, expected):
    atomic_write(CONFIG, text)
    # The secret is mounted as a file. Recreate even for config-only updates
    # so an atomic replacement does not leave the old inode mounted.
    docker('compose', '-f', str(CONFIG), 'up', '-d', '--pull', 'never', '--force-recreate', 'agent')
    for _ in range(30):
        try:
            with urlopen(HEALTH, timeout=3) as response:
                live = json.load(response)
            if live['status'] == 'ok' and live['version'] == expected:
                print(docker('exec', CONTAINER, 'node', '--env-file=/run/secrets/agent.env',
                             'build/check-sandbox.mjs'))
                return
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(1)
    raise RuntimeError('health check failed')


def reconcile():
    with (ROOT / 'deploy.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deploy()


def deploy():
    docker('network', 'inspect', 'dify-sandbox_local', '-f', '{{.Name}}')
    docker('pull', '--quiet', REPO + ':latest')
    info = json.loads(docker('image', 'inspect', REPO + ':latest'))[0]
    digest = next(d for d in info['RepoDigests'] if d.startswith(REPO + '@sha256:'))
    release = info['Config']['Labels']['org.opencontainers.image.version']
    version(release)
    failure = ROOT / 'failed-digest'
    if failure.exists() and failure.read_text().strip() == digest and not (ROOT / 'agent-runtime.env').exists():
        raise RuntimeError('failed digest quarantined, fix configuration before retrying')
    previous = CONFIG.read_text() if CONFIG.exists() else None
    current = docker('ps', '-a', '--filter', 'name=^/' + CONTAINER + '$', '--format', '{{.ID}}')
    if current and (not previous or docker('inspect', current, '-f',
        '{{index .Config.Labels "com.docker.compose.project"}}') != CONTAINER):
        raise RuntimeError('unmanaged container name conflict')
    if previous:
        old_image = yaml.safe_load(previous)['services']['agent']['image']
        if not old_image.startswith(REPO + '@sha256:'):
            raise RuntimeError('refusing to overwrite an unmanaged image')
        running = current and docker('inspect', current, '-f', '{{.State.Running}} {{.Image}}') == 'true ' + info['Id']
        if old_image == digest and running and not (ROOT / 'agent-runtime.env').exists():
            print('Already deployed', release)
            return
        old_release = docker('image', 'inspect', old_image, '-f',
                             '{{index .Config.Labels "org.opencontainers.image.version"}}')
        if old_image != digest and version(release) <= version(old_release):
            raise RuntimeError('refusing automatic version downgrade or tag reuse')
    elif docker('ps', '-a', '--filter', 'label=com.docker.compose.project=' + CONTAINER,
                '--format', '{{.ID}}'):
        raise RuntimeError('existing project without managed compose.yml')

    PROJECT.mkdir(mode=0o700, parents=True, exist_ok=True)
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chown(DATA, 10001, 10001)
    template = (ROOT / 'compose.yml').read_text()
    if template.count(REPO + ':latest') != 1:
        raise RuntimeError('invalid image template')
    candidate = template.replace(REPO + ':latest', digest)
    if previous:
        atomic_write(ROOT / 'previous.yml', previous)
    previous_env = SECRETS.read_text() if SECRETS.exists() else None
    if not previous:
        with socket.socket() as check:
            check.bind(('127.0.0.1', 9001))
    configure()
    try:
        start(candidate, release)
    except Exception:
        atomic_write(failure, digest + '\n')
        if previous:
            if previous_env:
                atomic_write(SECRETS, previous_env, 10001)
            start(previous, old_release)
            print('Rolled back to', old_release)
        else:
            docker('compose', '-f', str(CONFIG), 'rm', '-s', '-f', 'agent')
            CONFIG.rename(ROOT / 'failed.yml')
        raise
    failure.unlink(missing_ok=True)
    print('Deployed', release, digest)


if __name__ == '__main__':
    os.umask(0o077)
    reconcile()
