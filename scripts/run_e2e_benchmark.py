"""Run the offline SDK in a private working directory and validate its output."""
import argparse
import datetime
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
# Accommodate the last 25 Hz frame and AAC padding when comparing durations.
DURATION_TOLERANCE_S = 0.125


def arguments():
    build = Path(os.environ.get("BUILD_DIR", ROOT / ".docker-build"))
    parser = argparse.ArgumentParser(
        prog="run_e2e_benchmark.sh",
        description=__doc__,
        epilog="Overrides: BUILD_DIR (.docker-build), APP (BUILD_DIR/bin/digital_human_app), "
               "TIMEOUT_S (app only, default 240), SAMPLE_MS (RSS interval, default 100).")
    for key, default in (("face", ROOT / "face.jpg"),
                         ("audio", ROOT / "test_audio_30s_sync.wav"),
                         ("models", ROOT / "models"),
                         ("output_dir", build / "e2e-benchmark")):
        parser.add_argument(key, nargs="?", type=Path, default=default)
    opts = parser.parse_args()
    opts.app = Path(os.environ.get("APP", build / "bin/digital_human_app")).resolve()
    for name in ("face", "audio", "models", "output_dir"):
        setattr(opts, name, getattr(opts, name).resolve())
    for path in (opts.app, opts.face, opts.audio):
        if not path.is_file():
            parser.error(f"benchmark_error=missing_input path={path}")
    if not opts.models.is_dir():
        parser.error(f"benchmark_error=missing_input path={opts.models}")
    if not os.access(opts.app, os.X_OK):
        parser.error(f"benchmark_error=app_not_executable path={opts.app}")
    if not shutil.which("ffprobe"):
        parser.error("benchmark_error=ffprobe_not_found")
    for name, default in (("TIMEOUT_S", "240"), ("SAMPLE_MS", "100")):
        try:
            value = float(os.environ.get(name, default))
        except ValueError:
            parser.error(f"{name} must be numeric")
        if not math.isfinite(value) or value <= 0:
            parser.error(f"{name} must be finite and positive")
        setattr(opts, name.lower(), value)
    return opts


def rss_kb(pid):
    """Sample the Linux process and descendants. Shared pages can be counted twice."""
    # /proc/<pid>/task/<tid>/children requires CONFIG_CHECKPOINT_RESTORE.
    # Derive parentage from procfs stat instead, including grandchildren.
    children = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_bytes().rsplit(b")", 1)[1].split()
            children.setdefault(int(fields[1]), []).append(int(stat.parent.name))
        except (OSError, IndexError, ValueError):
            continue  # A process can disappear during enumeration.
    pending = [pid]
    samples = {}
    visited = set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        pending.extend(children.get(current, ()))
        try:
            with open(f"/proc/{current}/status", "rb") as status:
                for line in status:
                    if line.startswith(b"VmRSS:"):
                        samples[current] = int(line.split()[1])
                        break
        except OSError:
            continue
    app = samples.get(pid)
    return (app, sum(samples.values())) if app is not None else (None, None)


def stop_group(proc):
    # Keep the group leader unreaped until both signals have been sent.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        time.sleep(0.2)
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def run_app(opts, result):
    argv = [opts.app, opts.face, opts.audio, result["output"], opts.models]
    with tempfile.TemporaryDirectory(dir=opts.output_dir) as cwd, \
            open(result["log"], "wb") as log, open(result["rss_log"], "w") as rss:
        start = time.monotonic()
        # The C++ CLI also creates temporary video files via temp_directory_path().
        proc = subprocess.Popen(argv, cwd=cwd, env=dict(os.environ, TMPDIR=cwd),
                                stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while proc.poll() is None:
                app, tree = rss_kb(proc.pid)
                if app is not None:
                    result["rss_samples"] += 1
                    rss.write(f"{time.time_ns()} {app} {tree}\n")
                    for key, value in (("peak_app_rss_kb", app), ("peak_process_tree_rss_kb", tree)):
                        result[key] = max(result[key] or 0, value)
                remaining = opts.timeout_s - (time.monotonic() - start)
                if remaining <= 0:
                    result["timed_out"] = 1
                    break
                try:
                    proc.wait(timeout=min(remaining, opts.sample_ms / 1000))
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if proc.returncode is None:
                stop_group(proc)
        result["exit_code"] = proc.returncode if proc.returncode >= 0 else 128 - proc.returncode
        result["wall_time_ms"] = round((time.monotonic() - start) * 1000, 3)


def parse_log(result):
    # Universal newlines also split the CLI's carriage-return progress reports.
    with open(result["log"], encoding="utf-8", errors="replace") as log:
        for line in log:
            counts = re.fullmatch(r"\[Pipeline\] submitted=(\d+) inferred=(\d+)", line.strip())
            if counts:
                result["submitted"], result["inferred"] = map(int, counts.groups())
            progress = re.search(r"推理中:\s*(\d+)\s*\|\s*渲染中:\s*(\d+)", line)
            if progress:
                for key, value in zip(("max_task_queue", "max_render_queue"), progress.groups()):
                    result[key] = max(result[key] or 0, int(value))
            for key, label in (("decode_ms", "音频解析"),
                               ("first_frame_ms", "First frame latency"),
                               ("pipeline_ms", "全链路推理与渲染"),
                               ("ffmpeg_merge_ms", "FFmpeg 音视频合并")):
                if label in line:
                    match = re.search(label + r"[^:]*:\s*(\d+(?:\.\d+)?) ms", line)
                    if match:
                        value = float(match.group(1))
                        if math.isfinite(value):
                            result[key] = value


def probe(path, count_frames=False):
    cmd = ["ffprobe", "-v", "error", "-of", "json", "-show_entries",
           "stream=codec_type,duration,nb_read_frames:format=format_name,duration"]
    if count_frames:
        cmd.append("-count_frames")
    proc = subprocess.run(cmd + [path], capture_output=True, timeout=60)
    if proc.returncode or proc.stderr:
        raise ValueError(f"ffprobe_failed: {proc.stderr.decode(errors='replace')[:300]}")
    return json.loads(proc.stdout)


def duration(info):
    seconds = float(info.get("duration", 0))
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("invalid_duration")
    return seconds


def validate(opts, result):
    if result["timed_out"]:
        raise ValueError("timeout")
    if result["exit_code"]:
        raise ValueError("app_failed")
    output = Path(result["output"])
    if output.is_symlink() or not output.is_file() or not output.stat().st_size:
        raise ValueError("missing_or_empty_output")
    if not result["submitted"] or result["inferred"] != result["submitted"]:
        raise ValueError("missing_or_incomplete_inference")
    media = probe(output, count_frames=True)
    if "mp4" not in media["format"]["format_name"].split(","):
        raise ValueError("unexpected_container")
    streams = {stream["codec_type"]: stream for stream in media["streams"]}
    if not {"audio", "video"} <= streams.keys():
        raise ValueError("missing_av_stream")
    for kind in ("audio", "video"):
        if int(streams[kind].get("nb_read_frames", 0)) <= 0:
            raise ValueError(f"no_decoded_{kind}")
    result["video_frames"] = int(streams["video"]["nb_read_frames"])
    if result["video_frames"] != result["submitted"]:
        raise ValueError("video_frame_count_mismatch")
    source = probe(opts.audio)
    track = next((s for s in source["streams"] if s["codec_type"] == "audio"), None)
    if track is None:
        raise ValueError("no_source_audio")
    result["source_duration_s"] = duration(track if track.get("duration") else source["format"])
    result["duration_s"] = duration(media["format"])
    for info in (media["format"], streams["audio"], streams["video"]):
        if abs(duration(info) - result["source_duration_s"]) > DURATION_TOLERANCE_S:
            raise ValueError("duration_mismatch")


def main():
    opts = arguments()
    opts.output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id = f"{stamp}_{uuid.uuid4().hex}"
    report = opts.output_dir / f"result_{run_id}.json"
    result = dict.fromkeys((
        "wall_time_ms", "decode_ms", "first_frame_ms", "pipeline_ms", "ffmpeg_merge_ms", "exit_code",
        "peak_app_rss_kb", "peak_process_tree_rss_kb", "max_task_queue", "max_render_queue",
        "submitted", "inferred", "video_frames", "source_duration_s", "duration_s", "error"))
    result.update(timestamp_utc=stamp, app=str(opts.app), app_override="APP" in os.environ,
                  face=str(opts.face), audio=str(opts.audio), models=str(opts.models),
                  output=str(opts.output_dir / f"output_{run_id}.mp4"),
                  log=str(opts.output_dir / f"run_{run_id}.log"),
                  rss_log=str(opts.output_dir / f"rss_{run_id}.log"),
                  timed_out=0, rss_samples=0, validated=False)
    try:
        run_app(opts, result)
        parse_log(result)
        validate(opts, result)
        result["validated"] = True
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        result["error"] = str(exc)
    payload = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    report.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    if not result["validated"]:
        print(f"benchmark_error={result['error']} result={report}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
