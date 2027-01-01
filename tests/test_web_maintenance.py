import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock


class WebMaintenanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        with patch.dict(os.environ, HOME=cls.temp.name):
            spec = importlib.util.spec_from_file_location('web_test', Path(__file__).resolve().parents[1] / 'groupalarm_webinterface.py')
            cls.web = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.web)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.client = self.web.app.test_client()
        with self.client.session_transaction() as session:
            session['logged_in'] = True

    def test_new_endpoints_require_login(self):
        client = self.web.app.test_client()
        self.assertEqual(client.get('/api/maintenance/status').status_code, 401)
        self.assertEqual(client.get('/api/logs?source=system').status_code, 401)

    def test_update_queues_root_service_without_blocking_request(self):
        with patch.object(self.web, 'run_command', return_value=Mock(returncode=0)) as command:
            response = self.client.post('/api/system/update')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(command.call_args.args[0], ['sudo', '-n', '/usr/bin/systemctl', 'start', '--no-block', 'groupalarm-manual-update.service'])

    def test_untrusted_log_paths_are_rejected(self):
        with patch.object(self.web, 'run_command') as command:
            self.assertEqual(self.client.get('/api/logs?source=../../etc/shadow').status_code, 400)
            command.assert_not_called()

    def test_previous_kernel_log_uses_fixed_helper_arguments(self):
        with patch.object(self.web, 'run_command', return_value=Mock(stdout='kernel log\n')) as command:
            response = self.client.get('/api/logs?source=kernel&boot=previous')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(command.call_args.args[0][-3:], ['--source', 'kernel', '--previous'])

    def test_missing_maintenance_helper_is_reported(self):
        with patch.object(self.web, 'run_command', side_effect=OSError('missing')):
            self.assertEqual(self.client.get('/api/maintenance/status').status_code, 503)

    def test_timer_failure_is_not_reported_as_success(self):
        with patch.object(self.web, 'apply_update_schedule', return_value=False):
            response = self.client.post('/api/config/save', json={'groupalarm_url': 'https://example.test/'})
        self.assertEqual(response.status_code, 500)

    def test_dashboard_and_config_expose_recovery_controls(self):
        self.assertEqual(self.client.get('/').status_code, 200)
        cfg, _ = self.web.normalize_config({})
        self.assertTrue(cfg['self_heal_enabled'])
        self.assertFalse(cfg['self_heal_reboot'])

    def test_combined_logs_are_labelled_and_sorted_by_time(self):
        values = {'system': '2027-01-01T10:00:02+00:00 kernel error\n',
                  'web': '[2027-01-01 09:00:00] WARNING first\n'}
        with patch.object(self.web, 'read_log_source', side_effect=lambda src, prev: values.get(src, '')):
            text = self.web.combined_logs()
        self.assertIn('[Webinterface]', text)
        self.assertIn('[System/Kernel/Dienste]', text)
        self.assertLess(text.index('WARNING first'), text.index('kernel error'))

    def test_combined_logs_keep_available_sources_when_one_fails(self):
        def read(source, previous):
            if source == 'system':
                raise OSError('unavailable')
            return '2027-01-01 10:00:00 INFO available\n' if source == 'web' else ''
        with patch.object(self.web, 'read_log_source', side_effect=read):
            text = self.web.combined_logs()
        self.assertIn('WARNING', text)
        self.assertIn('INFO available', text)


if __name__ == '__main__':
    unittest.main()
