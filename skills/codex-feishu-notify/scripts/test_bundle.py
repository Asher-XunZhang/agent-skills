import hashlib
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest import mock
import zipfile

import bundle_transport as bundles
import drive_delivery as drive
from format_result import prepare_parts
from lark_client import DeliveryError
import notify


class BundleTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def event(self, files):
        event = {'key':'bundle-fixture', 'title':'fixture', 'cwd':str(self.root),
                 'result':'\n'.join('[{}](<{}>)'.format(path.name, path) for path in files)}
        event['rendered_parts'] = prepare_parts(event, self.root)
        return event

    def test_images_files_same_names_and_nested_directory_become_one_zip(self):
        first=self.root/'a';first.mkdir();second=self.root/'b';second.mkdir()
        a=first/'report.txt';a.write_bytes(b'one')
        b=second/'report.txt';b.write_bytes(b'two')
        folder=self.root/'result';(folder/'empty').mkdir(parents=True)
        (folder/'data.csv').write_bytes(b'x,y\n1,2\n')
        event=self.event([a,b,folder])
        bundles.prepare_bundle(event,self.root)
        self.assertEqual([p['kind'] for p in event['rendered_parts']],['post','file'])
        with zipfile.ZipFile(event['rendered_parts'][1]['source']) as z:
            self.assertEqual(z.read('report.txt'),b'one')
            self.assertEqual(z.read('report-2.txt'),b'two')
            self.assertEqual(z.read('result/data.csv'),b'x,y\n1,2\n')
            self.assertIn('result/empty/',z.namelist())
            for row in z.read('CONTENTS.sha256').decode().splitlines():
                checksum,name=row.split('  ',1)
                self.assertEqual(hashlib.sha256(z.read(name)).hexdigest(),checksum)
        frozen=json.dumps(event,sort_keys=True)
        bundles.prepare_bundle(event,self.root)
        self.assertEqual(json.dumps(event,sort_keys=True),frozen)

    def test_existing_zip_is_reused_and_large_zip_is_one_cloud_part(self):
        archive=self.root/'provided.zip'
        with zipfile.ZipFile(archive,'w') as z:z.writestr('result.txt','result')
        event=self.event([archive])
        bundles.prepare_bundle(event,self.root,limit=1)
        self.assertEqual([p['kind'] for p in event['rendered_parts']],['post','cloud'])
        self.assertEqual(Path(event['rendered_parts'][1]['source']).read_bytes(),archive.read_bytes())
        self.assertNotIn('multipart_files',event)

    def test_single_empty_directory_keeps_its_structure_and_valid_empty_manifest(self):
        folder=self.root/'empty';folder.mkdir()
        event=self.event([folder])
        bundles.prepare_bundle(event,self.root)
        with zipfile.ZipFile(event['rendered_parts'][1]['source']) as z:
            self.assertIn('empty/',z.namelist())
            self.assertEqual(z.read('CONTENTS.sha256'),b'')

    def test_directory_and_file_with_same_top_level_name_stay_extractable(self):
        a=self.root/'a';a.mkdir();b=self.root/'b';b.mkdir()
        file=a/'result';file.write_bytes(b'file')
        folder=b/'result';folder.mkdir();(folder/'data.txt').write_bytes(b'nested')
        event=self.event([file,folder]);bundles.prepare_bundle(event,self.root)
        with zipfile.ZipFile(event['rendered_parts'][1]['source']) as z:
            self.assertEqual(z.read('result'),b'file')
            self.assertEqual(z.read('result-2/data.txt'),b'nested')

    def test_snapshot_is_independent_of_original_and_acknowledged_part_is_not_rebundled(self):
        path=self.root/'report.txt';path.write_bytes(b'original')
        event=self.event([path]);path.write_bytes(b'changed')
        event.update(next_part=1,message_ids=['om_post'])
        bundles.prepare_bundle(event,self.root)
        self.assertEqual(event['part_receipts'],{'bundle-fixture:0':'om_post'})
        with zipfile.ZipFile(event['rendered_parts'][1]['source']) as z:self.assertEqual(z.read('report.txt'),b'original')

    def test_remote_download_is_bounded_and_rejects_private_hosts(self):
        private=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',80))]
        with mock.patch.object(bundles.socket,'getaddrinfo',return_value=private):
            with self.assertRaises(ValueError):bundles.public_url('http://example.com/image.png')
        for url in ('file:///tmp/a','https://user:password@example.com/a','https://example.com:9000/a'):
            with self.assertRaises(ValueError):bundles.public_url(url)
        response=mock.MagicMock();response.__enter__.return_value=response
        response.read.side_effect=[b'12345',b'']
        opener=mock.Mock();opener.open.return_value=response
        destination=self.root/'download.png'
        with mock.patch.object(bundles,'public_url',side_effect=lambda url:url), mock.patch.object(bundles.urllib.request,'build_opener',return_value=opener), mock.patch.object(bundles,'MAX_REMOTE_BYTES',3):
            with self.assertRaises(ValueError):bundles.fetch_remote('https://example.com/image.png',destination)
        self.assertFalse(destination.exists())

    def test_missing_file_notice_survives_and_other_files_are_bundled(self):
        good=self.root/'ok.txt';good.write_bytes(b'ok')
        event=self.event([good,self.root/'missing.txt'])
        bundles.prepare_bundle(event,self.root)
        self.assertEqual(len(event['attachment_issues']),1)
        self.assertEqual([p['kind'] for p in event['rendered_parts']],['post','file'])


class CloudDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);(self.root/'home/sessions').mkdir(parents=True)
        self.settings={'codex_home':str(self.root/'home'),'lark_cli':'fixture-cli','recipient_id':'ou_fixture','recipient_type':'user'}
        source=self.root/'source.zip';source.write_bytes(b'fixture')
        self.part={'kind':'cloud','source':str(source),'delivery_key':'fixture:bundle:1'}
        self.event={'key':'fixture','title':'fixture','bundle':{'name':'source.zip','size':7,'sha256':hashlib.sha256(b'fixture').hexdigest()}}
        self.calls=[]

    def cli(self,settings,args,**kwargs):
        self.calls.append(args[:2])
        if args[0]=='auth':return {'identities':{'user':{'openId':'ou_fixture'}}}
        if args[1]=='+upload':return {'file_token':'file_fixture','url':'https://example.feishu.cn/file/file_fixture'}
        raise AssertionError('Unexpected CLI call')

    def test_upload_checkpoint_is_saved_before_card_and_reused_after_restart(self):
        count=[]
        with mock.patch.object(drive,'run_cli',side_effect=self.cli):
            card=drive.prepare_cloud(self.settings,self.event,self.part,lambda:count.append(json.dumps(self.event)))
            restored=json.loads(json.dumps(self.event))
            again=drive.prepare_cloud(self.settings,restored,self.part,lambda:None)
        self.assertEqual(card,again)
        self.assertEqual(sum(c[1]=='+upload' for c in self.calls),1)
        self.assertTrue(any('file_fixture' in saved for saved in count))
        self.assertEqual(card['content']['schema'],'2.0')

    def test_no_implicit_access_grant_for_another_recipient(self):
        self.settings['recipient_id']='ou_other'
        with mock.patch.object(drive,'run_cli',side_effect=self.cli):
            with self.assertRaises(DeliveryError) as error:drive.prepare_cloud(self.settings,self.event,self.part,lambda:None)
        self.assertTrue(error.exception.blocked)
        self.assertFalse(any(c[1]=='+upload' for c in self.calls))

    def test_missing_url_can_retry_without_duplicate_upload(self):
        attempts=[]
        def cli(settings,args,**kwargs):
            attempts.append(args[1])
            if args[0]=='auth':return {'identities':{'user':{'openId':'ou_fixture'}}}
            if args[1]=='+upload':return {'file_token':'file_fixture'}
            raise DeliveryError('metadata temporarily unavailable')
        with mock.patch.object(drive,'run_cli',side_effect=cli):
            with self.assertRaises(DeliveryError):drive.prepare_cloud(self.settings,self.event,self.part,lambda:None)
        with mock.patch.object(drive,'run_cli',return_value={'url':'https://example.feishu.cn/file/file_fixture'}):
            drive.prepare_cloud(self.settings,self.event,self.part,lambda:None)
        self.assertEqual(attempts.count('+upload'),1)

    def test_unknown_upload_result_is_blocked_instead_of_duplicated(self):
        def cli(settings,args,**kwargs):
            if args[0]=='auth':return {'identities':{'user':{'openId':'ou_fixture'}}}
            raise subprocess.TimeoutExpired('fixture-cli',1)
        with mock.patch.object(drive,'run_cli',side_effect=cli):
            with self.assertRaises(DeliveryError) as error:drive.prepare_cloud(self.settings,self.event,self.part,lambda:None)
        self.assertTrue(error.exception.blocked)
        with mock.patch.object(drive,'run_cli') as run:
            with self.assertRaises(DeliveryError):drive.prepare_cloud(self.settings,self.event,self.part,lambda:None)
            run.assert_not_called()

    def test_non_json_upload_outcome_is_not_blindly_retried(self):
        def cli(settings,args,**kwargs):
            if args[0]=='auth':return {'identities':{'user':{'openId':'ou_fixture'}}}
            raise DeliveryError('response lost',uncertain=True)
        with mock.patch.object(drive,'run_cli',side_effect=cli):
            with self.assertRaises(DeliveryError) as error:drive.prepare_cloud(self.settings,self.event,self.part,lambda:None)
        self.assertTrue(error.exception.blocked)
        self.assertTrue(self.event['cloud_uploads'][self.part['delivery_key']]['uncertain'])

    def test_watcher_retries_only_card_after_successful_cloud_upload(self):
        sent=[]
        def failed(settings,part,key):
            sent.append(part['kind']);raise DeliveryError('temporary card failure')
        watcher=notify.Watcher(self.root,self.settings,failed)
        event=dict(self.event,transport_version=2,rendered_parts=[self.part],part_receipts={},part_failures={},next_part=0,next_retry=0,attempts=0,message_ids=[])
        watcher.state['pending']['fixture']=event
        with mock.patch.object(drive,'run_cli',side_effect=self.cli):watcher.deliver()
        restored=notify.Watcher(self.root,self.settings,lambda s,p,k:'om_card')
        restored.state['pending']['fixture']['next_retry']=0
        with mock.patch.object(drive,'run_cli') as run:
            restored.deliver();run.assert_not_called()
        self.assertEqual(restored.state['sent']['fixture']['formats'],['cloud'])
        self.assertEqual(sent,['interactive'])
        self.assertFalse(restored.state['pending'])
