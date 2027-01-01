#!/usr/bin/python3
"""Root-owned maintenance entry point. No caller-supplied commands or paths."""
import argparse
from collections import deque
from contextlib import contextmanager
import fcntl
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import urllib.request

CONFIG = Path('/home/groupalarm/.groupalarm-monitor/config.json')
KIOSK_STATE = CONFIG.parent
STATE = Path('/var/lib/ga-kiosk')
LOGS = Path('/var/log/ga-kiosk')
LOCK = Path('/run/lock/ga-kiosk-update.lock')
KIOSK = '/usr/local/bin/groupalarm-kiosk.sh'
SOURCES = {'system': [], 'kernel': ['-k'], 'graphics': ['-u', 'lightdm.service'],
           'services': ['-u', 'groupalarm-health.service', '-u', 'groupalarm-webinterface.service',
                        '-u', 'groupalarm-auto-update.service', '-u', 'groupalarm-manual-update.service']}


def config():
    # Fail closed on broken config: do not update/reboot based on defaults.
    value = json.loads(CONFIG.read_text())
    if not isinstance(value, dict):
        raise ValueError('Konfiguration ist kein Objekt')
    return value


def boot_id():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def redact(text):
    try:
        cfg = config()
        for key in ('groupalarm_token', 'watcher_token', 'session_secret', 'admin_password_hash'):
            secret = cfg.get(key)
            if isinstance(secret, str) and secret:
                text = text.replace(secret, '[VERDECKT]')
    except (OSError, ValueError):
        pass
    text = re.sub(r'(https?://[^\s?]+)\?[^\s]+', r'\1?[VERDECKT]', text)
    return re.sub(r'(?i)((?:view_)?token|password|secret)([=:]\s*)[^\s&]+', r'\1\2[VERDECKT]', text)


def logger(name):
    LOGS.mkdir(mode=0o750, parents=True, exist_ok=True)
    result = logging.getLogger(name)
    result.setLevel(logging.INFO)
    if not result.handlers:
        handler = RotatingFileHandler(LOGS / (name + '.log'), maxBytes=2 * 1024 * 1024, backupCount=4)
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        result.addHandler(handler)
    return result


def read_state(name):
    try:
        return json.loads((STATE / (name + '.json')).read_text())
    except (OSError, ValueError):
        return {}


def save_state(name, value):
    STATE.mkdir(mode=0o750, parents=True, exist_ok=True)
    target = STATE / (name + '.json')
    temp = target.with_suffix('.tmp')
    with temp.open('w') as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temp, 0o640)
    os.replace(temp, target)


def run(args, timeout=15):
    return subprocess.run(args, text=True, capture_output=True, timeout=timeout, check=False)


@contextmanager
def update_lock(blocking=False):
    with LOCK.open('a') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            try:
                yield True
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)


def kiosk(action):
    return run(['runuser', '-u', 'groupalarm', '--', 'env', 'HOME=/home/groupalarm',
                'DISPLAY=:0', 'XAUTHORITY=/home/groupalarm/.Xauthority', KIOSK, action], 55).returncode == 0


def apt(args, log):
    # Root service avoids the former mismatch between sudoers and APT options.
    env = dict(os.environ, DEBIAN_FRONTEND='noninteractive', NEEDRESTART_MODE='l', LC_ALL='C')
    command = ['apt-get', '-o', 'DPkg::Lock::Timeout=300', '-o', 'Acquire::Retries=3',
               '-o', 'Acquire::http::Timeout=30', '-o', 'Acquire::https::Timeout=30',
               '-o', 'Dpkg::Options::=--force-confdef', '-o', 'Dpkg::Options::=--force-confold'] + args
    # No hard timeout killing dpkg halfway through a transaction.
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, env=env) as process:
        for line in process.stdout:
            log.info('%s', redact(line.rstrip()))
        code = process.wait()
    if code:
        raise RuntimeError('APT-Schritt fehlgeschlagen: ' + args[0] + ' (Exit ' + str(code) + ')')


def update(automatic=False):
    cfg = config()
    if automatic and cfg.get('auto_update_enabled') is not True:
        return 0
    # Serialize requested updates and wait for any active health check to finish.
    with update_lock(blocking=True) as acquired:
        if not acquired:
            return 75
        log = logger('update')
        status = {'state': 'running', 'started': time.time(), 'boot_id': boot_id(),
                  'pid': os.getpid(), 'automatic': automatic, 'step': 'prepare'}
        save_state('update', status)
        was_running = kiosk('status')
        result = 0
        try:
            log.info('Systemupdate gestartet (%s)', 'automatisch' if automatic else 'manuell')
            if was_running and not kiosk('stop'):
                raise RuntimeError('Kiosk konnte vor Update nicht gestoppt werden')
            for step, args in [('Paketlisten', ['update', '--error-on=any']),
                               ('Paketaktualisierung', ['upgrade', '--with-new-pkgs', '-y'])]:
                status['step'] = step
                save_state('update', status)
                apt(args, log)
            status.update(state='success', message='APT-Update und Upgrade erfolgreich',
                          reboot_required=Path('/var/run/reboot-required').exists())
            remaining = run(['env', 'LC_ALL=C', 'apt', 'list', '--upgradable'], 30)
            status['pending_packages'] = [line for line in remaining.stdout.splitlines()
                                          if '/' in line][:200]
            if status['pending_packages']:
                status['message'] += '; verbleibende/phasenweise oder zurueckgehaltene Pakete: ' + str(len(status['pending_packages']))
            if remaining.returncode:
                status['message'] += '; Restpakete konnten nicht ermittelt werden'
            log.info('%s; Neustart erforderlich: %s', status['message'], status['reboot_required'])
        except Exception as exc:
            result = 1
            status.update(state='failed', message=redact(str(exc)))
            log.error('%s', status['message'])
        finally:
            # Restoration happens on every error path; deliberately stopped kiosks stay stopped.
            if was_running:
                try:
                    restored = kiosk('start')
                except Exception:
                    restored = False
                if not restored:
                    result = 1
                    status.update(state='failed', message=status.get('message', '') + '; Kiosk-Neustart fehlgeschlagen')
                    log.error('Kiosk konnte nach Update nicht wieder gestartet werden')
                    (KIOSK_STATE / 'kiosk.stopped').unlink(missing_ok=True)
            status['finished'] = time.time()
            save_state('update', status)
        # A failed update must never announce success or schedule a reboot.
        if result == 0 and automatic and cfg.get('auto_update_reboot') is True:
            reboot = run(['shutdown', '-r', '+1', 'GroupAlarm: Systemupdate erfolgreich'])
            if reboot.returncode:
                status.update(state='failed', message='Update erfolgreich, Neustartplanung fehlgeschlagen')
                save_state('update', status)
                return 1
        email = cfg.get('notify_email', '')
        if email:
            if shutil.which('mail'):
                try:
                    notice = subprocess.run(['mail', '-s', 'GroupAlarm Systemupdate', '--', email],
                                            input=status.get('message', ''), text=True, timeout=15,
                                            capture_output=True)
                    log.info('Mail-Hinweis: %s', 'gesendet' if notice.returncode == 0 else 'fehlgeschlagen')
                except (OSError, subprocess.SubprocessError):
                    log.warning('Mail-Hinweis fehlgeschlagen')
            else:
                log.warning('Mail-Hinweis nicht gesendet: mail ist nicht installiert')
        return result


def journal(source, previous=False):
    args = ['journalctl', '--no-pager', '-o', 'short-iso', '-n', '250', '-b', '-1' if previous else '0']
    result = run(args + SOURCES[source], 10)
    return redact((result.stdout + result.stderr)[-100000:])


def snapshot(reason):
    data = {'time': time.time(), 'boot_id': boot_id(), 'reason': reason,
            'load': list(os.getloadavg()), 'memory': Path('/proc/meminfo').read_text(),
            'previous_health': read_state('health'), 'update': read_state('update'),
            'disk': run(['df', '-h', '/']).stdout, 'kernel': journal('kernel'),
            'services': journal('services')}
    save_state('incident', data)
    # Keep ten incident reports over reboots, without unbounded growth.
    path = LOGS / ('incident-' + str(time.time_ns()) + '.json')
    path.write_text(json.dumps(data, ensure_ascii=False))
    os.chmod(path, 0o640)
    for old in sorted(LOGS.glob('incident-*.json'))[:-10]:
        old.unlink()


def probe():
    try:
        if run(['systemctl', 'is-active', '--quiet', 'lightdm.service']).returncode:
            return 'LightDM nicht aktiv'
        x = run(['runuser', '-u', 'groupalarm', '--', 'env', 'DISPLAY=:0',
                 'XAUTHORITY=/home/groupalarm/.Xauthority', 'xset', 'q'], 5)
        if x.returncode:
            return 'X11 antwortet nicht'
        # Check both browser and renderer. A live PID alone says nothing about a frozen tab.
        import websocket
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open('http://127.0.0.1:9222/json/list', timeout=5) as response:
            pages = json.load(response)
        pages = [page for page in pages if page.get('type') == 'page']
        if not pages:
            return 'Chromium hat keine Seite'
        url = pages[0]['webSocketDebuggerUrl']
        if not url.startswith('ws://127.0.0.1:9222/') and not url.startswith('ws://localhost:9222/'):
            return 'Unerwarteter Chromium-Diagnose-Endpunkt'
        connection = websocket.create_connection(url, timeout=5, suppress_origin=True,
                                                 http_no_proxy=['127.0.0.1', 'localhost'])
        try:
            connection.send(json.dumps({'id': 57, 'method': 'Runtime.evaluate',
                                        'params': {'expression': 'document.readyState', 'returnByValue': True}}))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                reply = json.loads(connection.recv())
                if reply.get('id') == 57:
                    return None if 'result' in reply and 'exceptionDetails' not in reply['result'] else 'Seitenprozess meldet Fehler'
            return 'Seitenprozess antwortet nicht'
        finally:
            connection.close()
    except Exception as exc:
        return 'Grafik/Chromium-Pruefung fehlgeschlagen: ' + type(exc).__name__


def recovery_action(attempts, reboot_allowed):
    if attempts == 0:
        return 'browser'
    if attempts == 1:
        return 'session'
    return 'reboot' if reboot_allowed else 'blocked'


def web_probe():
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open('http://127.0.0.1:8080/login', timeout=3) as response:
            return response.status == 200
    except Exception:
        return False


def health():
    cfg = config()
    log = logger('health')
    now = time.time()
    state = read_state('health')
    current_boot = boot_id()
    if state.get('boot_id') != current_boot:
        snapshot('Systemstart; vorheriger Boot siehe Journal')
        state.update(boot_id=current_boot, failures=0, attempts=0, healthy_since=now,
                     cooldown=now + 180)
        # Previous boot's evidence remains available even after another reboot.
        previous = journal('system', True)
        (LOGS / 'previous-boot.log').write_text(previous)
        os.chmod(LOGS / 'previous-boot.log', 0o640)
    state['checked'] = now
    disk = os.statvfs('/')
    state['resources'] = {'load': list(os.getloadavg()), 'disk_available_bytes': disk.f_bavail * disk.f_frsize,
                          'memory_available': next((line.strip() for line in Path('/proc/meminfo').read_text().splitlines()
                                                    if line.startswith('MemAvailable:')), 'unbekannt')}
    if now - state.get('last_telemetry', 0) >= 300:
        log.info('Messwerte: %s', state['resources'])
        state['last_telemetry'] = now
    with update_lock() as acquired:
        maintenance_pause = (not acquired or cfg.get('self_heal_enabled', True) is not True or
                             now < state.get('cooldown', 0))
        if maintenance_pause:
            state.update(status='paused', failures=0)
            save_state('health', state)
            return
        if web_probe():
            state['web_failures'] = 0
        else:
            state['web_failures'] = state.get('web_failures', 0) + 1
            log.warning('Webinterface ohne Antwort: %s/3', state['web_failures'])
            if state['web_failures'] >= 3:
                snapshot('Webinterface ohne Antwort; Dienst wird neu gestartet')
                run(['systemctl', 'restart', '--no-block', 'groupalarm-webinterface.service'])
                state['web_failures'] = 0
        if (KIOSK_STATE / 'kiosk.stopped').exists():
            state.update(status='paused', failures=0, reason='Kiosk absichtlich gestoppt')
            save_state('health', state)
            return
        reason = probe()
        if reason is None:
            if state.get('status') != 'healthy':
                log.info('Kiosk antwortet wieder')
                state['healthy_since'] = now
            state.update(status='healthy', failures=0, reason='Grafik und Chromium antworten')
            if now - state.setdefault('healthy_since', now) >= 600:
                state['attempts'] = 0
            save_state('health', state)
            return
        state.update(status='unhealthy', reason=reason, healthy_since=now)
        state['failures'] = state.get('failures', 0) + 1
        log.warning('Pruefung %s/3: %s', state['failures'], reason)
        if state['failures'] < 3:
            save_state('health', state)
            return
        # An operator may have stopped the kiosk while the probe was running.
        if (KIOSK_STATE / 'kiosk.stopped').exists():
            state.update(status='paused', failures=0, reason='Kiosk absichtlich gestoppt')
            save_state('health', state)
            return
        attempts = state.get('attempts', 0)
        allowed = cfg.get('self_heal_reboot', False) is True and now - state.get('last_reboot', 0) >= 86400
        action = recovery_action(attempts, allowed)
        snapshot(reason + '; Aktion: ' + action)
        state.update(failures=0, attempts=attempts + 1, cooldown=now + 120, action=action)
        # Record intent before acting; persistent budget prevents reboot loops.
        if action == 'reboot':
            state['last_reboot'] = now
        save_state('health', state)
        log.warning('Selbstheilung: %s; %s', action, reason)
        if action == 'browser':
            try:
                kiosk('restart')
            finally:
                # This stop was ours, not an operator's maintenance stop.
                (KIOSK_STATE / 'kiosk.stopped').unlink(missing_ok=True)
        elif action == 'session':
            run(['systemctl', 'restart', '--no-block', 'lightdm.service'])
        elif action == 'reboot':
            run(['journalctl', '--sync'], 10)
            result = run(['shutdown', '-r', '+1', 'GroupAlarm: Grafik nach Wiederherstellungsversuchen ohne Antwort'])
            if result.returncode:
                log.error('Neustartplanung fehlgeschlagen')
        else:
            log.error('Weitere Wiederherstellung blockiert: Neustart nicht erlaubt oder Tageslimit erreicht')


def status():
    value = read_state('update')
    if value.get('state') == 'running':
        with update_lock() as acquired:
            if acquired:
                value.update(state='interrupted', message='Update wurde unterbrochen; APT-Protokoll pruefen')
    return {'health': read_state('health'), 'update': value,
            'incident': read_state('incident'), 'version': '5.7'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['update', 'health', 'logs', 'status'])
    parser.add_argument('--auto', action='store_true')
    parser.add_argument('--source', choices=list(SOURCES) + ['update', 'health', 'previous'], default='system')
    parser.add_argument('--previous', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Root erforderlich')
    os.umask(0o027)
    if args.action == 'update':
        return update(args.auto)
    if args.action == 'health':
        health()
    elif args.action == 'status':
        print(json.dumps(status(), ensure_ascii=False))
    else:
        if args.source in SOURCES:
            text = journal(args.source, args.previous)
        else:
            path = LOGS / {'update': 'update.log', 'health': 'health.log', 'previous': 'previous-boot.log'}[args.source]
            try:
                with path.open() as stream:
                    text = ''.join(deque(stream, maxlen=250))[-100000:]
            except FileNotFoundError:
                text = 'Noch kein Protokoll vorhanden.\n'
        print(redact(text))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
