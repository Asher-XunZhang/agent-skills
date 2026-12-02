"""Real local media and platform-specific Markdown path regression checks."""
import base64
import os
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import format_result
from format_result import clean_result, cleanup_media, prepare_parts


class MediaPathsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="notify paths ")
        self.root = Path(self.temp.name).resolve()
        self.image = self.root / "中文 结果图.png"
        self.image.write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jq1kAAAAASUVORK5CYII="))
        self.report = self.root / "中文 报告.csv"
        self.report.write_text("检查,结果\n附件,通过\n", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def check_snapshot(self, image_target, report_target):
        event = {"key": "paths", "cwd": str(self.root), "title": "路径验证",
                 "result": "![图片](<{}>)\n[文件](<{}>)".format(image_target, report_target)}
        parts = prepare_parts(event, self.root)
        self.assertEqual([p["kind"] for p in parts], ["post", "image", "file"])
        self.assertEqual(Path(parts[1]["source"]).read_bytes(), self.image.read_bytes())
        self.assertEqual(Path(parts[2]["source"]).read_bytes(), self.report.read_bytes())
        cleanup_media(event, self.root)
        self.assertFalse(Path(parts[1]["source"]).exists())
        self.assertTrue(self.image.exists())

    def test_native_absolute_paths_snapshot_real_media(self):
        self.check_snapshot(str(self.image), str(self.report))

    def test_file_uri_and_percent_encoded_unicode_snapshot_real_media(self):
        self.check_snapshot(self.image.as_uri(), self.report.as_uri())

    def test_relative_paths_use_session_directory(self):
        self.check_snapshot(self.image.name, self.report.name)

    @unittest.skipUnless(os.name == "nt", "Windows drive paths")
    def test_windows_forward_slashes(self):
        self.check_snapshot(self.image.as_posix(), self.report.as_posix())

    @unittest.skipUnless(os.name == "nt", "Codex Windows /C:/ links")
    def test_windows_codex_slash_prefix(self):
        self.check_snapshot("/" + self.image.as_posix(), "/" + self.report.as_posix())

    def test_localhost_file_uri(self):
        self.check_snapshot(self.image.as_uri().replace("file:///", "file://localhost/"),
                            self.report.as_uri().replace("file:///", "file://localhost/"))

    @unittest.skipUnless(os.name == "nt", "Windows UNC share paths")
    def test_unc_share_authority_is_preserved_without_network_access(self):
        cases = [
            ("//server/share/中文 文件.pdf", "//server/share/中文 文件.pdf"),
            (r"\\server\share\中文 文件.pdf", "//server/share/中文 文件.pdf"),
            ("file://server/share/中文%20文件.pdf", "//server/share/中文 文件.pdf"),
            ("//localhost/share/file.pdf", "//localhost/share/file.pdf"),
        ]
        # resolve() may query a UNC server; this is only a parsing test.
        with mock.patch.object(Path, "resolve", lambda path: path):
            for target, expected in cases:
                with self.subTest(target=target):
                    _, media = clean_result("[文件](<{}>)".format(target))
                    self.assertEqual(len(media), 1)
                    self.assertEqual(media[0]["kind"], "file")
                    self.assertEqual(media[0]["source"], str(Path(expected)))

    def test_source_line_reference_is_not_an_attachment(self):
        for target in [str(self.report) + ":12", str(self.report) + ":12:3", "report.md:12", "code.py:12"]:
            with self.subTest(target=target):
                cleaned, media = clean_result("[源码](<{}>)".format(target), str(self.root))
                self.assertEqual(media, [])
                self.assertIn(target.rsplit(":", 1)[-1], cleaned)
                self.assertIn("本机路径", cleaned)

    def test_relative_source_reference_without_cwd_keeps_line_number(self):
        cleaned, media = clean_result("[源码](src/report.md:12)")
        self.assertEqual(media, [])
        self.assertIn("src/report.md:12", cleaned)

    def test_web_urls_are_unchanged_and_remote_images_are_kept(self):
        text = "[网站](https://example.com/report.pdf?q=1#part)"
        self.assertEqual(clean_result(text), (text, []))
        _, media = clean_result("![图](https://example.com/plot.png?q=1)")
        self.assertEqual(media[0]["source"], "https://example.com/plot.png?q=1")

    def test_custom_scheme_is_not_a_local_source_reference(self):
        cleaned, media = clean_result("[跳转](custom://source/file.py:12)", str(self.root))
        self.assertEqual(media, [])
        self.assertIn("custom://source/file.py:12", cleaned)
        self.assertNotIn("本机路径", cleaned)

    def test_long_unicode_code_fallback_is_utf8(self):
        result = "```text\n" + "中文🙂" * 4000 + "\n```"
        event = {"key": "long", "result": result}
        parts = prepare_parts(event, self.root)
        self.assertEqual([p["kind"] for p in parts], ["post", "file"])
        self.assertEqual(Path(parts[1]["source"]).read_bytes(), result.encode("utf-8"))
        cleanup_media(event, self.root)

    @unittest.skipIf(os.name == "nt", "Foreign Windows paths on POSIX")
    def test_foreign_windows_path_is_not_resolved_inside_posix_cwd(self):
        cleaned, media = clean_result("[附件](<C:/results/report.csv>)", str(self.root))
        self.assertEqual(media, [])
        self.assertIn("C:/results/report.csv", cleaned)


class DeliveredAttachmentsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="notify explicit attachments ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.report = self.root / "完整 报告.jsonl"
        self.report.write_text('{"result":"通过"}\n', encoding="utf-8")

    def parts(self, text):
        self.event = {"key":"explicit", "cwd":str(self.root), "result":text}
        return prepare_parts(self.event, self.root)

    def test_inline_absolute_path_and_relative_filename_are_attached_once(self):
        parts = self.parts("结果保存到 `{}`，也可打开[同一份报告](<{}>)。".format(self.report, self.report))
        self.assertEqual([p["kind"] for p in parts], ["post","file"])
        self.assertEqual(Path(parts[1]["source"]).read_bytes(), self.report.read_bytes())
        parts = self.parts("结果：`{}`".format(self.report.name))
        self.assertEqual([p["kind"] for p in parts], ["post","file"])

    def test_plain_absolute_path_and_file_uri_are_attached(self):
        simple = self.root / "report.csv"
        simple.write_text("value\n1\n", encoding="utf-8")
        for text in ["文件：{}。".format(simple), "结果：{}".format(simple.as_uri())]:
            with self.subTest(text=text):
                parts = self.parts(text)
                self.assertEqual([p["kind"] for p in parts], ["post","file"])
                self.assertEqual(Path(parts[1]["source"]).read_bytes(), simple.read_bytes())

    def test_explicit_link_with_unknown_extension_is_an_attachment(self):
        unknown = self.root / "result.custom"
        unknown.write_bytes(b"artifact")
        parts = self.parts("[结果](<{}>)".format(unknown))
        self.assertEqual([p["kind"] for p in parts], ["post","file"])
        self.assertEqual(Path(parts[1]["source"]).read_bytes(), b"artifact")

    def test_code_examples_source_locations_and_web_links_are_not_uploaded(self):
        text = "```sh\ncat {}\n```\n位置：`{}:12`\n[网站](https://example.com/report.csv)".format(self.report, self.report)
        parts = self.parts(text)
        self.assertEqual([p["kind"] for p in parts], ["post"])
        text = "\n".join(block.get("text", "") for row in parts[0]["content"]["zh_cn"]["content"] for block in row)
        self.assertIn("cat {}".format(self.report), text)
        self.assertIn("https://example.com/report.csv", str(parts[0]))

    def test_directory_link_becomes_zip_without_hidden_files_or_symlinks(self):
        folder = self.root / "交付资料"
        (folder / "子目录").mkdir(parents=True)
        (folder / "说明.md").write_text("说明", encoding="utf-8")
        (folder / "子目录/数据.csv").write_bytes(b"data")
        (folder / ".private").write_bytes(b"hidden")
        try:
            (folder / "external.csv").symlink_to(self.report)
            (folder / "循环").symlink_to(folder, target_is_directory=True)
        except OSError:
            pass
        parts = self.parts("[打开实验目录](<{}/>)".format(folder))
        self.assertEqual([p["kind"] for p in parts], ["post","file"])
        self.assertTrue(parts[1]["source"].endswith(".zip"))
        with zipfile.ZipFile(parts[1]["source"]) as archive:
            self.assertEqual(archive.read("交付资料/说明.md"), "说明".encode())
            self.assertEqual(archive.read("交付资料/子目录/数据.csv"), b"data")
            self.assertFalse(any(n.endswith((".private","external.csv")) for n in archive.namelist()))
        self.assertTrue((folder / "说明.md").exists())

    def test_application_hidden_and_repository_directories_are_not_auto_archived(self):
        for name in ["Python.app", ".private", "repository"]:
            folder = self.root / name
            folder.mkdir()
            (folder / "file.txt").write_text("not an output directory", encoding="utf-8")
            if name == "repository":
                (folder / ".git").mkdir()
            with self.subTest(name=name):
                parts = self.parts("[位置](<{}>)".format(folder))
                self.assertEqual([p["kind"] for p in parts], ["post"])
                self.assertEqual(self.event["attachment_issues"][0]["reason"], "directory_not_artifact")

    def test_empty_directory_is_a_valid_zip(self):
        folder = self.root / "empty"
        folder.mkdir()
        parts = self.parts("[目录](<{}>)".format(folder))
        with zipfile.ZipFile(parts[1]["source"]) as archive:
            self.assertEqual(archive.namelist(), ["empty/"])

    def test_directory_limit_keeps_other_files_and_reports_omission(self):
        folder = self.root / "too-large"
        folder.mkdir()
        (folder / "data.txt").write_text("too much", encoding="utf-8")
        with mock.patch.object(format_result, "MAX_DIRECTORY_BYTES", 1):
            parts = self.parts("[目录](<{}>)，另附[报告](<{}>)".format(folder, self.report))
        self.assertEqual([p["kind"] for p in parts], ["post","file"])
        self.assertIn("目录未附上", str(parts[0]))
        self.assertEqual(self.event["attachment_issues"][0]["reason"], "directory_limit")
        self.assertEqual(Path(parts[1]["source"]).read_bytes(), self.report.read_bytes())

    def test_missing_and_denied_attachments_are_recorded_for_diagnostics(self):
        with mock.patch("format_result.shutil.copyfile", side_effect=PermissionError("permission fixture")):
            parts = self.parts("[报告](<{}>)".format(self.report))
        self.assertEqual([p["kind"] for p in parts], ["post"])
        self.assertEqual(self.event["attachment_issues"], [{"source":str(self.report), "reason":"permission_denied"}])
        parts = self.parts("[不存在](<{}>)".format(self.root / "missing.csv"))
        self.assertEqual(self.event["attachment_issues"][0]["reason"], "not_found")


if __name__ == "__main__":
    unittest.main()
