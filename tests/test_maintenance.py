import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock

SPEC = importlib.util.spec_from_file_location('maintenance', Path(__file__).resolve().parents[1] / 'groupalarm-maintenance.py')
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for name, value in {'CONFIG': root / 'config.json', 'KIOSK_STATE': root,
                            'STATE': root / 'state', 'LOGS': root / 'logs',
                            'LOCK': root / 'update.lock'}.items():
            p = patch.object(m, name, value)
            p.start()
            self.addCleanup(p.stop)
        for name in ('health', 'update'):
            log = m.logging.getLogger(name)
            for handler in log.handlers[:]:
                handler.close()
                log.removeHandler(handler)
        self.cfg = {'auto_update_enabled': True, 'auto_update_reboot': True,
                    'self_heal_enabled': True, 'self_heal_reboot': True}
        self.write_config()
        web = patch.object(m, 'web_probe', return_value=True)
        web.start()
        self.addCleanup(web.stop)
        self.clock = patch.object(m.time, 'time', return_value=2000000000)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def tearDown(self):
        for name in ('health', 'update'):
            log = m.logging.getLogger(name)
            for handler in log.handlers[:]:
                handler.close()
                log.removeHandler(handler)

    def write_config(self):
        m.CONFIG.write_text(json.dumps(self.cfg))

    def test_update_refresh_failure_restores_browser_and_does_not_upgrade_or_reboot(self):
        with patch.object(m, 'apt', side_effect=RuntimeError('refresh failed')) as apt, \
             patch.object(m, 'kiosk', return_value=True) as kiosk, patch.object(m, 'run') as command:
            self.assertEqual(m.update(True), 1)
        self.assertEqual(apt.call_count, 1)
        self.assertEqual(kiosk.call_args_list, [unittest.mock.call('status'), unittest.mock.call('stop'), unittest.mock.call('start')])
        command.assert_not_called()
        self.assertEqual(m.read_state('update')['state'], 'failed')

    def test_upgrade_failure_cannot_report_success(self):
        with patch.object(m, 'apt', side_effect=[None, RuntimeError('upgrade failed')]), \
             patch.object(m, 'kiosk', return_value=True), patch.object(m, 'run') as command:
            self.assertEqual(m.update(True), 1)
        command.assert_not_called()
        self.assertEqual(m.read_state('update')['state'], 'failed')

    def test_manual_update_uses_both_apt_steps_and_preserves_intentional_stop(self):
        with patch.object(m, 'apt') as apt, patch.object(m, 'kiosk', return_value=False) as kiosk, \
             patch.object(m, 'run', return_value=Mock(returncode=0, stdout='')) as command:
            self.assertEqual(m.update(False), 0)
        self.assertEqual([x.args[0] for x in apt.call_args_list],
                         [['update', '--error-on=any'], ['upgrade', '--with-new-pkgs', '-y']])
        kiosk.assert_called_once_with('status')
        command.assert_called_once()
        self.assertIn('--upgradable', command.call_args.args[0])
        self.assertEqual(m.read_state('update')['state'], 'success')

    def test_successful_auto_update_can_schedule_reboot(self):
        with patch.object(m, 'apt'), patch.object(m, 'kiosk', return_value=True), \
             patch.object(m, 'run', return_value=Mock(returncode=0, stdout='')) as command:
            self.assertEqual(m.update(True), 0)
        self.assertEqual(command.call_args.args[0][:3], ['shutdown', '-r', '+1'])

    def test_lock_prevents_concurrent_update(self):
        with m.update_lock() as held:
            self.assertTrue(held)
            with m.update_lock() as acquired:
                self.assertFalse(acquired)

    def test_disabled_auto_update_does_nothing(self):
        self.cfg['auto_update_enabled'] = False
        self.write_config()
        with patch.object(m, 'apt') as apt:
            self.assertEqual(m.update(True), 0)
            apt.assert_not_called()

    def test_interrupted_update_status_is_not_success(self):
        m.save_state('update', {'state': 'running', 'boot_id': 'old'})
        self.assertEqual(m.status()['update']['state'], 'interrupted')

    def prepare_health(self, attempts=0, **extra):
        state = {'boot_id': m.boot_id(), 'cooldown': 0, 'failures': 2, 'attempts': attempts}
        state.update(extra)
        m.save_state('health', state)

    def test_recovery_escalates_browser_then_session_then_reboot(self):
        for attempts, expected in [(0, 'browser'), (1, 'session'), (2, 'reboot')]:
            self.prepare_health(attempts)
            with patch.object(m, 'probe', return_value='frozen'), patch.object(m, 'snapshot'), \
                 patch.object(m, 'kiosk', return_value=True) as kiosk, \
                 patch.object(m, 'run', return_value=Mock(returncode=0)) as command:
                m.health()
            state = m.read_state('health')
            self.assertEqual(state['action'], expected)
            if expected == 'browser':
                kiosk.assert_called_once_with('restart')
            elif expected == 'session':
                command.assert_called_once_with(['systemctl', 'restart', '--no-block', 'lightdm.service'])
            else:
                self.assertEqual(state['last_reboot'], 2000000000)
                self.assertEqual(command.call_args.args[0][0], 'shutdown')

    def test_no_reboot_loop_within_24_hours(self):
        self.prepare_health(2, last_reboot=2000000000 - 3600)
        with patch.object(m, 'probe', return_value='frozen'), patch.object(m, 'snapshot'), patch.object(m, 'run') as command:
            m.health()
        command.assert_not_called()
        self.assertEqual(m.read_state('health')['action'], 'blocked')

    def test_reboot_requires_explicit_opt_in(self):
        del self.cfg['self_heal_reboot']
        self.write_config()
        self.prepare_health(2)
        with patch.object(m, 'probe', return_value='frozen'), patch.object(m, 'snapshot'), patch.object(m, 'run') as command:
            m.health()
        command.assert_not_called()

    def test_intentional_stop_and_update_pause_health(self):
        self.prepare_health()
        (m.KIOSK_STATE / 'kiosk.stopped').touch()
        with patch.object(m, 'probe') as probe:
            m.health()
            probe.assert_not_called()
        (m.KIOSK_STATE / 'kiosk.stopped').unlink()
        with m.update_lock(), patch.object(m, 'probe') as probe:
            m.health()
            probe.assert_not_called()

    def test_three_failures_required(self):
        self.prepare_health(failures=0)
        with patch.object(m, 'probe', return_value='frozen'), patch.object(m, 'snapshot') as snapshot:
            m.health()
            m.health()
        snapshot.assert_not_called()
        self.assertEqual(m.read_state('health')['failures'], 2)

    def test_healthy_kiosk_and_cooldown_never_restart(self):
        self.prepare_health(cooldown=2000000100)
        with patch.object(m, 'probe') as probe:
            m.health()
            probe.assert_not_called()
        self.prepare_health()
        with patch.object(m, 'probe', return_value=None), patch.object(m, 'kiosk') as kiosk:
            m.health()
            kiosk.assert_not_called()
        self.assertEqual(m.read_state('health')['status'], 'healthy')

    def test_secrets_and_url_queries_are_redacted(self):
        self.cfg['groupalarm_token'] = 'SENSITIVE_TOKEN'
        self.write_config()
        text = m.redact('SENSITIVE_TOKEN https://example.test/?view_token=abc password=hidden')
        self.assertNotIn('SENSITIVE_TOKEN', text)
        self.assertNotIn('abc', text)
        self.assertNotIn('hidden', text)

    def test_web_failure_restarts_only_web_service(self):
        self.prepare_health(web_failures=2)
        with patch.object(m, 'web_probe', return_value=False), patch.object(m, 'probe', return_value=None), \
             patch.object(m, 'snapshot'), patch.object(m, 'run') as command, patch.object(m, 'kiosk') as kiosk:
            m.health()
        command.assert_called_once_with(['systemctl', 'restart', '--no-block', 'groupalarm-webinterface.service'])
        kiosk.assert_not_called()

    def test_budget_resets_only_after_ten_observed_healthy_minutes(self):
        self.prepare_health(attempts=2, status='paused', healthy_since=1999999000)
        with patch.object(m, 'probe', return_value=None):
            m.health()
            self.assertEqual(m.read_state('health')['attempts'], 2)
            self.assertEqual(m.read_state('health')['healthy_since'], 2000000000)
            with patch.object(m.time, 'time', return_value=2000000601):
                m.health()
            self.assertEqual(m.read_state('health')['attempts'], 0)

    def test_operator_stop_pauses_graphics_but_not_web_recovery(self):
        self.prepare_health(web_failures=2)
        (m.KIOSK_STATE / 'kiosk.stopped').touch()
        with patch.object(m, 'web_probe', return_value=False), patch.object(m, 'probe') as probe, \
             patch.object(m, 'snapshot'), patch.object(m, 'run') as command:
            m.health()
        command.assert_called_once_with(['systemctl', 'restart', '--no-block', 'groupalarm-webinterface.service'])
        probe.assert_not_called()
        self.assertTrue((m.KIOSK_STATE / 'kiosk.stopped').exists())


if __name__ == '__main__':
    unittest.main()
