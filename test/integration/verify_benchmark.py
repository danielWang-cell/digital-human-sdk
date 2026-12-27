"""Exercise the benchmark wrapper with synthetic media and a stub, without SDK models."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "run_e2e_benchmark.sh"

STUB = r'''#!/usr/bin/env python3
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

face, audio, output, models = map(Path, sys.argv[1:])
if not (face.is_file() and audio.is_file() and models.is_dir() and not output.exists()):
    sys.exit(77)
if Path.cwd().parent != output.parent or Path(os.environ["TMPDIR"]) != Path.cwd():
    sys.exit(78)
Path("job.tmp").touch()
case = os.environ["STUB_CASE"]
if case == "timeout":
    child = subprocess.Popen([sys.executable, "-c",
        "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(12)"])
    (models / "child.pid").write_text(str(child.pid))
    time.sleep(12)
if case == "failed":
    sys.exit(7)
if case == "missing":
    sys.exit(0)
if case == "empty":
    output.touch()
    sys.exit(0)
if case != "missing_counts":
    counts = {"zero": (0, 0), "partial": (25, 24), "wrong_frames": (24, 24)}
    submitted, inferred = counts.get(case, (25, 25))
    print(f"[Pipeline] submitted={submitted} inferred={inferred}")
if case == "success":
    print("[Timer] 音频解析 耗时: 15 ms")
    print("[Render] First frame latency: 12.5 ms")
    print("\r[Progress] 推理中:   7 | 渲染中: 1\r[Progress] 推理中: 2 | 渲染中: 4")
    print("[Timer] 全链路推理与渲染 耗时: 120 ms")
    print("[Timer] FFmpeg 音视频合并 耗时: 80 ms")
    time.sleep(0.05)
if case == "corrupt":
    output.write_bytes(b"broken")
else:
    shutil.copyfile(models / ("silent.mp4" if case == "no_audio" else "valid.mp4"), output)
'''


class BenchmarkContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        models = cls.root / "models"
        models.mkdir()
        (cls.root / 'face "A".jpg').touch()  # The stub only checks the path.
        app = cls.root / "fake app"
        app.write_text(STUB, encoding="utf-8")
        app.chmod(0o700)

        def generate(*args):
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args], cwd=cls.root,
                           check=True, timeout=5)

        for seconds in ("1", "2"):
            generate("-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", seconds,
                     "-c:a", "pcm_s16le", f"{seconds}.wav")
        generate("-f", "lavfi", "-i", "color=c=blue:s=64x64:r=25:d=1", "-i", "1.wav",
                 "-c:v", "mpeg4", "-threads", "1", "-c:a", "aac", "models/valid.mp4")
        generate("-i", "models/valid.mp4", "-an", "-c:v", "copy", "models/silent.mp4")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def invoke(self, case, error=None, audio="1.wav"):
        env = dict(os.environ, APP="./fake app", STUB_CASE=case, BUILD_DIR="build",
                   TIMEOUT_S="0.6" if case == "timeout" else "5", SAMPLE_MS="10")
        proc = subprocess.run(["bash", SCRIPT, 'face "A".jpg', audio, "models", "out dir"],
                              cwd=self.root, env=env, capture_output=True, timeout=8)
        self.assertEqual(proc.returncode, 1 if error else 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["validated"], not error)
        self.assertTrue(data["app_override"])
        if error:
            self.assertIn(error, data["error"])
        report = Path(data["log"].replace("/run_", "/result_")).with_suffix(".json")
        self.assertEqual(data, json.loads(report.read_bytes()))
        self.assertFalse(list(self.root.rglob("job.tmp")))
        return data

    def test_valid_synthetic_output(self):
        data = self.invoke("success")
        self.assertEqual(Path(data["face"]).name, 'face "A".jpg')
        self.assertEqual((data["max_task_queue"], data["max_render_queue"]), (7, 4))
        self.assertEqual((data["first_frame_ms"], data["pipeline_ms"], data["ffmpeg_merge_ms"]),
                         (12.5, 120, 80))
        self.assertEqual((data["submitted"], data["inferred"], data["video_frames"]), (25, 25, 25))
        self.assertAlmostEqual(data["duration_s"], 1.0, delta=0.125)
        self.assertEqual(data["decode_ms"], 15)
        self.assertGreater(data["rss_samples"], 0)
        self.assertGreater(data["peak_app_rss_kb"], 0)
        self.assertGreaterEqual(data["peak_process_tree_rss_kb"], data["peak_app_rss_kb"])
        again = self.invoke("no_progress")
        self.assertNotEqual(data["output"], again["output"])
        self.assertIsNone(again["max_task_queue"])
        self.assertIsNone(again["max_render_queue"])
        self.assertIsNone(again["first_frame_ms"])

    def test_invalid_output_or_status(self):
        for case, reason in (("failed", "app_failed"), ("missing", "missing_or_empty_output"),
                             ("empty", "missing_or_empty_output"), ("corrupt", "ffprobe_failed"),
                             ("no_audio", "missing_av_stream"), ("zero", "incomplete_inference"),
                             ("partial", "incomplete_inference"), ("missing_counts", "incomplete_inference"),
                             ("wrong_frames", "video_frame_count_mismatch")):
            with self.subTest(case=case):
                data = self.invoke(case, reason)
                self.assertEqual(data["exit_code"], 7 if case == "failed" else 0)
        self.invoke("short", "duration_mismatch", audio="2.wav")

    def test_timeout_stops_group(self):
        data = self.invoke("timeout", "timeout")
        self.assertEqual(data["timed_out"], 1)
        self.assertNotEqual(data["exit_code"], 0)
        self.assertGreater(data["peak_process_tree_rss_kb"], data["peak_app_rss_kb"])
        pid = (self.root / "models/child.pid").read_text()
        # A terminated child may remain a zombie until init reaps it.
        for _ in range(50):
            try:
                if (Path("/proc") / pid / "stat").read_text().split()[2] == "Z":
                    return
            except FileNotFoundError:
                return
            time.sleep(0.01)
        self.fail("the SIGTERM-resistant child is still running")


if __name__ == "__main__":
    unittest.main(verbosity=2)
