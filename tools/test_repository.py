"""Tests for publish gates: secrets must not be echoed or silently accepted."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import skill_repo


class PublishGateTest(unittest.TestCase):
    def test_personal_paths_and_credentials_are_detected_without_echo(self):
        cases = [b'/Us' + b'ers/alice/private/report.txt',
                 b'C:\\Us' + b'ers\\alice\\report.txt',
                 b'ghp_' + b'a' * 30,
                 b'/var/' + b'folders/ab/private-file',
                 b'10.' + b'1.2.3',
                 b'https://service' + b'.internal/api',
                 b'ou_' + b'1a' * 16,
                 b'-----BEGIN ' + b'OPENSSH PRIVATE KEY-----',
                 b'access_token = "' + b'a' * 32 + b'"']
        for value in cases:
            with self.subTest(value_length=len(value)):
                findings = skill_repo.private_findings(value)
                self.assertTrue(findings)
                self.assertNotIn(value.decode(), str(findings))

    def test_placeholders_and_general_system_paths_are_allowed(self):
        self.assertEqual(skill_repo.private_findings(b'ou_fixture cli_example ${ACCESS_TOKEN} /usr/bin/python3'), [])

    def test_missing_platform_and_false_claim_are_blocked(self):
        platforms = [{'id':name, 'compatible':True, 'verification':'not-tested', 'notes':'not verified'}
                     for name in ('windows','macos','linux')]
        self.assertEqual(skill_repo.platform_errors(platforms), [])
        self.assertTrue(skill_repo.platform_errors(platforms[:-1]))
        platforms[0]['compatible'] = False
        self.assertTrue(skill_repo.platform_errors(platforms))
        platforms[0]['verification'] = 'unsupported'
        self.assertEqual(skill_repo.platform_errors(platforms), [])

    def test_path_escape_and_symlink_are_rejected(self):
        for value in ('../secret', '/secret', 'C:\\secret', 'a/../../secret'):
            with self.assertRaises(ValueError):
                skill_repo.safe_relative(value)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / 'file'; target.write_text('fixture')
            try:
                (root / 'link').symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest('symlink creation unavailable')
            with self.assertRaises(ValueError):
                list(skill_repo.source_files(root))

    def test_manifest_detects_unlisted_files_and_changed_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            content = b'public fixture'
            (root/'SKILL.md').write_bytes(content)
            (root/'MANIFEST.sha256').write_text(skill_repo.digest(content) + '  SKILL.md\n')
            self.assertEqual(len(skill_repo.manifest(root)), 1)
            (root/'extra.txt').write_bytes(b'not reviewed')
            with self.assertRaises(ValueError):skill_repo.manifest(root)
            (root/'extra.txt').unlink()
            (root/'SKILL.md').write_bytes(b'changed')
            with self.assertRaises(ValueError):skill_repo.manifest(root)

    def test_archive_preserves_reviewed_files_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); folder=root/'skills/demo'; folder.mkdir(parents=True)
            (folder/'SKILL.md').write_bytes(b'public fixture')
            (folder/'MANIFEST.sha256').write_text(skill_repo.digest(b'public fixture') + '  SKILL.md\n')
            entry={'name':'demo','path':'skills/demo'}
            with mock.patch.object(skill_repo, 'ROOT', root):
                output=root/'demo.zip'
                skill_repo.generic_build(entry,output)
                skill_repo.verify_archive(entry,output)

    def test_force_added_ignored_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / '.git').mkdir()
            (root / 'skills').mkdir()
            with mock.patch.object(skill_repo, 'ROOT', root), mock.patch.object(skill_repo.subprocess, 'check_output', return_value=b'dist/private.json\0'):
                with self.assertRaisesRegex(ValueError, 'generated/private directory'):
                    skill_repo.validate([])
