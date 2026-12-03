import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from attachment_transport import prepare_transport, progress
from restore_attachments import restore
from format_result import clean_result
import notify


class AttachmentDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def event(self):
        media = self.root / 'media' / 'fixture'
        media.mkdir(parents=True)
        (media / '01-recording.gz').write_bytes(bytes(range(256)) * 5)
        (media / '02-README.md').write_text('readme', encoding='utf-8')
        return {'key': 'fixture', 'title': 'fixture', 'next_part': 1, 'message_ids': ['om_post'],
                'attempts': 8, 'next_retry': 1, 'blocked': True, 'media_dir': str(media),
                'rendered_parts': [{'kind': 'post', 'content': {}},
                                   {'kind': 'file', 'source': str(media / '01-recording.gz')},
                                   {'kind': 'file', 'source': str(media / '02-README.md')}]}

    def test_migration_restore_and_stable_identity(self):
        event = self.event()
        prepare_transport(event, self.root, limit=1000)
        progress(event)
        self.assertEqual(event['part_receipts'], {'fixture:0': 'om_post'})
        self.assertEqual(event['rendered_parts'][1]['delivery_key'], 'fixture:2')
        self.assertFalse(event['blocked'])
        self.assertEqual(event['part_failures'], {})
        target = self.root / 'download'
        target.mkdir()
        for p in event['rendered_parts']:
            if p['kind'] == 'file':
                shutil.copyfile(p['source'], target / Path(p['source']).name)
        result = restore(target)
        self.assertEqual(result[0].read_bytes(), bytes(range(256)) * 5)
        self.assertEqual(restore(target), result)
        serialized = json.dumps(event, sort_keys=True)
        prepare_transport(event, self.root, limit=1000)
        self.assertEqual(json.dumps(event, sort_keys=True), serialized)
        result[0].unlink()
        part = next(target.glob('*.part001'))
        part.write_bytes(b'corrupt')
        with self.assertRaises(ValueError):
            restore(target)
        self.assertFalse(result[0].exists())
        self.assertFalse(list(target.glob('.restore-*')))

    def test_different_existing_destination_is_preserved(self):
        event = self.event()
        prepare_transport(event, self.root, limit=1000)
        folder = Path(event['media_dir']) / 'transport'
        (folder / 'recording.gz').write_bytes(b'keep me')
        with self.assertRaises(ValueError):
            restore(folder)
        self.assertEqual((folder / 'recording.gz').read_bytes(), b'keep me')

    def watcher(self, sender):
        (self.root / 'home' / 'sessions').mkdir(parents=True)
        return notify.Watcher(self.root, {'codex_home': str(self.root / 'home')}, sender)

    def test_restart_retries_failed_file_only_and_later_file_is_delivered(self):
        attempts = []
        def sender(settings, part, key):
            attempts.append(key)
            if key.endswith(':1'):
                raise RuntimeError('temporary upload error')
            return 'om_' + key
        watcher = self.watcher(sender)
        event = self.event()
        event.update(next_part=0, message_ids=[], attempts=0, next_retry=0, blocked=False)
        prepare_transport(event, self.root)  # Already-frozen v1.3 queues keep their original receipts.
        watcher.state['pending']['fixture'] = event
        watcher.deliver()
        self.assertIn('fixture:2', attempts)
        self.assertEqual(event['next_part'], 1)
        resumed = []
        watcher = notify.Watcher(self.root, watcher.settings, lambda s,p,k: resumed.append(k) or 'om_retry')
        watcher.state['pending']['fixture']['next_retry'] = 0
        watcher.deliver()
        self.assertEqual(resumed, ['fixture:1'])
        self.assertIn('fixture', watcher.state['sent'])

    def test_gate_stops_later_files(self):
        attempts = []
        def sender(settings, part, key):
            attempts.append(key)
            raise notify.DeliveryError('approval required', blocked=True)
        watcher = self.watcher(sender)
        event = self.event()
        event.update(next_part=0, message_ids=[], attempts=0, next_retry=0, blocked=False)
        watcher.state['pending']['fixture'] = event
        watcher.deliver()
        self.assertEqual(attempts, ['fixture:0'])
        self.assertTrue(event['gate_blocked'])
        watcher.deliver()
        self.assertEqual(len(attempts), 1)

    def test_usage_details_and_code(self):
        usage = '<details>\n<summary>Token 用量（已落盘快照）</summary>\n表格\n记账诊断\n</details>'
        business = '<details>\n<summary>实验详情</summary>\n业务内容\n</details>'
        text, _ = clean_result('结果\n' + usage + '\n' + business + '\n```html\n' + usage + '\n```')
        self.assertIn(business, text)
        self.assertEqual(text.count('记账诊断'), 1)
        self.assertEqual(text.count('Token 用量'), 1)

    def test_migrated_gate_is_not_bypassed_and_can_be_rearmed(self):
        event = self.event()
        event['last_error'] = 'lark-cli exit 10: approval required'
        prepare_transport(event, self.root, limit=1000)
        progress(event)
        self.assertTrue(event['gate_blocked'])
        event.pop('gate_blocked')
        event.pop('last_error')
        event['part_failures'] = {}
        prepare_transport(event, self.root, limit=1000)
        progress(event)
        self.assertFalse(event['blocked'])

    def test_multiple_large_files_with_same_name_get_distinct_outputs(self):
        event = self.event()
        other = self.root / 'other'
        other.mkdir()
        path = other / 'recording.gz'
        path.write_bytes(b'z' * 1200)
        event['rendered_parts'].append({'kind':'file', 'source':str(path)})
        prepare_transport(event, self.root, limit=1000)
        self.assertEqual(len({f['name'].casefold() for f in event['multipart_files']}), 2)

    def test_non_json_gate_and_missing_receipt(self):
        settings = {'lark_cli':'test-cli', 'recipient_id':'ou_test'}
        with mock.patch.object(notify.subprocess, 'run', return_value=mock.Mock(returncode=10, stdout='', stderr='approval required')):
            with self.assertRaises(notify.DeliveryError) as error:
                notify.send_message(settings, {'kind':'text', 'text':'test'}, 'key')
            self.assertTrue(error.exception.blocked)
        with mock.patch.object(notify.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout='{"ok":true,"data":{}}', stderr='')):
            with self.assertRaises(notify.DeliveryError):
                notify.send_message(settings, {'kind':'text', 'text':'test'}, 'key')

if __name__ == '__main__':
    unittest.main()
