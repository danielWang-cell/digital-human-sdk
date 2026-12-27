"""Durable GPU queue; inference runs only on an authenticated remote worker."""

import hashlib
import hmac
import json
import logging
import math
import re
import sqlite3
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Callable


LEASE_SECONDS = 120
MAX_ATTEMPTS = 3
MAX_QUEUE_SIZE = 1000
MAX_RESULT_BYTES = 128 * 1024 * 1024
PROBE_TIMEOUT_SECONDS = 15


class TaskError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def publicTask(row):
    fields = ("task_id", "sample_id", "status", "created_at", "updated_at",
              "finished_at", "attempts", "lease_expires_at", "error",
              "result_size", "result_sha256")
    return {key: row[key] for key in fields if row[key] is not None}


class RemoteTaskStore:
    def __init__(self, state_dir: Path):
        self.root = Path(state_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "gpu-tasks.sqlite3"
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY, sample_id TEXT NOT NULL,
                status TEXT NOT NULL, created_at REAL NOT NULL,
                updated_at REAL NOT NULL, finished_at REAL,
                attempts INTEGER NOT NULL DEFAULT 0, worker_id TEXT,
                lease_token TEXT, lease_expires_at REAL, error TEXT,
                result_path TEXT, result_size INTEGER, result_sha256 TEXT
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS task_queue ON tasks(status, created_at)")

    @contextmanager
    def transaction(self, cleanup_paths=None):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
        if cleanup_paths:
            self.removeUploads(cleanup_paths)

    def expireTasks(self, db, now, cleanup_paths):
        rows = db.execute("""SELECT result_path FROM tasks WHERE status = 'running'
                             AND lease_expires_at <= ? AND result_path IS NOT NULL""", (now,))
        cleanup_paths.extend(self.root / row["result_path"] for row in rows)
        db.execute("""UPDATE tasks SET status = 'failed', error = 'lease attempts exhausted',
                      updated_at = ?, finished_at = ?, lease_expires_at = NULL,
                      result_path = NULL, result_size = NULL, result_sha256 = NULL
                      WHERE status = 'running' AND lease_expires_at <= ? AND attempts >= ?""",
                   (now, now, now, MAX_ATTEMPTS))
        db.execute("""UPDATE tasks SET status = 'queued', updated_at = ?, worker_id = NULL,
                      lease_token = NULL, lease_expires_at = NULL,
                      result_path = NULL, result_size = NULL, result_sha256 = NULL
                      WHERE status = 'running' AND lease_expires_at <= ? AND attempts < ?""",
                   (now, now, MAX_ATTEMPTS))

    def readTask(self, db, task_id):
        row = db.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise TaskError(404, "task not found")
        return row

    def requireLease(self, db, task_id, worker_id, lease_token, allow_completed=False):
        row = self.readTask(db, task_id)
        if (row["worker_id"] != worker_id or row["lease_token"] is None or not lease_token.isascii() or
                not hmac.compare_digest(row["lease_token"], lease_token)):
            raise TaskError(409, "lease owner or token mismatch")
        if allow_completed and row["status"] == "completed":
            return row
        if row["status"] != "running" or row["lease_expires_at"] <= time.time():
            raise TaskError(409, "lease is not active")
        return row

    def createTask(self, sample_id):
        cleanup_paths = []
        with self.transaction(cleanup_paths) as db:
            now = time.time()
            self.expireTasks(db, now, cleanup_paths)
            count = db.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('queued', 'running')").fetchone()[0]
            if count >= MAX_QUEUE_SIZE:
                raise TaskError(429, "GPU task queue is full")
            task_id = uuid.uuid4().hex
            db.execute("""INSERT INTO tasks(task_id, sample_id, status, created_at, updated_at)
                          VALUES (?, ?, 'queued', ?, ?)""", (task_id, sample_id, now, now))
            return publicTask(self.readTask(db, task_id))

    def getTask(self, task_id):
        cleanup_paths = []
        with self.transaction(cleanup_paths) as db:
            self.expireTasks(db, time.time(), cleanup_paths)
            return publicTask(self.readTask(db, task_id))

    def claimTask(self, worker_id):
        cleanup_paths = []
        with self.transaction(cleanup_paths) as db:
            now = time.time()
            self.expireTasks(db, now, cleanup_paths)
            row = db.execute("""SELECT task_id FROM tasks WHERE status = 'queued'
                                ORDER BY created_at, task_id LIMIT 1""").fetchone()
            if row is None:
                return None
            task_id, lease_token = row["task_id"], uuid.uuid4().hex + uuid.uuid4().hex
            db.execute("""UPDATE tasks SET status = 'running', attempts = attempts + 1,
                          worker_id = ?, lease_token = ?, lease_expires_at = ?, updated_at = ?
                          WHERE task_id = ?""", (worker_id, lease_token, now + LEASE_SECONDS, now, task_id))
            task = publicTask(self.readTask(db, task_id))
            return {**task, "worker_id": worker_id, "lease_token": lease_token}

    def heartbeatTask(self, task_id, worker_id, lease_token):
        with self.transaction() as db:
            self.requireLease(db, task_id, worker_id, lease_token)
            now = time.time()
            db.execute("UPDATE tasks SET lease_expires_at = ?, updated_at = ? WHERE task_id = ?",
                       (now + LEASE_SECONDS, now, task_id))
            return publicTask(self.readTask(db, task_id))

    def leasedTask(self, task_id, worker_id, lease_token):
        with self.transaction() as db:
            return publicTask(self.requireLease(db, task_id, worker_id, lease_token))

    def newUploadPath(self, task_id, worker_id, lease_token):
        with self.transaction() as db:
            row = self.requireLease(db, task_id, worker_id, lease_token)
            directory = self.root / "gpu-results" / row["task_id"] / row["lease_token"]
            directory.mkdir(parents=True, exist_ok=True)
            return directory / (uuid.uuid4().hex + ".part")

    def acceptUpload(self, task_id, worker_id, lease_token, path, sha256, size):
        cleanup_paths = []
        with self.transaction(cleanup_paths) as db:
            row = self.requireLease(db, task_id, worker_id, lease_token)
            if row["result_path"]:
                cleanup_paths.append(self.root / row["result_path"])
            destination = path.with_suffix(".mp4")
            path.replace(destination)
            db.execute("""UPDATE tasks SET result_path = ?, result_size = ?, result_sha256 = ?,
                          updated_at = ? WHERE task_id = ?""",
                       (str(destination.relative_to(self.root)), size, sha256, time.time(), task_id))
            result = publicTask(self.readTask(db, task_id))
        return result

    def completeTask(self, task_id, worker_id, lease_token):
        with self.transaction() as db:
            row = self.requireLease(db, task_id, worker_id, lease_token, allow_completed=True)
            if row["status"] == "completed":
                return publicTask(row)
            if not row["result_path"]:
                raise TaskError(409, "upload a validated result before completing the task")
            path = self.root / row["result_path"]
            if not path.is_file() or path.stat().st_size != row["result_size"]:
                raise TaskError(409, "validated result is missing or changed")
            now = time.time()
            db.execute("UPDATE tasks SET status = 'completed', finished_at = ?, updated_at = ? WHERE task_id = ?",
                       (now, now, task_id))
            return publicTask(self.readTask(db, task_id))

    def failTask(self, task_id, worker_id, lease_token, error):
        cleanup_paths = []
        with self.transaction(cleanup_paths) as db:
            row = self.requireLease(db, task_id, worker_id, lease_token)
            if row["result_path"]:
                cleanup_paths.append(self.root / row["result_path"])
            now = time.time()
            db.execute("""UPDATE tasks SET status = 'failed', error = ?, finished_at = ?, updated_at = ?,
                          result_path = NULL, result_size = NULL, result_sha256 = NULL WHERE task_id = ?""",
                       (error.replace(lease_token, "[redacted]"), now, now, task_id))
            return publicTask(self.readTask(db, task_id))

    def removeUploads(self, paths):
        removed = 0
        results_dir = self.root.resolve() / "gpu-results"
        for path in set(paths):
            try:
                # Never follow a path out of the managed results directory.
                relative = path.resolve().relative_to(results_dir)
                if len(relative.parts) != 3 or path.suffix not in (".part", ".mp4"):
                    continue
                path.unlink()
                removed += 1
            except (ValueError, FileNotFoundError):
                continue
            except OSError:
                logging.getLogger(__name__).warning("GPU upload cleanup deferred; retry cleanupUploads()")
        return removed

    def cleanupUploads(self):
        """Explicit maintenance: preserve live lease directories and completed results."""
        cleanup_paths = []
        with self.transaction() as db:
            self.expireTasks(db, time.time(), cleanup_paths)
            rows = db.execute("SELECT task_id, status, lease_token, result_path FROM tasks").fetchall()
            live_leases = {(row["task_id"], row["lease_token"]) for row in rows if row["status"] == "running"}
            completed = {self.root / row["result_path"] for row in rows
                         if row["status"] == "completed" and row["result_path"]}
            for path in (self.root / "gpu-results").glob("*/*/*"):
                lease = (path.parent.parent.name, path.parent.name)
                if (lease not in live_leases and path not in completed and
                        re.fullmatch(r"[0-9a-f]{32}\.(part|mp4)", path.name)):
                    cleanup_paths.append(path)
        # Lease tokens and upload names are never reused after this snapshot.
        return self.removeUploads(cleanup_paths)

    def resultPath(self, task_id):
        with self.transaction() as db:
            row = self.readTask(db, task_id)
            if row["status"] != "completed":
                raise TaskError(409, "task is not completed")
            path = self.root / row["result_path"]
            if not path.is_file():
                raise TaskError(410, "result file is missing")
            return path


def validateVideo(path):
    command = ["ffprobe", "-v", "error", "-f", "mov", "-protocol_whitelist", "file",
               "-count_frames", "-show_entries",
               "format=format_name,duration:stream=codec_type,width,height,sample_rate,nb_read_frames",
               "-of", "json", str(path)]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=PROBE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise TaskError(422, "result validation timed out") from None
    except OSError:
        raise TaskError(503, "result validator is unavailable") from None
    try:
        metadata = json.loads(result.stdout)
        duration = float(metadata["format"]["duration"])
        streams = metadata["streams"]
        video = any(stream.get("codec_type") == "video" and int(stream.get("width", 0)) > 0 and
                    int(stream.get("height", 0)) > 0 and int(stream.get("nb_read_frames", 0)) > 0
                    for stream in streams)
        audio = any(stream.get("codec_type") == "audio" and int(stream.get("sample_rate", 0)) > 0 and
                    int(stream.get("nb_read_frames", 0)) > 0 for stream in streams)
        valid = (result.returncode == 0 and not result.stderr.strip() and video and audio and
                 math.isfinite(duration) and duration > 0 and
                 "mp4" in metadata["format"]["format_name"].split(","))
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise TaskError(422, "result must be a valid MP4 with decodable audio and video")


def createRemoteRouter(state_dir: Path, samples_provider: Callable,
                       client_auth: Callable, worker_auth: Callable):
    # Delayed imports keep the storage layer usable without the HTTP dependencies.
    from fastapi import APIRouter, Depends, Header, HTTPException, Request
    from fastapi.responses import FileResponse
    from pydantic import BaseModel, ConfigDict, Field
    from starlette.concurrency import run_in_threadpool

    class TaskRequest(BaseModel):
        sample_id: str = Field(default="default", min_length=1, max_length=64)

        model_config = ConfigDict(extra="forbid")

    class WorkerRequest(BaseModel):
        worker_id: str = Field(min_length=1, max_length=64)

        model_config = ConfigDict(extra="forbid")

    class LeaseRequest(WorkerRequest):
        lease_token: str = Field(min_length=1, max_length=128)

    class FailureRequest(LeaseRequest):
        error: str = Field(min_length=1, max_length=1024)

    store = RemoteTaskStore(state_dir)
    router = APIRouter()
    client_dependencies = [Depends(client_auth)]
    worker_dependencies = [Depends(worker_auth)]

    def callStore(method, *args):
        try:
            return method(*args)
        except TaskError as exc:
            raise HTTPException(exc.status_code, exc.detail) from None

    def validateWorker(worker_id):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", worker_id):
            raise HTTPException(422, "invalid worker_id")

    def sampleFiles(sample_id):
        sample = samples_provider().get(sample_id)
        if sample is None:
            raise HTTPException(400, "unknown sample_id")
        if not all(Path(sample[kind]).is_file() for kind in ("face", "audio")):
            raise HTTPException(409, "sample inputs are unavailable")
        return sample

    @router.post("/api/gpu/tasks", status_code=202, dependencies=client_dependencies)
    def submitTask(body: TaskRequest):
        sampleFiles(body.sample_id)
        return callStore(store.createTask, body.sample_id)

    @router.get("/api/gpu/tasks/{task_id}", dependencies=client_dependencies)
    def taskStatus(task_id: str):
        return callStore(store.getTask, task_id)

    @router.get("/api/gpu/tasks/{task_id}/result", dependencies=client_dependencies)
    def taskResult(task_id: str):
        path = callStore(store.resultPath, task_id)
        return FileResponse(path, media_type="video/mp4", filename=f"{task_id}.mp4")

    @router.post("/api/worker/claim", dependencies=worker_dependencies)
    def claimTask(body: WorkerRequest):
        validateWorker(body.worker_id)
        task = callStore(store.claimTask, body.worker_id)
        if task is not None:
            task["inputs"] = {kind: f"/api/worker/tasks/{task['task_id']}/inputs/{kind}"
                              for kind in ("face", "audio")}
        return task

    @router.post("/api/worker/tasks/{task_id}/heartbeat", dependencies=worker_dependencies)
    def heartbeatTask(task_id: str, body: LeaseRequest):
        validateWorker(body.worker_id)
        return callStore(store.heartbeatTask, task_id, body.worker_id, body.lease_token)

    @router.get("/api/worker/tasks/{task_id}/inputs/{kind}", dependencies=worker_dependencies)
    def taskInput(task_id: str, kind: str, x_worker_id: str = Header(), x_lease_token: str = Header()):
        validateWorker(x_worker_id)
        task = callStore(store.leasedTask, task_id, x_worker_id, x_lease_token)
        if kind not in ("face", "audio"):
            raise HTTPException(404, "input not found")
        sample = sampleFiles(task["sample_id"])
        return FileResponse(sample[kind], filename=Path(sample[kind]).name)

    @router.put("/api/worker/tasks/{task_id}/result", dependencies=worker_dependencies)
    async def uploadResult(task_id: str, request: Request,
                           x_worker_id: str = Header(), x_lease_token: str = Header()):
        validateWorker(x_worker_id)
        await run_in_threadpool(callStore, store.leasedTask, task_id, x_worker_id, x_lease_token)
        if request.headers.get("content-type", "").split(";", 1)[0].lower() != "video/mp4":
            raise HTTPException(415, "Content-Type must be video/mp4")
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                length = int(content_length)
            except ValueError:
                raise HTTPException(400, "invalid Content-Length") from None
            if length < 0:
                raise HTTPException(400, "invalid Content-Length")
            if length > MAX_RESULT_BYTES:
                raise HTTPException(413, "result exceeds 128 MiB")
        path = await run_in_threadpool(callStore, store.newUploadPath, task_id, x_worker_id, x_lease_token)
        size, digest = 0, hashlib.sha256()
        try:
            with path.open("xb") as output:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_RESULT_BYTES:
                        raise HTTPException(413, "result exceeds 128 MiB")
                    digest.update(chunk)
                    await run_in_threadpool(output.write, chunk)
            if size == 0:
                raise HTTPException(422, "result is empty")
            await run_in_threadpool(callStore, validateVideo, path)
            return await run_in_threadpool(callStore, store.acceptUpload, task_id, x_worker_id,
                                          x_lease_token, path, digest.hexdigest(), size)
        finally:
            path.unlink(missing_ok=True)

    @router.post("/api/worker/tasks/{task_id}/complete", dependencies=worker_dependencies)
    def completeTask(task_id: str, body: LeaseRequest):
        validateWorker(body.worker_id)
        return callStore(store.completeTask, task_id, body.worker_id, body.lease_token)

    @router.post("/api/worker/tasks/{task_id}/fail", dependencies=worker_dependencies)
    def failTask(task_id: str, body: FailureRequest):
        validateWorker(body.worker_id)
        return callStore(store.failTask, task_id, body.worker_id, body.lease_token, body.error)

    return router
