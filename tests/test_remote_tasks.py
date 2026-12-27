import hashlib
import importlib.util
import json
import multiprocessing
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from server import remote_tasks


def claimInProcess(state_dir, start, output, worker_id):
    store = remote_tasks.RemoteTaskStore(Path(state_dir))
    start.wait(10)
    output.put(store.claimTask(worker_id))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = remote_tasks.RemoteTaskStore(self.root)

    def expireLease(self, task_id):
        with closing(sqlite3.connect(self.store.path)) as db:
            with db:
                db.execute("UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?",
                           (time.time() - 1, task_id))

    def assertConflict(self, callback):
        with self.assertRaises(remote_tasks.TaskError) as caught:
            callback()
        self.assertEqual(caught.exception.status_code, 409)

    def putOutput(self, claimed, content=b"verified video fixture"):
        path = self.store.newUploadPath(claimed["task_id"], claimed["worker_id"],
                                        claimed["lease_token"])
        path.write_bytes(content)
        return self.store.acceptUpload(claimed["task_id"], claimed["worker_id"],
                                       claimed["lease_token"], path,
                                       hashlib.sha256(content).hexdigest(), len(content))

    def testQueuedTaskSurvivesReopenWithoutWorker(self):
        task = self.store.createTask("default")
        reopened = remote_tasks.RemoteTaskStore(self.root)
        self.assertEqual(reopened.getTask(task["task_id"])["status"], "queued")
        self.assertNotIn("lease_token", reopened.getTask(task["task_id"]))

    def testLiveLeaseSurvivesRestartAndRemainsExclusive(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        restarted = remote_tasks.RemoteTaskStore(self.root)
        self.assertEqual(restarted.getTask(claim["task_id"])["status"], "running")
        self.assertIsNone(restarted.claimTask("other"))
        heartbeat = restarted.heartbeatTask(claim["task_id"], "worker", claim["lease_token"])
        self.assertEqual(heartbeat["attempts"], 1)

    def testClaimReturnsLeaseAndPublicStatusHidesSecrets(self):
        task = self.store.createTask("default")
        claim = self.store.claimTask("worker-1")
        self.assertEqual(claim["task_id"], task["task_id"])
        self.assertEqual(claim["attempts"], 1)
        self.assertGreater(claim["lease_expires_at"], time.time() + 110)
        self.assertGreaterEqual(len(claim["lease_token"]), 32)
        public = self.store.getTask(task["task_id"])
        self.assertNotIn(claim["lease_token"], json.dumps(public))
        self.assertNotIn("upload_path", public)
        self.assertIsNone(self.store.claimTask("worker-2"))

    def testMultipleInstancesClaimEachTaskAtMostOnce(self):
        ids = {self.store.createTask("default")["task_id"] for _ in range(12)}
        stores = [remote_tasks.RemoteTaskStore(self.root) for _ in range(24)]
        with ThreadPoolExecutor(max_workers=24) as pool:
            claimed = list(pool.map(lambda pair: pair[1].claimTask(f"worker-{pair[0]}"),
                                    enumerate(stores)))
        actual = [value["task_id"] for value in claimed if value]
        self.assertEqual(len(actual), 12)
        self.assertEqual(set(actual), ids)

    def testIndependentProcessesCannotClaimSameTask(self):
        task = self.store.createTask("default")
        ctx = multiprocessing.get_context("spawn")
        start, output = ctx.Event(), ctx.Queue()
        processes = [ctx.Process(target=claimInProcess,
                                 args=(str(self.root), start, output, f"process-{i}"))
                     for i in range(4)]
        for process in processes:
            process.start()
        start.set()
        results = [output.get(timeout=20) for _ in processes]
        for process in processes:
            process.join(20)
            self.assertEqual(process.exitcode, 0)
        claimed = [value for value in results if value]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["task_id"], task["task_id"])
        output.close()

    def testExpiredLeaseCanBeReclaimedWithNewToken(self):
        self.store.createTask("default")
        first = self.store.claimTask("worker-1")
        self.expireLease(first["task_id"])
        self.assertConflict(lambda: self.store.heartbeatTask(
            first["task_id"], "worker-1", first["lease_token"]))
        second = self.store.claimTask("worker-2")
        self.assertEqual(second["task_id"], first["task_id"])
        self.assertEqual(second["attempts"], 2)
        self.assertNotEqual(second["lease_token"], first["lease_token"])
        self.assertConflict(lambda: self.store.failTask(
            first["task_id"], "worker-1", first["lease_token"], "stale"))

    def testThirdExpiredClaimFailsPermanently(self):
        task = self.store.createTask("default")
        for _ in range(3):
            claim = self.store.claimTask("worker")
            self.assertEqual(claim["task_id"], task["task_id"])
            self.expireLease(task["task_id"])
        self.assertIsNone(self.store.claimTask("worker"))
        self.assertEqual(self.store.getTask(task["task_id"])["status"], "failed")

    def testHeartbeatRejectsWrongOwnerAndToken(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker-1")
        self.assertConflict(lambda: self.store.heartbeatTask(
            claim["task_id"], "worker-2", claim["lease_token"]))
        self.assertConflict(lambda: self.store.heartbeatTask(
            claim["task_id"], "worker-1", "0" * 64))
        status = self.store.heartbeatTask(claim["task_id"], "worker-1", claim["lease_token"])
        self.assertNotIn("lease_token", status)
        self.assertGreaterEqual(status["lease_expires_at"], claim["lease_expires_at"])

    def testNonAsciiLeaseIsConflictInsteadOfServerError(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        for token in ("失效租约", "é" * 64, "\ud800"):
            with self.subTest(token=ascii(token)):
                self.assertConflict(lambda: self.store.heartbeatTask(claim["task_id"], "worker", token))

    def testCompletionRequiresAcceptedOutputAndIsIdempotent(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        args = (claim["task_id"], "worker", claim["lease_token"])
        self.assertConflict(lambda: self.store.completeTask(*args))
        content = b"verified video fixture"
        self.putOutput(claim, content)
        first = self.store.completeTask(*args)
        self.assertEqual(first["status"], "completed")
        self.assertEqual(first["result_size"], len(content))
        self.assertEqual(first["result_sha256"], hashlib.sha256(content).hexdigest())
        self.assertNotIn("lease_token", first)
        reopened = remote_tasks.RemoteTaskStore(self.root)
        self.assertEqual(reopened.completeTask(*args), first)
        self.assertEqual(reopened.resultPath(claim["task_id"]).read_bytes(), content)
        self.assertConflict(lambda: reopened.completeTask(claim["task_id"], "other", args[2]))
        self.assertConflict(lambda: reopened.completeTask(claim["task_id"], "worker", "0" * 64))

    def testOldUploadCannotReplaceNewLeaseOutput(self):
        self.store.createTask("default")
        first = self.store.claimTask("worker")
        old_path = self.store.newUploadPath(first["task_id"], "worker", first["lease_token"])
        old_path.write_bytes(b"old")
        self.expireLease(first["task_id"])
        second = self.store.claimTask("worker")
        self.putOutput(second, b"new")
        self.assertConflict(lambda: self.store.acceptUpload(
            first["task_id"], "worker", first["lease_token"], old_path,
            hashlib.sha256(b"old").hexdigest(), 3))
        self.store.completeTask(second["task_id"], "worker", second["lease_token"])
        self.assertEqual(self.store.resultPath(second["task_id"]).read_bytes(), b"new")

    def testSecondUploadCannotChangeCompletedResult(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        args = (claim["task_id"], "worker", claim["lease_token"])
        in_flight = self.store.newUploadPath(*args)
        in_flight.write_bytes(b"late")
        self.putOutput(claim, b"first")
        self.store.completeTask(*args)
        self.assertConflict(lambda: self.store.acceptUpload(
            *args, in_flight, hashlib.sha256(b"late").hexdigest(), 4))
        self.assertEqual(self.store.resultPath(claim["task_id"]).read_bytes(), b"first")

    def testFailIsTerminalAndDoesNotExposeLease(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        task = self.store.failTask(claim["task_id"], "worker", claim["lease_token"], "render failed")
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["error"], "render failed")
        self.assertNotIn("lease_token", task)
        self.assertIsNone(self.store.claimTask("worker"))

    def testWorkerErrorCannotEchoLeaseTokenToClient(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        task = self.store.failTask(claim["task_id"], "worker", claim["lease_token"],
                                  "failed lease=" + claim["lease_token"])
        self.assertNotIn(claim["lease_token"], json.dumps(task))
        self.assertNotIn(claim["lease_token"], json.dumps(self.store.getTask(claim["task_id"])))

    def testReplacementUploadRemovesSupersededFile(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        self.putOutput(claim, b"first")
        self.putOutput(claim, b"second")
        outputs = list((self.root / "gpu-results").rglob("*.mp4"))
        self.assertEqual(len(outputs), 1)
        self.assertEqual(outputs[0].read_bytes(), b"second")

    def testFailedLeaseCannotPublishOrDownload(self):
        task = self.store.createTask("default")
        claim = self.store.claimTask("worker")
        self.putOutput(claim)
        self.store.failTask(task["task_id"], "worker", claim["lease_token"], "renderer failed")
        self.assertConflict(lambda: self.store.resultPath(task["task_id"]))
        self.assertConflict(lambda: self.store.completeTask(task["task_id"], "worker", claim["lease_token"]))

    def testFailureRemovesAcceptedResult(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        self.putOutput(claim)
        output = next((self.root / "gpu-results").rglob("*.mp4"))
        self.store.failTask(claim["task_id"], "worker", claim["lease_token"], "failed")
        self.assertFalse(output.exists())
        self.assertEqual(self.store.getTask(claim["task_id"])["status"], "failed")

    def testEveryExpiredAttemptRemovesAcceptedResult(self):
        task = self.store.createTask("default")
        for attempt in range(3):
            claim = self.store.claimTask("worker")
            self.putOutput(claim)
            output = next((self.root / "gpu-results").rglob("*.mp4"))
            self.expireLease(task["task_id"])
            status = self.store.getTask(task["task_id"])
            self.assertEqual(status["status"], "queued" if attempt < 2 else "failed")
            self.assertFalse(output.exists())

    def testRolledBackExpirationPreservesAcceptedResult(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        self.putOutput(claim)
        output = next((self.root / "gpu-results").rglob("*.mp4"))
        self.expireLease(claim["task_id"])
        with self.assertRaises(remote_tasks.TaskError):
            self.store.getTask("missing")
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("SELECT status FROM tasks").fetchone()[0], "running")
        self.assertTrue(output.exists())
        self.store.getTask(claim["task_id"])
        self.assertFalse(output.exists())

    def testCleanupAfterCommitCannotDeleteNewLeaseResult(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        self.putOutput(claim)
        old_output = next((self.root / "gpu-results").rglob("*.mp4"))
        self.expireLease(claim["task_id"])
        other = remote_tasks.RemoteTaskStore(self.root)
        remove_uploads = self.store.removeUploads

        def completeNewLeaseBeforeRemoval(paths):
            new_claim = other.claimTask("worker-2")
            self.putOutput(new_claim, b"new result")
            other.completeTask(new_claim["task_id"], "worker-2", new_claim["lease_token"])
            return remove_uploads(paths)

        with patch.object(self.store, "removeUploads", side_effect=completeNewLeaseBeforeRemoval):
            self.store.getTask(claim["task_id"])
        self.assertFalse(old_output.exists())
        self.assertEqual(other.resultPath(claim["task_id"]).read_bytes(), b"new result")

    def testExplicitMaintenancePreservesLiveAndCompletedFiles(self):
        self.store.createTask("default")
        completed = self.store.claimTask("worker")
        abandoned_complete = self.store.newUploadPath(completed["task_id"], "worker", completed["lease_token"])
        abandoned_complete.write_bytes(b"interrupted duplicate upload")
        self.putOutput(completed, b"completed result")
        self.store.completeTask(completed["task_id"], "worker", completed["lease_token"])

        self.store.createTask("default")
        live = self.store.claimTask("worker")
        live_part = self.store.newUploadPath(live["task_id"], "worker", live["lease_token"])
        live_part.write_bytes(b"upload in progress")
        self.putOutput(live, b"live result")

        self.store.createTask("default")
        stale = self.store.claimTask("worker")
        stale_part = self.store.newUploadPath(stale["task_id"], "worker", stale["lease_token"])
        stale_part.write_bytes(b"crashed upload")
        stale_mp4 = stale_part.with_suffix(".mp4")
        stale_mp4.write_bytes(b"crash between rename and commit")
        self.expireLease(stale["task_id"])

        self.assertEqual(self.store.cleanupUploads(), 3)
        self.assertFalse(abandoned_complete.exists())
        self.assertFalse(stale_part.exists())
        self.assertFalse(stale_mp4.exists())
        self.assertEqual(live_part.read_bytes(), b"upload in progress")
        self.assertEqual(self.store.resultPath(completed["task_id"]).read_bytes(), b"completed result")
        self.store.completeTask(live["task_id"], "worker", live["lease_token"])
        self.assertEqual(self.store.resultPath(live["task_id"]).read_bytes(), b"live result")

    def testCleanupDoesNotDeleteFilesOutsideResultsDirectory(self):
        outside = self.root / "outside.mp4"
        outside.write_bytes(b"unrelated file")
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        with closing(sqlite3.connect(self.store.path)) as db:
            with db:
                db.execute("UPDATE tasks SET result_path = ? WHERE task_id = ?",
                           ("outside.mp4", claim["task_id"]))
        self.store.failTask(claim["task_id"], "worker", claim["lease_token"], "failed")
        self.assertEqual(outside.read_bytes(), b"unrelated file")

    def testExpiredLeaseCannotPublishOrDownloadInputs(self):
        self.store.createTask("default")
        claim = self.store.claimTask("worker")
        args = (claim["task_id"], "worker", claim["lease_token"])
        self.putOutput(claim)
        self.expireLease(claim["task_id"])
        self.assertConflict(lambda: self.store.completeTask(*args))
        self.assertConflict(lambda: self.store.leasedTask(*args))
        self.assertConflict(lambda: self.store.newUploadPath(*args))

    def testQueueLimitAppliesAcrossInstances(self):
        with patch.object(remote_tasks, "MAX_QUEUE_SIZE", 2):
            first = self.store.createTask("default")
            self.store.createTask("default")
            second_store = remote_tasks.RemoteTaskStore(self.root)
            with self.assertRaises(remote_tasks.TaskError) as caught:
                second_store.createTask("default")
            self.assertEqual(caught.exception.status_code, 429)
            claim = second_store.claimTask("worker")
            self.assertEqual(claim["task_id"], first["task_id"])
            second_store.failTask(claim["task_id"], "worker", claim["lease_token"], "failed")
            self.assertEqual(self.store.createTask("default")["status"], "queued")


HAS_API = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
HAS_MEDIA = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


@unittest.skipUnless(HAS_API, "FastAPI and httpx are required for route tests")
class RouterTests(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI, Header, HTTPException
        from fastapi.testclient import TestClient

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.face, self.audio = self.root / "face.jpg", self.root / "audio.wav"
        self.face.write_bytes(b"face fixture")
        self.audio.write_bytes(b"audio fixture")

        def clientAuth(authorization: str = Header(default="")):
            if authorization != "Bearer client-secret":
                raise HTTPException(401, "invalid client")

        def workerAuth(authorization: str = Header(default="")):
            if authorization != "Bearer worker-secret":
                raise HTTPException(401, "invalid worker")

        self.samples = {"default": {"face": str(self.face), "audio": str(self.audio)}}
        app = FastAPI()
        app.include_router(remote_tasks.createRemoteRouter(
            self.root / "state", lambda: self.samples, clientAuth, workerAuth))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.client_headers = {"Authorization": "Bearer client-secret"}
        self.worker_headers = {"Authorization": "Bearer worker-secret"}

    def newClaim(self):
        response = self.client.post("/api/gpu/tasks", json={}, headers=self.client_headers)
        self.assertEqual(response.status_code, 202, response.text)
        response = self.client.post("/api/worker/claim", json={"worker_id": "worker-1"},
                                    headers=self.worker_headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.claim = response.json()
        self.lease = {"worker_id": "worker-1", "lease_token": self.claim["lease_token"]}
        self.upload_headers = {**self.worker_headers, "X-Worker-ID": "worker-1",
                               "X-Lease-Token": self.claim["lease_token"],
                               "Content-Type": "video/mp4"}
        self.worker_url = f"/api/worker/tasks/{self.claim['task_id']}"
        self.public_url = f"/api/gpu/tasks/{self.claim['task_id']}"
        return self.claim

    def testEveryRouteEnforcesCorrectAuthentication(self):
        claim = self.newClaim()
        requests = [
            ("POST", "/api/gpu/tasks", {}),
            ("GET", self.public_url, None),
            ("GET", self.public_url + "/result", None),
            ("POST", "/api/worker/claim", {"worker_id": "worker-1"}),
            ("POST", self.worker_url + "/heartbeat", self.lease),
            ("GET", self.worker_url + "/inputs/face", None),
            ("PUT", self.worker_url + "/result", None),
            ("POST", self.worker_url + "/complete", self.lease),
            ("POST", self.worker_url + "/fail", {**self.lease, "error": "failed"}),
        ]
        for method, url, payload in requests:
            with self.subTest(url=url):
                self.assertEqual(self.client.request(method, url, json=payload).status_code, 401)
                wrong = self.worker_headers if "/gpu/" in url else self.client_headers
                self.assertEqual(self.client.request(method, url, json=payload, headers=wrong).status_code, 401)
        public = self.client.get(self.public_url, headers=self.client_headers)
        self.assertNotIn(claim["lease_token"], public.text)

    def testOnlyKnownAvailableSamplesAccepted(self):
        for payload in ({"sample_id": "../face.jpg"}, {"sample_id": "missing"},
                        {"sample_id": "default", "face": "/etc/passwd"}):
            response = self.client.post("/api/gpu/tasks", json=payload, headers=self.client_headers)
            self.assertIn(response.status_code, (400, 422))
        self.face.unlink()
        response = self.client.post("/api/gpu/tasks", json={}, headers=self.client_headers)
        self.assertEqual(response.status_code, 409)

    def testInvalidWorkerIdsAndOversizedErrorsRejected(self):
        for worker_id in ("", "a" * 65, "../worker", "worker space", "工作节点"):
            response = self.client.post("/api/worker/claim", json={"worker_id": worker_id},
                                        headers=self.worker_headers)
            self.assertEqual(response.status_code, 422)
        self.newClaim()
        response = self.client.post(self.worker_url + "/fail",
                                    json={**self.lease, "error": "x" * 1025}, headers=self.worker_headers)
        self.assertEqual(response.status_code, 422)

    def testInputDownloadsRequireCurrentLease(self):
        self.newClaim()
        response = self.client.get(self.worker_url + "/inputs/face", headers=self.upload_headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"face fixture")
        for suffix in ("face", "audio"):
            response = self.client.get(self.worker_url + "/inputs/" + suffix,
                                       headers={**self.upload_headers, "X-Lease-Token": "0" * 64})
            self.assertEqual(response.status_code, 409)
        self.assertEqual(self.client.get(self.worker_url + "/inputs/models",
                                         headers=self.upload_headers).status_code, 404)

    def testNoWorkerLeavesTaskQueuedAndEmptyClaimReturnsNull(self):
        empty = self.client.post("/api/worker/claim", json={"worker_id": "worker-1"},
                                 headers=self.worker_headers)
        self.assertEqual(empty.status_code, 200)
        self.assertIsNone(empty.json())
        submitted = self.client.post("/api/gpu/tasks", json={}, headers=self.client_headers)
        self.assertEqual(submitted.status_code, 202)
        task_id = submitted.json()["task_id"]
        status = self.client.get(f"/api/gpu/tasks/{task_id}", headers=self.client_headers)
        self.assertEqual(status.json()["status"], "queued")

    def testUploadLosingLeaseDuringValidationCannotBePublished(self):
        self.newClaim()

        def expireDuringProbe(path):
            db_path = self.root / "state" / "gpu-tasks.sqlite3"
            with closing(sqlite3.connect(db_path)) as db:
                with db:
                    db.execute("UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?",
                               (time.time() - 1, self.claim["task_id"]))

        with patch.object(remote_tasks, "validateVideo", side_effect=expireDuringProbe):
            response = self.client.put(self.worker_url + "/result", content=b"verified fixture",
                                       headers=self.upload_headers)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list((self.root / "state").rglob("*.part")), [])
        self.assertEqual(list((self.root / "state").rglob("*.mp4")), [])
        response = self.client.get(self.public_url, headers=self.client_headers)
        self.assertEqual(response.json()["status"], "queued")

    def testStaleLeaseCannotUploadHeartbeatCompleteOrFail(self):
        self.newClaim()
        wrong_lease = {**self.lease, "lease_token": "0" * 64}
        for operation in ("heartbeat", "complete", "fail"):
            payload = {**wrong_lease, "error": "failed"} if operation == "fail" else wrong_lease
            response = self.client.post(self.worker_url + "/" + operation, json=payload,
                                        headers=self.worker_headers)
            self.assertEqual(response.status_code, 409)
        response = self.client.put(self.worker_url + "/result", content=b"candidate",
                                   headers={**self.upload_headers, "X-Lease-Token": "0" * 64})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list((self.root / "state").rglob("*.part")), [])

    def testNonAsciiLeaseReturnsConflict(self):
        self.newClaim()
        response = self.client.post(self.worker_url + "/heartbeat",
                                    json={**self.lease, "lease_token": "失效租约"},
                                    headers=self.worker_headers)
        self.assertEqual(response.status_code, 409)

    def testEmptyOversizedAndWrongContentTypeNeverComplete(self):
        self.newClaim()
        response = self.client.put(self.worker_url + "/result", content=b"", headers=self.upload_headers)
        self.assertEqual(response.status_code, 422)
        response = self.client.put(self.worker_url + "/result", content=b"bad",
                                   headers={**self.upload_headers, "Content-Type": "text/plain"})
        self.assertEqual(response.status_code, 415)
        with patch.object(remote_tasks, "MAX_RESULT_BYTES", 16):
            response = self.client.put(self.worker_url + "/result", content=iter([b"x" * 10, b"x" * 10]),
                                       headers=self.upload_headers)
            self.assertEqual(response.status_code, 413)
        response = self.client.post(self.worker_url + "/complete", json=self.lease,
                                    headers=self.worker_headers)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list((self.root / "state").rglob("*.part")), [])

    @unittest.skipUnless(HAS_MEDIA, "ffmpeg and ffprobe required")
    def testHeaderOnlyMp4AndCorruptVideoRejected(self):
        self.newClaim()
        for content in (b"not a video", b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00isomiso2"):
            response = self.client.put(self.worker_url + "/result", content=content,
                                       headers=self.upload_headers)
            self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.client.post(self.worker_url + "/complete", json=self.lease,
                                          headers=self.worker_headers).status_code, 409)

    def testProbeTimeoutDoesNotPublishResult(self):
        self.newClaim()
        with patch.object(remote_tasks.subprocess, "run", side_effect=subprocess.TimeoutExpired("ffprobe", 15)):
            response = self.client.put(self.worker_url + "/result", content=b"candidate",
                                       headers=self.upload_headers)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(list((self.root / "state").rglob("*.part")), [])
        self.assertEqual(self.client.post(self.worker_url + "/complete", json=self.lease,
                                          headers=self.worker_headers).status_code, 409)

    @unittest.skipUnless(HAS_MEDIA, "ffmpeg and ffprobe required")
    def testRealVideoRoundTripAndIdempotentCompletion(self):
        self.newClaim()
        output = self.root / "fixture.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=32x32:r=5",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000", "-t", "0.4",
                        "-c:v", "mpeg4", "-c:a", "aac", str(output)], check=True, timeout=20)
        content = output.read_bytes()
        response = self.client.put(self.worker_url + "/result", content=content, headers=self.upload_headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.get(self.public_url + "/result", headers=self.client_headers).status_code, 409)
        response = self.client.post(self.worker_url + "/complete", json=self.lease, headers=self.worker_headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["result_size"], len(content))
        self.assertEqual(response.json()["result_sha256"], hashlib.sha256(content).hexdigest())
        again = self.client.post(self.worker_url + "/complete", json=self.lease, headers=self.worker_headers)
        self.assertEqual(again.json(), response.json())
        download = self.client.get(self.public_url + "/result", headers=self.client_headers)
        self.assertEqual(download.content, content)
        self.assertEqual(download.headers["content-type"], "video/mp4")

    @unittest.skipUnless(HAS_MEDIA, "ffmpeg and ffprobe required")
    def testVideoWithoutAudioRejected(self):
        self.newClaim()
        output = self.root / "silent.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=5",
                        "-t", "0.4", "-c:v", "mpeg4", str(output)], check=True, timeout=20)
        response = self.client.put(self.worker_url + "/result", content=output.read_bytes(),
                                   headers=self.upload_headers)
        self.assertEqual(response.status_code, 422, response.text)

    @unittest.skipUnless(HAS_MEDIA, "ffmpeg and ffprobe required")
    def testMp4WithUndecodableMediaPayloadRejected(self):
        self.newClaim()
        output = self.root / "corrupt.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=5",
                        "-f", "lavfi", "-i", "sine=sample_rate=16000", "-t", "0.4",
                        "-c:v", "mpeg4", "-c:a", "aac", str(output)], check=True, timeout=20)
        content = bytearray(output.read_bytes())
        offset = 0
        while offset < len(content):
            size = int.from_bytes(content[offset:offset + 4], "big")
            self.assertGreaterEqual(size, 8)
            if content[offset + 4:offset + 8] == b"mdat":
                content[offset + 8:offset + size] = bytes(size - 8)
                break
            offset += size
        else:
            self.fail("fixture has no media data box")
        response = self.client.put(self.worker_url + "/result", content=bytes(content),
                                   headers=self.upload_headers)
        self.assertEqual(response.status_code, 422, response.text)


if __name__ == "__main__":
    unittest.main()
