#!/usr/bin/env python3
"""iSrvd scheduled job. Deploy only a newer stable version from the trusted CNB image."""
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

import yaml

ROOT = Path(__file__).resolve().parent
PROJECT = Path('/srv/isrvd/container/oh-my-rime-agent')
CONFIG = PROJECT / 'compose.yml'
SECRETS = PROJECT / '.env'
DATA = PROJECT / 'data'
LEGACY_DB = Path('/srv/oh-my-rime-agent/data/agent.sqlite')
REPO = 'docker.cnb.cool/mintimate/rime/oh-my-rime-agent'
CONTAINER = 'oh-my-rime-agent'
HEALTH = """fetch('http://127.0.0.1:9001/health', {signal: AbortSignal.timeout(3000)})
    .then(async r => { if (!r.ok) process.exit(1); console.log(await r.text()) })
    .catch(() => process.exit(1))"""


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True, timeout=360).strip()


def version(label):
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', label):
        raise ValueError('not a stable release')
    return tuple(map(int, label.split('.')))


def atomic_write(path, text):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', delete=False) as f:
        f.write(text)
    os.replace(f.name, path)


def configure():
    """Import the operator's private runtime env once. Read the Dify key only on this host."""
    supplied = ROOT / 'agent-runtime.env'
    if not supplied.exists():
        if not SECRETS.is_file():
            raise RuntimeError('missing project .env or agent-runtime.env')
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
    atomic_write(SECRETS, '\n'.join(lines) + '\n')
    supplied.unlink()


def check(expected, attempts=1, sandbox=False):
    for attempt in range(attempts):
        try:
            live = json.loads(docker('exec', CONTAINER, 'node', '-e', HEALTH))
        except (subprocess.CalledProcessError, ValueError):
            live = {}
        if live.get('status') == 'ok' and live.get('version') == expected:
            if sandbox:
                print(docker('exec', CONTAINER, 'node', 'build/check-sandbox.mjs'))
            return
        if attempt + 1 < attempts:
            time.sleep(1)
    raise RuntimeError('health check failed')


def compose(*args):
    return docker('compose', '-f', str(CONFIG), *args)


def start(text, expected, parked=False):
    atomic_write(CONFIG, text)
    if parked:
        # Compose up can start every container with the same service label,
        # including the stopped backup. Only start the new SQLite writer.
        compose('create', '--pull', 'never', '--force-recreate', 'agent')
        docker('start', CONTAINER)
    else:
        compose('up', '-d', '--pull', 'never', '--force-recreate', 'agent')
    check(expected, attempts=30, sandbox=True)


def park_panel_container(current):
    # iSrvd sets project/service labels but omits the CLI config-hash.
    # If Compose can't see the old container, keep it stopped for rollback.
    if not current or current in compose('ps', '--all', '-q', 'agent').splitlines():
        return False
    docker('stop', current)
    try:
        docker('rename', current, CONTAINER + '-rollback-' + current[:12])
    except Exception:
        docker('start', current)
        raise
    return True


def reconcile():
    with (ROOT / 'deploy.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deploy()


def deploy():
    if any(path.resolve() != path for path in (PROJECT, CONFIG, DATA, SECRETS)):
        raise RuntimeError('project paths must not be symlinks')
    docker('network', 'inspect', 'nexus-net', '-f', '{{.Name}}')
    docker('pull', '--quiet', REPO + ':latest')
    info = json.loads(docker('image', 'inspect', REPO + ':latest'))[0]
    digest = next(d for d in info['RepoDigests'] if d.startswith(REPO + '@sha256:'))
    release = info['Config']['Labels']['org.opencontainers.image.version']
    version(release)
    failure = ROOT / 'failed-digest'
    if failure.exists() and failure.read_text().strip() == digest and not (ROOT / 'agent-runtime.env').exists():
        raise RuntimeError('failed digest quarantined, fix configuration before retrying')
    previous = CONFIG.read_text() if CONFIG.exists() else None
    current = docker('ps', '-a', '--no-trunc', '--filter', 'name=^/' + CONTAINER + '$', '--format', '{{.ID}}')
    if current and (not previous or docker('inspect', current, '-f',
        '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}') != CONTAINER + ' agent'):
        raise RuntimeError('unmanaged container name conflict')
    if previous:
        old_image = yaml.safe_load(previous)['services']['agent']['image']
        if not old_image.startswith(REPO + '@sha256:'):
            raise RuntimeError('refusing to overwrite an unmanaged image')
        running = current and docker('inspect', current, '-f', '{{.State.Status}} {{.Image}}') == 'running ' + info['Id']
        if old_image == digest and running and not (ROOT / 'agent-runtime.env').exists():
            check(release, attempts=3)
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
    if LEGACY_DB.exists() and not (DATA / 'agent.sqlite').is_file():
        raise RuntimeError('migrate the legacy SQLite database to the project data directory first')
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chown(DATA, 10001, 10001, follow_symlinks=False)
    template = (ROOT / 'compose.yml').read_text()
    if template.count(REPO + ':latest') != 1:
        raise RuntimeError('invalid image template')
    candidate = template.replace(REPO + ':latest', digest)
    if previous:
        atomic_write(ROOT / 'previous.yml', previous)
    previous_env = SECRETS.read_text() if SECRETS.exists() else None
    configure()
    parked = False
    try:
        docker('compose', '--project-directory', str(PROJECT), '-f', str(ROOT / 'compose.yml'), 'config', '-q')
        parked = park_panel_container(current)
    except Exception:
        if previous_env is not None:
            atomic_write(SECRETS, previous_env)
        raise
    try:
        start(candidate, release, parked=parked)
    except Exception:
        atomic_write(failure, digest + '\n')
        if previous:
            if previous_env is not None:
                atomic_write(SECRETS, previous_env)
            if parked:
                compose('rm', '-s', '-f', 'agent')
                atomic_write(CONFIG, previous)
                docker('rename', current, CONTAINER)
                docker('start', current)
                check(old_release, attempts=30, sandbox=True)
            else:
                start(previous, old_release)
            print('Rolled back to', old_release)
        else:
            compose('rm', '-s', '-f', 'agent')
            CONFIG.rename(ROOT / 'failed.yml')
        raise
    if parked:
        docker('rm', current)
    failure.unlink(missing_ok=True)
    print('Deployed', release, digest)


if __name__ == '__main__':
    os.umask(0o077)
    reconcile()
