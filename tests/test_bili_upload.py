import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from screator import bili_upload, events


class UploadArgumentTests(unittest.TestCase):
    def test_free_form_metadata_is_accepted_by_biliup_parser(self):
        root = Path(__file__).resolve().parents[1]
        try:
            executable = bili_upload.find_biliup(
                SimpleNamespace(biliup_bin=None, root=root, bin_dir=root / "bin")
            )
        except bili_upload.AppError:
            self.skipTest("Local biliup executable is required for parser regression")

        def parse_only(cmd, **kwargs):
            # --help parses the real upload arguments and exits before login,
            # file reads or network activity. Never submit the test fixtures.
            result = subprocess.run(
                [*cmd, "--help"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Usage:", result.stdout)
            return result.returncode, result.stdout

        with tempfile.TemporaryDirectory() as folder:
            temp = Path(folder)
            video, cover, cookies = (temp / name for name in ("video.mp4", "cover.jpg", "cookies.json"))
            for file in (video, cover, cookies):
                file.touch()
            settings = SimpleNamespace(
                biliup_bin=executable, bili_cookies=cookies,
                bili_line="tx", bili_tid=171, bili_tags="模型,汽车",
            )
            cases = [
                ("模型汽车", "---__--- 🔔订阅频道\n原链接：https://www.youtube.com/watch?v=example", "模型,汽车"),
                ("--help", '-简介含 "引号"、空格、$7,000 和 = 等号', "--version"),
                ("普通标题", "", "模型"),
            ]
            with patch.object(bili_upload, "_run_logged", side_effect=parse_only):
                for title, description, tags in cases:
                    with self.subTest(title=title, description=description):
                        settings.bili_tags = tags
                        bili_upload.upload(settings, video, cover, title, description, "https://example.com")

    def test_upload_monitor_smooths_bursts_and_clears_stale_speed(self):
        report = Mock()
        stop = Mock(is_set=lambda: False)
        stop.wait.side_effect = [False] * 7 + [True]
        with patch.object(bili_upload, "_process_upload_bytes", side_effect=[100, 1100, 1100, 3100, 3100, 3100, 3100, 3100]), \
             patch.object(bili_upload.time, "monotonic", side_effect=range(8)):
            bili_upload._monitor_upload(123, stop, report, 3000)
        samples = [call.kwargs for call in report.call_args_list]
        self.assertEqual([sample["percent"] for sample in samples], [100 / 3, 100 / 3, 99, 99, 99, 99])
        self.assertEqual([sample["speed"] for sample in samples], [1000, 500, 1000, 750, 500, None])
        self.assertTrue(all(sample["estimated"] for sample in samples))

    def test_macos_samples_only_the_upload_process_network_bytes(self):
        output = ",bytes_out,\nother.9123,999999,\nbiliup.123,1048576,\n"
        with patch.object(bili_upload.sys, "platform", "darwin"), \
             patch.object(bili_upload.subprocess, "run", return_value=SimpleNamespace(
                 returncode=0, stdout=output)) as run:
            self.assertEqual(bili_upload._process_upload_bytes(123), 1048576)
        self.assertEqual(run.call_args.args[0], [
            "/usr/bin/nettop", "-P", "-L", "1", "-n", "-x",
            "-J", "bytes_out", "-p", "123",
        ])
        self.assertEqual(run.call_args.kwargs["timeout"], 1)

    def test_macos_unavailable_network_sample_is_not_reported_as_zero(self):
        for output in (",bytes_out,\n", ",bytes_out,\nbiliup.123,invalid,\n",
                       ",bytes_in,\nbiliup.123,1024,\n"):
            with self.subTest(output=output), \
                 patch.object(bili_upload.sys, "platform", "darwin"), \
                 patch.object(bili_upload.subprocess, "run", return_value=SimpleNamespace(
                     returncode=0, stdout=output)):
                self.assertIsNone(bili_upload._process_upload_bytes(123))

    def test_macos_sampling_failure_does_not_interrupt_upload(self):
        for error in (OSError("unavailable"), subprocess.TimeoutExpired("nettop", 1)):
            with self.subTest(error=error), \
                 patch.object(bili_upload.sys, "platform", "darwin"), \
                 patch.object(bili_upload.subprocess, "run", side_effect=error):
                self.assertIsNone(bili_upload._process_upload_bytes(123))
        with patch.object(bili_upload.sys, "platform", "darwin"), \
             patch.object(bili_upload.subprocess, "run", return_value=SimpleNamespace(
                 returncode=70, stdout="")):
            self.assertIsNone(bili_upload._process_upload_bytes(123))

    def test_upload_monitor_recovers_after_missing_or_reset_counters(self):
        report, stop = Mock(), Mock(is_set=lambda: False)
        stop.wait.side_effect = [False] * 6 + [True]
        with patch.object(bili_upload, "_process_upload_bytes", side_effect=[
            None, 100, 1100, None, 5000, 100, 2100,
        ]), patch.object(bili_upload.time, "monotonic", side_effect=range(7)):
            bili_upload._monitor_upload(123, stop, report, 5000)
        self.assertEqual([call.kwargs["speed"] for call in report.call_args_list], [1000, None, 2000])
        self.assertEqual([call.kwargs["percent"] for call in report.call_args_list], [20, 20, 60])

    def test_uploader_log_switches_to_creation_after_media_completion(self):
        recorded = []
        with events.task_context("video-id", None, lambda _, data: recorded.append(data)):
            code, _ = bili_upload._run_logged(
                [sys.executable, "-c", "print('INFO biliup_cli::uploader: Upload completed: video.mp4')"],
                progress_total=1000,
            )
        self.assertEqual(code, 0)
        self.assertEqual([sample["stage"] for sample in recorded], ["uploading_media", "creating"])
        self.assertEqual(recorded[-1]["percent"], 100)

    def test_cancelling_after_stdout_receipt_keeps_bvid(self):
        cancel = threading.Event()
        receipt = 'ResponseData { code: 0, message: "0", data: Some(Object {"bvid": String("BV1234567890")}) }'
        original_info = bili_upload.logger.info

        def stop_after_reply(format_string, line):
            original_info(format_string, line)
            cancel.set()

        with events.task_context("video-id", cancel, lambda *_: None), \
             patch.object(bili_upload.logger, "info", side_effect=stop_after_reply):
            code, output = bili_upload._run_logged(
                [sys.executable, "-c", f"import time; print({receipt!r}, flush=True); time.sleep(60)"],
                progress_total=1000,
            )
        self.assertEqual(code, 0)
        self.assertEqual(bili_upload._parse_bv(output), "BV1234567890")

    def test_captured_progress_keeps_identity_in_monitor_thread(self):
        emitted = []
        with events.task_context("video-id", None, lambda event, payload: emitted.append((event, payload)),
                                 task_id="task-id", account_id="account-id", run_id="run-id"):
            report = events.capture_progress("uploading")
            thread = threading.Thread(target=lambda: report(speed=1024))
            thread.start()
            thread.join()
        self.assertEqual(emitted[0][0], "task.progress")
        self.assertEqual(emitted[0][1]["task_id"], "task-id")
        self.assertEqual(emitted[0][1]["stage"], "uploading")
        self.assertEqual(emitted[0][1]["speed"], 1024)


if __name__ == "__main__":
    unittest.main()
