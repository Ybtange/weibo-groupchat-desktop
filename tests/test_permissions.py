import unittest
from unittest.mock import patch
import collector
import llm_client
import permissions
import store
import web_runtime


class PermissionTests(unittest.TestCase):
    def test_explicit_modes(self):
        cfg = {'safety': dict(allow_message_sending=True, no_message_sending=False,
                              allow_realtime_poll=True, auto_receive_on_start=True)}
        flags = permissions.safety_flags(cfg)
        self.assertTrue(flags['allow_message_sending'] and flags['allow_realtime_poll'])
        self.assertFalse(flags['no_message_sending'])
        self.assertTrue(flags['auto_receive_on_start'])
        del cfg['safety']['no_message_sending']
        self.assertFalse(permissions.safety_flags(cfg)['allow_message_sending'])

    def test_bad_types_cannot_grant_access(self):
        for x in ('false', 'true', 1, 0, None, [], {}, 'off'):
            with self.subTest(value=x):
                cfg = {'llm': dict(enabled=x, allow_private_host=x),
                       'safety': dict(allow_realtime_poll=x, auto_receive_on_start=x,
                                      allow_message_sending=x, no_message_sending=False)}
                self.assertTrue(permissions.invalid_flags(cfg))
                flags = permissions.safety_flags(cfg)
                self.assertFalse(any(flags.values()))
                self.assertFalse(llm_client.config_of(cfg)['enabled'])
                self.assertFalse(llm_client.config_of(cfg)['allow_private_host'])
                with self.assertRaises(collector.CollectorError):
                    collector._require_switch(cfg, 'allow_realtime_poll', 'poll')
                cfg['safety'].update(allow_message_sending=True, no_message_sending=x)
                self.assertTrue(permissions.safety_flags(cfg)['no_message_sending'])
                with self.assertRaises(collector.CollectorError):
                    collector._require_switch(cfg, 'allow_message_sending', 'send')

    def test_projection_and_confirmation(self):
        cfg = {'safety': 'bad', 'llm': {'enabled': 'false'}}
        db = store.connect(':memory:')
        self.addCleanup(db.close)
        rt = web_runtime.Runtime(db, cfg_loader=lambda: cfg)
        c = rt.capabilities()
        self.assertFalse(c['llm_enabled'] or c['allow_realtime_poll'])
        self.assertIn('llm.enabled', c['note'])
        cfg.update(safety={}, llm=dict(enabled=True, model='demo', api_key='mock', base_url='https://example.invalid'))
        with patch.object(rt, '_ai_fail', side_effect=lambda msg: {'ok': False, 'error': msg}), patch('llm_client.chat') as call:
            for value in (True, False, 'true', 1):
                self.assertFalse(rt.ai_analyze({'confirmed': value})['ok'])
            call.assert_not_called()
