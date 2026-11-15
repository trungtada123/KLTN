"""Manage one pinned, loopback-only SearxNG helper in its own WSL runtime."""

import argparse
import hashlib
import json
import os
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import ProxyHandler, build_opener, urlopen

ROOT = Path('/root/.local/kltn-news-search-20261107')
SCRIPT = Path(__file__).resolve()
PIN = json.loads(SCRIPT.with_name('source-pin.json').read_text(encoding='utf-8'))
SOURCE = ROOT / 'source'
PYTHON = ROOT / 'venv/bin/python'
CONFIG = ROOT / 'config/settings.yml'
PID_FILE = ROOT / 'process.json'
INSTALL_RECEIPT = ROOT / 'receipts/install.json'
ENGINES = {'duckduckgo', 'google', 'google news'}
URL = 'http://127.0.0.1:8888'


def stamp():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    path.chmod(0o600)


def prepare():
    if sys.platform != 'linux' or os.geteuid() != 0:
        raise RuntimeError('Run this manager with /usr/bin/python3 as root in the selected WSL distro.')
    if ROOT.is_symlink() or ROOT.resolve() != ROOT:
        raise RuntimeError('The fixed private runtime path must not be a symlink.')
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    ROOT.chmod(0o700)
    for name in ('cache', 'tmp', 'receipts', 'logs', 'data', 'bootstrap', 'config'):
        child = ROOT / name
        if child.is_symlink():
            raise RuntimeError('Refusing a symlink inside the private runtime.')
        child.mkdir(mode=0o700, exist_ok=True)
    os.umask(0o077)


def environment():
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(('SEARXNG_', 'PIP_')) and key not in {'FLASK_DEBUG', 'FLASK_ENV'}
    }
    env.update(
        TMPDIR=str(ROOT / 'tmp'), XDG_CACHE_HOME=str(ROOT / 'cache'),
        XDG_DATA_HOME=str(ROOT / 'data'), PYTHONPYCACHEPREFIX=str(ROOT / 'cache/pyc'),
        PYTHONNOUSERSITE='1', PIP_CACHE_DIR=str(ROOT / 'cache/pip'),
        PIP_DISABLE_PIP_VERSION_CHECK='1', PIP_CONFIG_FILE='/dev/null',
        PIP_INDEX_URL='https://pypi.org/simple', PIP_NO_INPUT='1',
        GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0',
    )
    return env


def git(*args):
    return subprocess.check_output(
        ['git', '-C', str(SOURCE), *args], env=environment(), text=True,
    ).strip()


def verify_source():
    if SOURCE.is_symlink() or SOURCE.resolve() != SOURCE:
        raise RuntimeError('Source directory must remain inside the fixed runtime.')
    if git('rev-parse', 'HEAD') != PIN['commit']:
        raise RuntimeError('SearxNG source commit differs from the approved pin.')
    if git('remote', 'get-url', 'origin') != PIN['repository']:
        raise RuntimeError('SearxNG source origin differs from the official repository.')
    if git('status', '--porcelain', '--untracked-files=no'):
        raise RuntimeError('Pinned SearxNG tracked source has local changes.')
    for name, expected in PIN['files_sha256'].items():
        if digest(SOURCE / name) != expected:
            raise RuntimeError(f'Pinned source digest changed: {name}')


def process_identity(pid):
    try:
        proc = Path('/proc') / str(pid)
        stat = (proc / 'stat').read_text().split(') ', 1)[1].split()
        if stat[0] == 'Z':
            return None
        return {
            'pid': pid, 'pgid': os.getpgid(pid), 'start_ticks': stat[19],
            'command': (proc / 'cmdline').read_bytes().rstrip(b'\0').decode().split('\0'),
        }
    except (FileNotFoundError, ProcessLookupError):
        return None


def owned_process():
    if not PID_FILE.exists():
        return None
    recorded = json.loads(PID_FILE.read_text())
    pid = recorded.get('pid')
    if not isinstance(pid, int) or pid <= 1:
        raise RuntimeError('Invalid helper PID receipt; refusing process actions.')
    live = process_identity(pid)
    if live is None:
        return None
    expected = [str(PYTHON), '-m', 'searx.webapp']
    if (live != recorded['identity'] or live['command'] != expected or live['pgid'] != pid):
        changed = [key for key in live if live[key] != recorded['identity'].get(key)]
        raise RuntimeError(
            f'Recorded helper process identity changed ({changed}); refusing to signal it.'
        )
    return live


def local_health():
    # No search endpoint, engine request, article fetch or environment proxy.
    opener = build_opener(ProxyHandler({}))
    with opener.open(URL + '/healthz', timeout=2) as response:
        if response.status != 200:
            raise RuntimeError('Helper health endpoint did not return 200.')
    with opener.open(URL + '/config', timeout=2) as response:
        config = json.load(response)
    active = {engine['name'] for engine in config['engines']}
    if active != ENGINES:
        raise RuntimeError('Helper exposes an unexpected engine configuration.')
    # The pinned /config API intentionally omits allowed output formats. Verify
    # that setting from our private, hashed configuration receipt instead.
    receipt = json.loads((ROOT / 'receipts/config.json').read_text())
    if digest(CONFIG) != receipt['runtime_sha256']:
        raise RuntimeError('Helper runtime configuration changed after validation.')
    formats = set(receipt.get('formats', []))
    if 'json' not in formats:
        raise RuntimeError('Helper JSON output is not enabled.')
    return {'health': 'ok', 'url': URL, 'engines': sorted(active), 'formats': sorted(formats)}


def configure():
    # This internal action runs with the isolated venv interpreter after installing PyYAML.
    import yaml

    base = SCRIPT.parents[2] / 'infra/searxng/settings.yml'
    config = yaml.safe_load(base.read_text(encoding='utf-8'))
    keep = config.get('use_default_settings', {}).get('engines', {}).get('keep_only', [])
    if set(keep) != ENGINES or {item['name'] for item in config['engines']} != ENGINES:
        raise RuntimeError('The repository settings must select exactly the three approved engines.')
    if 'json' not in config['search']['formats']:
        raise RuntimeError('The repository settings must enable JSON output.')
    private_secret = ROOT / 'config/secret'
    if not private_secret.exists():
        private_secret.write_text(secrets.token_urlsafe(48), encoding='utf-8')
    private_secret.chmod(0o600)
    config.setdefault('general', {})['debug'] = False
    config['server'].update(
        bind_address='127.0.0.1', port=8888, secret_key=private_secret.read_text(),
        limiter=False, public_instance=False, image_proxy=False,
    )
    CONFIG.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding='utf-8')
    CONFIG.chmod(0o600)
    write_json(ROOT / 'receipts/config.json', {
        'created_utc': stamp(), 'source_settings': str(base), 'source_sha256': digest(base),
        'runtime_sha256': digest(CONFIG), 'bind_address': '127.0.0.1', 'port': 8888,
        'debug': False, 'engines': sorted(ENGINES), 'formats': config['search']['formats'],
        'secret': 'generated locally; stored only in private runtime files',
    })


def bootstrap():
    if owned_process():
        raise RuntimeError('Stop this helper before changing its isolated installation.')
    log_path = ROOT / 'logs/bootstrap.log'
    with log_path.open('a', encoding='utf-8') as log:
        def install(*command):
            subprocess.run(command, env=environment(), cwd=ROOT, check=True, stdout=log,
                           stderr=subprocess.STDOUT)

        if not SOURCE.exists():
            print('Fetching the approved official SearxNG commit.', flush=True)
            install('git', 'init', str(SOURCE))
            install('git', '-C', str(SOURCE), 'remote', 'add', 'origin', PIN['repository'])
            install('git', '-C', str(SOURCE), 'fetch', '--depth', '1', 'origin', PIN['commit'])
            install('git', '-C', str(SOURCE), '-c', 'advice.detachedHead=false',
                    'checkout', '--detach', PIN['commit'])
        verify_source()
        if not INSTALL_RECEIPT.exists():
            print('Installing pinned requirements into the private Python 3.12 venv.', flush=True)
            if not PYTHON.exists():
                install('/usr/bin/python3', '-m', 'venv', '--without-pip', str(ROOT / 'venv'))
            get_pip = ROOT / 'bootstrap/get-pip.py'
            if not get_pip.exists():
                with urlopen('https://bootstrap.pypa.io/get-pip.py',
                             context=ssl.create_default_context(), timeout=30) as response:
                    get_pip.write_bytes(response.read())
            install(str(PYTHON), str(get_pip))
            install(str(PYTHON), '-m', 'pip', 'install', '--only-binary=:all:', 'setuptools', 'wheel',
                    '--report', str(ROOT / 'receipts/build-tools-report.json'))
            install(str(PYTHON), '-m', 'pip', 'install', '--only-binary=:all:',
                    '-r', str(SOURCE / 'requirements.txt'),
                    '--report', str(ROOT / 'receipts/requirements-report.json'))
            install(str(PYTHON), '-m', 'pip', 'install', '--no-build-isolation', '--no-deps',
                    '-e', str(SOURCE), '--report', str(ROOT / 'receipts/editable-report.json'))
            install(str(PYTHON), '-m', 'pip', 'check')
            freeze = subprocess.check_output(
                [str(PYTHON), '-m', 'pip', 'freeze', '--all'], env=environment(), text=True,
            )
            (ROOT / 'receipts/pip-freeze.txt').write_text(freeze, encoding='utf-8')
            write_json(INSTALL_RECEIPT, {
                'created_utc': stamp(), 'source': PIN,
                'python': subprocess.check_output([str(PYTHON), '--version'], text=True).strip(),
                'bootstrap_url': 'https://bootstrap.pypa.io/get-pip.py',
                'bootstrap_sha256': digest(get_pip),
                'requirements_report_sha256': digest(ROOT / 'receipts/requirements-report.json'),
                'pip_freeze_sha256': digest(ROOT / 'receipts/pip-freeze.txt'),
                'installation': 'official pinned requirements; editable source; no system packages',
            })
        install(str(PYTHON), str(SCRIPT), '_configure')
    print(f'Bootstrap complete. Receipts: {ROOT / "receipts"}', flush=True)


def stop():
    live = owned_process()
    if live is None:
        print('No running helper matches this manager receipt.')
        return
    os.killpg(live['pgid'], signal.SIGTERM)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and owned_process():
        time.sleep(0.1)
    if owned_process():
        os.killpg(live['pgid'], signal.SIGKILL)
    PID_FILE.unlink(missing_ok=True)
    print('Stopped only the recorded news search helper process group.')


def start(allow_bootstrap):
    if owned_process():
        print(json.dumps({'already_running': True, **local_health()}))
        return
    if allow_bootstrap:
        bootstrap()
    if not INSTALL_RECEIPT.exists() or not CONFIG.exists():
        raise RuntimeError('First run requires Start.ps1 -Bootstrap (or manage.py bootstrap).')
    verify_source()
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(('127.0.0.1', 8888))  # Refuse a port already held by any other service.
    env = environment()
    env.update(SEARXNG_SETTINGS_PATH=str(CONFIG), SEARXNG_BIND_ADDRESS='127.0.0.1',
               SEARXNG_PORT='8888', SEARXNG_DEBUG='false')
    with (ROOT / 'logs/server.log').open('ab') as log:
        child = subprocess.Popen(
            [str(PYTHON), '-m', 'searx.webapp'], cwd=SOURCE, env=env,
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
    # Popen may return before exec replaces the inherited parent argv. Wait
    # for the expected executable before pinning a process identity receipt.
    identity = None
    expected_command = [str(PYTHON), '-m', 'searx.webapp']
    for _ in range(100):
        identity = process_identity(child.pid)
        if identity and identity['command'] == expected_command:
            break
        if child.poll() is not None:
            raise RuntimeError('Helper exited before its executable was identified.')
        time.sleep(0.02)
    if not identity or identity['command'] != expected_command:
        raise RuntimeError('Helper executable could not be identified; inspect its local process.')
    write_json(PID_FILE, {'pid': child.pid, 'identity': identity, 'started_utc': stamp()})
    deadline = time.monotonic() + 20
    last_error = None
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError(f'Helper exited; inspect {ROOT / "logs/server.log"}.')
        try:
            result = local_health()
            write_json(ROOT / 'receipts/health.json', {'checked_utc': stamp(), **result})
            print(json.dumps({'pid': child.pid, **result}))
            return
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            last_error = error
            time.sleep(0.25)
    stop()
    raise RuntimeError(f'Local health/config check failed: {last_error}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('bootstrap', 'start', 'stop', 'status', '_configure'))
    parser.add_argument('--bootstrap', action='store_true')
    args = parser.parse_args()
    prepare()
    if args.action == '_configure':
        configure()
        return
    import fcntl

    with (ROOT / 'manager.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == 'bootstrap':
            bootstrap()
        elif args.action == 'start':
            start(args.bootstrap)
        elif args.action == 'stop':
            stop()
        else:
            live = owned_process()
            print(json.dumps({'running': bool(live), 'pid': live['pid'] if live else None,
                              **(local_health() if live else {})}))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'News search helper: {error}', file=sys.stderr)
        raise SystemExit(1) from None
