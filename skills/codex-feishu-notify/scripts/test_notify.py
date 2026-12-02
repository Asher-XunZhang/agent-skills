import datetime as dt
import base64
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
spec = importlib.util.spec_from_file_location("notify", Path(__file__).with_name("notify.py"))
notify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notify)
from format_result import clean_result, prepare_parts, split_markdown


class NotificationsTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.home = self.root / "codex"
        (self.home / "sessions").mkdir(parents=True)
        self.settings = {"codex_home": str(self.home),
                         "excluded_originators": ["cc-connect-codex-agent"]}
        self.sent = []
        self.sender = lambda config, text, key: self.sent.append((text, key)) or "om_test"
        self.watcher = notify.Watcher(self.root, self.settings, self.sender)

    def tearDown(self):
        self.temporary.cleanup()

    def record(self, kind, payload, when=None):
        return json.dumps({"timestamp": when or dt.datetime.now(dt.timezone.utc).isoformat(),
                           "type": kind, "payload": payload}) + "\n"

    def file(self, name="thread", **meta):
        path = self.home / "sessions" / (name + ".jsonl")
        path.write_text(self.record("session_meta", dict(id=name, cwd="/project", **meta)), encoding="utf-8")
        return path

    def append_done(self, path, turn="turn1", text="结果", newline=True, when=None):
        record = self.record("event_msg", {"type": "task_complete", "turn_id": turn,
                                           "last_agent_message": text}, when)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(record if newline else record[:-1])

    def test_existing_running_thread_and_restart_do_not_duplicate(self):
        path = self.file()
        self.watcher.scan()
        self.append_done(path)
        self.watcher.scan()
        self.watcher.deliver()
        restored = notify.Watcher(self.root, self.settings, self.sender)
        restored.scan()
        restored.deliver()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("结果", json.dumps(self.sent[0][0], ensure_ascii=False))

    def test_subagents_and_bridge_replies_are_excluded(self):
        for name, meta in [("sub", {"source": {"subagent": {"parent": "root"}}}),
                           ("bridge", {"originator": "cc-connect-codex-agent"})]:
            self.append_done(self.file(name, **meta))
        self.watcher.scan()
        self.watcher.deliver()
        self.assertEqual(self.sent, [])

    def test_old_history_and_duplicate_completion_records_are_not_sent(self):
        path = self.file()
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat()
        self.append_done(path, turn="old", when=old)
        self.append_done(path, turn="new")
        self.append_done(path, turn="new")
        self.watcher.scan()
        self.watcher.deliver()
        self.assertEqual(len(self.sent), 1)

    def test_partial_json_line_waits_for_newline(self):
        path = self.file()
        self.watcher.scan()
        self.append_done(path, newline=False)
        self.watcher.scan()
        self.assertFalse(self.watcher.state["pending"])
        with path.open("a", encoding="utf-8") as stream:
            stream.write("\n")
        self.watcher.scan()
        self.assertEqual(len(self.watcher.state["pending"]), 1)

    def test_old_file_mtime_does_not_hide_a_new_completion(self):
        path = self.file()
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat()
        self.append_done(path, turn="old", text="historical-only", when=old)
        self.append_done(path, turn="fresh", text="fresh-completion")
        # Filesystem timestamps may lag the wall clock or survive a restore.
        os.utime(path, (1, 1))
        self.watcher.scan()
        self.watcher.deliver()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("fresh-completion", str(self.sent[0][0]))
        self.assertNotIn("historical-only", str(self.sent[0][0]))

    def test_chunk_retry_keeps_already_delivered_part(self):
        path = self.file()
        self.append_done(path, text="长结果" * 2500)
        self.watcher.scan()
        calls = []
        def flaky(config, text, key):
            calls.append(key)
            if key.endswith(":1"):
                raise RuntimeError("offline")
            return "om_first"
        self.watcher.sender = flaky
        self.watcher.deliver()
        event = next(iter(self.watcher.state["pending"].values()))
        self.assertEqual(event["next_part"], 1)
        event["next_retry"] = 0
        self.watcher.sender = self.sender
        self.watcher.deliver()
        self.assertTrue(any(key.endswith(":2") for key in calls))
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][1].endswith(":1"))
        self.assertFalse(self.watcher.state["pending"])

    def test_converted_delivery_plan_is_saved_before_network_retry(self):
        path = self.file()
        self.append_done(path, text="**最终结论**")
        self.watcher.scan()
        self.watcher.sender = lambda *args: (_ for _ in ()).throw(RuntimeError("offline"))
        self.watcher.deliver()
        persisted = json.loads((self.root / "state.json").read_text(encoding="utf-8"))
        event = next(iter(persisted["pending"].values()))
        self.assertEqual(event["rendered_parts"][0]["kind"], "post")
        restored = notify.Watcher(self.root, self.settings, self.sender)
        next(iter(restored.state["pending"].values()))["next_retry"] = 0
        restored.deliver()
        self.assertEqual(len(self.sent), 1)


class ResultFormatTest(unittest.TestCase):
    def test_internal_footer_removed_but_business_table_and_code_preserved(self):
        text = '''# 结果
| 项目 | 状态 |
| --- | --- |
| 校验 | 通过 |

```text
已落盘快照，这是代码里的原文
:codex-annotation{index="1"}
```
:codex-annotation{index="1" id="abc"}

已落盘快照，不含统计后生成内容。
| 范围 | 输入 | 其中缓存输入 | 非缓存输入 | 输出（含推理） | 总数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 本轮合计 | 100 | 50 | 50 | 20 | 120 |
'''
        cleaned, media = clean_result(text)
        self.assertIn("| 校验 | 通过 |", cleaned)
        self.assertIn("已落盘快照，这是代码里的原文", cleaned)
        self.assertIn(':codex-annotation{index="1"}', cleaned)
        self.assertNotIn('id="abc"', cleaned)
        self.assertNotIn("本轮合计", cleaned)
        self.assertEqual(media, [])

    def test_code_comment_keeps_actionable_feedback(self):
        text = '::code-comment{title="[P2] 边界错误" body="长度为 0 时应直接返回。" file="/project/a.py" start="12"}'
        cleaned, _ = clean_result(text)
        self.assertIn("边界错误", cleaned)
        self.assertIn("长度为 0 时应直接返回。", cleaned)
        self.assertIn("/project/a.py:12", cleaned)
        self.assertNotIn("::code-comment", cleaned)

    def test_web_links_preserved_local_code_links_become_readable_paths(self):
        source = Path.cwd() / 'a.py'
        text = '[源码](<{}:12>) 和 [文档](https://example.com/docs?a=1&b=2)'.format(source)
        cleaned, media = clean_result(text)
        self.assertIn('本机路径：`{}:12`'.format(source), cleaned)
        self.assertIn('[文档](https://example.com/docs?a=1&b=2)', cleaned)
        self.assertEqual(media, [])

    def test_long_code_blocks_are_balanced_after_splitting(self):
        text = '```python\n' + '\n'.join('print({})'.format(i) for i in range(40)) + '\n```'
        chunks = split_markdown(text, limit=100)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertTrue(chunk.startswith('```python\n'))
            self.assertTrue(chunk.endswith('\n```'))
        for i in range(40):
            self.assertEqual(sum(chunk.count('print({})'.format(i)) for chunk in chunks), 1)

    def test_long_tables_repeat_headers_in_each_part(self):
        text = '| 项目 | 结果 |\n| --- | --- |\n' + '\n'.join('| {} | 通过 |'.format(i) for i in range(30))
        chunks = split_markdown(text, limit=100)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertTrue(chunk.startswith('| 项目 | 结果 |\n| --- | --- |'))

    def test_local_images_and_result_files_are_snapshotted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            image = root / 'test image.png'
            image.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jq1kAAAAASUVORK5CYII='))
            report = root / 'report.csv'
            report.write_text('项目,状态\n检查,通过\n', encoding='utf-8')
            event = {'key':'media-test','title':'图文结果','cwd':str(root),
                     'result':'![结果图](<{}>)\n\n[数据附件]({})'.format(image,report)}
            parts = prepare_parts(event,root)
            self.assertEqual([p['kind'] for p in parts], ['post','image','file'])
            self.assertEqual(parts[0]['content']['zh_cn']['title'],'Codex 本轮结果 · 图文结果')
            for part in parts[1:]:
                self.assertTrue(Path(part['source']).is_file())
                self.assertNotEqual(Path(part['source']).parent,root)
            self.assertTrue(image.exists())
            notify.cleanup_media(event,root)
            self.assertTrue(image.exists())
            self.assertFalse(Path(parts[1]['source']).exists())

    def test_missing_media_is_reported_without_blocking_text_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            event={'key':'missing','result':'![结果图](<{}>)'.format(Path(temporary) / 'missing.png')}
            parts=prepare_parts(event,Path(temporary))
            self.assertEqual(len(parts),1)
            self.assertIn('附件未找到',json.dumps(parts,ensure_ascii=False))

    def test_inaccessible_attachment_does_not_block_text_or_other_media(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            blocked = root / "blocked.csv"
            blocked.write_text("private", encoding="utf-8")
            readable = root / "readable.csv"
            readable.write_text("ok", encoding="utf-8")
            event = {"key":"permissions", "result":"正文必须发送\n\n[受限附件](<{}>)\n[可读附件](<{}>)".format(blocked, readable)}
            original = __import__("shutil").copyfile
            def copy(source, destination):
                if Path(source).resolve() == blocked.resolve():
                    raise PermissionError("system permission fixture")
                return original(source, destination)
            with mock.patch("format_result.shutil.copyfile", side_effect=copy):
                parts = prepare_parts(event, root)
            self.assertEqual([part["kind"] for part in parts], ["post", "file"])
            rendered = json.dumps(parts[0], ensure_ascii=False)
            self.assertIn("正文必须发送", rendered)
            self.assertIn("系统权限限制，未附上附件", rendered)
            self.assertEqual(Path(parts[1]["source"]).read_text(encoding="utf-8"), "ok")
            self.assertTrue(blocked.exists())

    def test_remote_svg_is_an_attachment_instead_of_an_unsupported_image_upload(self):
        cleaned, media = clean_result('![架构图](https://example.com/architecture.svg)')
        self.assertEqual(media[0]['kind'],'file')
        self.assertIn('原图链接',cleaned)

    def test_sender_uses_native_post_json_and_relative_image_path(self):
        settings={'lark_cli':'/test/lark-cli','recipient_id':'ou_test'}
        response=mock.Mock(returncode=0,stdout='{"ok":true,"data":{"message_id":"om_test"}}',stderr='')
        with mock.patch.object(notify.subprocess,'run',return_value=response) as run:
            post={'kind':'post','content':{'zh_cn':{'title':'结果','content':[[{'tag':'md','text':'**通过**'}]]}}}
            notify.send_message(settings,post,'post-test')
            args,kwargs=run.call_args
            self.assertIn('--content',args[0])
            self.assertIn('post',args[0])
            self.assertEqual(json.loads(kwargs['input']),post['content'])
            notify.send_message(settings,{'kind':'image','source':'/tmp/results/image.png'},'image-test')
            args,kwargs=run.call_args
            self.assertEqual(args[0][-1],'image.png')
            self.assertEqual(kwargs['cwd'],str(Path('/tmp/results').resolve()))


if __name__ == "__main__":
    unittest.main()
