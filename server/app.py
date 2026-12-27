from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from server.remote_tasks import createRemoteRouter
from server.auth import requireWorker

from server.auth import requireClient

ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = Path(os.getenv("DH_SERVER_STATE_DIR", ROOT / ".server-state"))
BUILD_DIR = Path(os.getenv("DH_BUILD_DIR", ROOT / ".docker-build"))
APP_BINARY = Path(os.getenv("DH_APP_BINARY", BUILD_DIR / "bin" / "digital_human_app"))
MODELS_DIR = Path(os.getenv("DH_MODELS_DIR", ROOT / "models"))
TASK_TIMEOUT_S = int(os.getenv("DH_TASK_TIMEOUT_S", "300"))


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TaskRequest(BaseModel):
    sample_id: str = Field(default="default", min_length=1)


class TaskQueueFull(RuntimeError):
    pass


class TaskStore:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.tasks: dict[str, dict[str, Any]] = {}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict) or any(
                        not isinstance(task, dict) or any(
                            not isinstance(task.get(field), str) or not task[field]
                            for field in ("task_id", "sample_id", "status", "created_at")) or
                        task["task_id"] != task_id or
                        task["status"] not in {"queued", "running", "completed", "failed"} or
                        (task["status"] == "completed" and
                         (not isinstance(task.get("output"), str) or not task["output"]))
                        for task_id, task in loaded.items()):
                    raise ValueError("invalid task records")
                self.tasks = loaded
            except (OSError, ValueError):
                raise RuntimeError("task state could not be loaded; original file preserved") from None
        for task in self.tasks.values():
            if task.get("status") in {"queued", "running"}:
                task["status"] = "failed"
                task["error"] = "service restarted before task completion"
                task["finished_at"] = now()
        self._save()

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.tasks, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def create(self, sample_id: str = "default") -> dict[str, Any]:
        with self.lock:
            if sum(task.get("status") in {"queued", "running"}
                   for task in self.tasks.values()) >= 4:
                raise TaskQueueFull("CPU task queue is full")
            task_id = uuid.uuid4().hex
            task = {"task_id": task_id, "sample_id": sample_id,
                    "status": "queued", "created_at": now()}
            self.tasks[task_id] = task
            self._save()
            return dict(task)

    def update(self, task_id: str, **values: Any) -> dict[str, Any]:
        with self.lock:
            self.tasks[task_id].update(values)
            self._save()
            return dict(self.tasks[task_id])

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self.lock:
            task = self.tasks.get(task_id)
            return dict(task) if task else None


store = TaskStore(STATE_DIR / "tasks.json")
executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="digital-human-task")
app = FastAPI(title="Digital Human SDK Task Service", version="0.1.0",
              docs_url=None, redoc_url=None, openapi_url=None)


def samples() -> dict[str, dict[str, str]]:
    return {
        "default": {
            "face": str(ROOT / "face.jpg"),
            "audio": str(ROOT / "test_audio_30s_sync.wav"),
            "models": str(MODELS_DIR),
        }
    }


def resourceChecks(sample: dict[str, str]) -> dict[str, bool]:
    model_dir = Path(sample["models"])
    return {
        "renderer": APP_BINARY.is_file() and os.access(APP_BINARY, os.X_OK),
        "face": Path(sample["face"]).is_file(),
        "audio": Path(sample["audio"]).is_file(),
        "wav2lip_param": (model_dir / "wav2lip.ncnn.param").is_file(),
        "wav2lip_bin": (model_dir / "wav2lip.ncnn.bin").is_file(),
        "landmarks": (model_dir / "shape_predictor_68_face_landmarks.dat").is_file(),
    }


def publicMetrics(metrics: dict[str, Any]) -> dict[str, Any]:
    return {key: publicMetrics(value) if isinstance(value, dict) else value
            for key, value in metrics.items()
            if re.fullmatch(r"[a-zA-Z0-9_]+", key) and isinstance(value, (int, float, dict))}


def publicTask(task: dict[str, Any]) -> dict[str, Any]:
    fields = ("task_id", "sample_id", "status", "created_at", "started_at",
              "finished_at", "return_code")
    result = {key: task[key] for key in fields if key in task}
    if "metrics" in task:
        result["metrics"] = publicMetrics(task["metrics"])
    if "error" in task:
        public_errors = {"unknown sample", "task timeout", "renderer exited unsuccessfully",
                         "service restarted before task completion", "task dispatch failed"}
        result["error"] = task["error"] if task["error"] in public_errors else "task failed"
    return result


def run_task(task_id: str, sample_id: str) -> None:
    sample = samples().get(sample_id)
    if sample is None:
        store.update(task_id, status="failed", error="unknown sample", finished_at=now())
        return
    output_dir = STATE_DIR / task_id
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / "result.mp4"
    log_path = output_dir / "worker.log"
    store.update(task_id, status="running", started_at=now(), output=str(output), log=str(log_path))
    command = [str(APP_BINARY), sample["face"], sample["audio"], str(output), sample["models"]]
    try:
        env = os.environ.copy()
        env["DLIB_LANDMARK_MODEL"] = str(Path(sample["models"]) / "shape_predictor_68_face_landmarks.dat")
        existing_ld = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = ":".join(
            value for value in (
                str(BUILD_DIR / "lib"),
                "/usr/local/lib",
                "/usr/lib/x86_64-linux-gnu",
                existing_ld,
            ) if value
        )
        with subprocess.Popen(command, cwd=output_dir, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True) as process:
            try:
                stdout, stderr = process.communicate(timeout=TASK_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                stdout, stderr = process.communicate()
                log_path.write_text(stdout + "\n" + stderr)
                store.update(task_id, status="failed", finished_at=now(), error="task timeout")
                return
        log_path.write_text(stdout + "\n" + stderr)
        metrics = extract_metrics(stdout + "\n" + stderr)
        if process.returncode == 0 and output.exists() and output.stat().st_size > 0:
            store.update(task_id, status="completed", finished_at=now(), metrics=metrics)
        else:
            store.update(task_id, status="failed", finished_at=now(), return_code=process.returncode,
                         error="renderer exited unsuccessfully", metrics=metrics)
    except OSError as exc:
        store.update(task_id, status="failed", finished_at=now(), error=str(exc))


def extract_metrics(log: str) -> dict[str, Any]:
    patterns = {
        "first_frame_ms": r"First frame latency:\s*([0-9.]+) ms",
        "pipeline_ms": r"全链路推理与渲染.*?耗时:\s*([0-9.]+) ms",
        "ffmpeg_merge_ms": r"FFmpeg 音视频合并.*?耗时:\s*([0-9.]+) ms",
    }
    result: dict[str, Any] = {}
    for key, pattern in patterns.items():
        match = re.findall(pattern, log)
        if match:
            result[key] = float(match[-1])
    stage = re.findall(r"\[PerformanceMetrics\] stages=(\{.*\})", log)
    if stage:
        try:
            result["stages"] = json.loads(stage[-1])
        except json.JSONDecodeError:
            pass
    return result


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok"}


@app.get("/api/ready", dependencies=[Depends(requireClient)])
def ready() -> JSONResponse:
    checks = resourceChecks(samples()["default"])
    available = all(checks.values())
    return JSONResponse({"ready": available, "checks": checks}, status_code=200 if available else 503)


@app.get("/api/samples", dependencies=[Depends(requireClient)])
def list_samples() -> list[dict[str, Any]]:
    result = []
    for sample_id, value in samples().items():
        result.append({"sample_id": sample_id,
                       "available": all(resourceChecks(value).values())})
    return result


@app.post("/api/tasks", status_code=202, dependencies=[Depends(requireClient)])
def submit_task(request: TaskRequest) -> dict[str, Any]:
    sample = samples().get(request.sample_id)
    if sample is None:
        raise HTTPException(status_code=400, detail="unknown sample_id")
    if not all(resourceChecks(sample).values()):
        raise HTTPException(status_code=503, detail="renderer resources unavailable")
    try:
        task = store.create(request.sample_id)
    except TaskQueueFull:
        raise HTTPException(status_code=429, detail="CPU task queue is full") from None
    try:
        executor.submit(run_task, task["task_id"], request.sample_id)
    except Exception:
        store.update(task["task_id"], status="failed", error="task dispatch failed", finished_at=now())
        raise HTTPException(status_code=503, detail="task dispatch unavailable") from None
    return publicTask(task)


@app.get("/api/tasks/{task_id}", dependencies=[Depends(requireClient)])
def task_status(task_id: str) -> dict[str, Any]:
    task = store.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return publicTask(task)


@app.get("/api/tasks/{task_id}/result", dependencies=[Depends(requireClient)])
def task_result(task_id: str) -> FileResponse:
    task = store.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    if task.get("status") != "completed":
        raise HTTPException(status_code=409, detail=f"task status is {task.get('status')}")
    output = Path(task["output"])
    if not output.exists():
        raise HTTPException(status_code=410, detail="result file is missing")
    return FileResponse(output, media_type="video/mp4", filename=f"{task_id}.mp4")


@app.get("/api/tasks/{task_id}/metrics", dependencies=[Depends(requireClient)])
def task_metrics(task_id: str) -> dict[str, Any]:
    task = store.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return {"task_id": task_id, "status": task.get("status"),
            "metrics": publicMetrics(task.get("metrics", {}))}


app.include_router(createRemoteRouter(STATE_DIR, samples, requireClient, requireWorker))
