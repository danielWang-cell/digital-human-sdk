import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

_state = tempfile.TemporaryDirectory()
os.environ["DH_SERVER_STATE_DIR"] = _state.name
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from server import app as service


CLIENT_TOKEN = "client-test-secret-" + "c" * 32
WORKER_TOKEN = "worker-test-secret-" + "w" * 32
MODEL_FILES = ("wav2lip.ncnn.param", "wav2lip.ncnn.bin",
               "shape_predictor_68_face_landmarks.dat")


class ApiFoundationTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.renderer = self.root / "renderer"
        self.renderer.write_text("#!/bin/sh\nexit 0\n")
        self.renderer.chmod(0o700)
        (self.root / "face.jpg").write_bytes(b"face fixture")
        (self.root / "test_audio_30s_sync.wav").write_bytes(b"audio fixture")
        self.models = self.root / "models"
        self.models.mkdir()
        for name in MODEL_FILES:
            (self.models / name).write_bytes(b"model fixture")
        self.store = service.TaskStore(self.root / "state" / "tasks.json")
        self.executor = Mock()
        for name, value in {"ROOT": self.root, "MODELS_DIR": self.models,
                            "APP_BINARY": self.renderer, "STATE_DIR": self.root / "state",
                            "store": self.store, "executor": self.executor}.items():
            replacement = patch.object(service, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        config = patch.dict(os.environ, {"DH_API_TOKEN": CLIENT_TOKEN,
                                         "DH_WORKER_TOKEN": WORKER_TOKEN,
                                         "DH_API_TOKEN_FILE": "",
                                         "DH_WORKER_TOKEN_FILE": ""})
        config.start()
        self.addCleanup(config.stop)
        self.client = TestClient(service.app)
        self.addCleanup(self.client.close)
        self.headers = {"Authorization": "Bearer " + CLIENT_TOKEN}

    def submit(self, headers=None):
        return self.client.post("/api/tasks", json={"sample_id": "default"},
                                headers=self.headers if headers is None else headers)

    def testHealthIsPublicWithoutFilesystemDetails(self):
        self.assertEqual(self.client.get("/api/health").json(), {"status": "ok"})
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(self.client.get(path).status_code, 404)

    def testClientEndpointsRejectMissingWrongAndWorkerCredentials(self):
        endpoints = (("GET", "/api/samples"), ("POST", "/api/tasks"),
                     ("GET", "/api/tasks/missing"),
                     ("GET", "/api/tasks/missing/result"),
                     ("GET", "/api/tasks/missing/metrics"), ("GET", "/api/ready"))
        for method, path in endpoints:
            for credential in (None, "wrong", WORKER_TOKEN):
                with self.subTest(path=path, credential_type="missing" if credential is None else "invalid"):
                    headers = {} if credential is None else {"Authorization": "Bearer " + credential}
                    response = self.client.request(method, path, headers=headers,
                                                   json={"sample_id": "default"})
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
        self.assertEqual(self.client.get("/api/samples", headers=self.headers).status_code, 200)

    def testWorkerDependencyRejectsClientAndAcceptsWorker(self):
        from server import auth
        worker_app = FastAPI()

        @worker_app.get("/worker", dependencies=[Depends(auth.requireWorker)])
        def workerProbe():
            return {"status": "ok"}

        with TestClient(worker_app) as worker_client:
            self.assertEqual(worker_client.get("/worker", headers=self.headers).status_code, 401)
            self.assertEqual(worker_client.get("/worker").status_code, 401)
            self.assertEqual(worker_client.get("/worker", headers={
                "Authorization": "Bearer " + WORKER_TOKEN}).status_code, 200)

    def testMissingShortOrSharedTokensFailClosed(self):
        for value in ("", "too-short", WORKER_TOKEN):
            with self.subTest(config="missing" if not value else "invalid"):
                with patch.dict(os.environ, {"DH_API_TOKEN": value}):
                    response = self.client.get("/api/samples", headers=self.headers)
                    self.assertEqual(response.status_code, 503)
                    self.assertNotIn(CLIENT_TOKEN, response.text)
                    self.assertNotIn(WORKER_TOKEN, response.text)

    def testTokenFileWinsAndUnreadableFileNeverFallsBack(self):
        token_path = self.root / "client.token"
        file_token = "file-secret-" + "f" * 32
        token_path.write_text(file_token + "\n")
        with patch.dict(os.environ, {"DH_API_TOKEN_FILE": str(token_path)}):
            self.assertEqual(self.client.get("/api/samples", headers=self.headers).status_code, 401)
            self.assertEqual(self.client.get("/api/samples", headers={
                "Authorization": "Bearer " + file_token}).status_code, 200)
            token_path.unlink()
            response = self.client.get("/api/samples", headers=self.headers)
            self.assertEqual(response.status_code, 503)
            self.assertNotIn(str(token_path), response.text)

    def testReadyRequiresEveryRealResource(self):
        ready = self.client.get("/api/ready", headers=self.headers)
        self.assertEqual(ready.status_code, 200)
        self.assertTrue(ready.json()["ready"])
        self.assertTrue(all(ready.json()["checks"].values()))
        self.assertNotIn(str(self.root), ready.text)
        for resource in (self.root / "face.jpg", self.root / "test_audio_30s_sync.wav",
                         *(self.models / name for name in MODEL_FILES)):
            content = resource.read_bytes()
            resource.unlink()
            with self.subTest(resource=resource.name):
                response = self.client.get("/api/ready", headers=self.headers)
                self.assertEqual(response.status_code, 503)
                self.assertFalse(response.json()["ready"])
                self.assertFalse(all(response.json()["checks"].values()))
                self.assertEqual(self.submit().status_code, 503)
                self.assertEqual(self.store.tasks, {})
            resource.write_bytes(content)
        self.renderer.unlink()
        self.assertEqual(self.client.get("/api/ready", headers=self.headers).status_code, 503)
        self.assertEqual(self.submit().status_code, 503)

    @unittest.skipUnless(os.name == "posix", "Executable permission is a Linux deployment check")
    def testRendererWithoutExecutePermissionIsNotReady(self):
        self.renderer.chmod(0o600)
        self.assertEqual(self.client.get("/api/ready", headers=self.headers).status_code, 503)
        self.assertEqual(self.submit().status_code, 503)

    def testQueueCountsRunningAndQueuedAndReleasesFinishedCapacity(self):
        first = self.submit().json()
        self.store.update(first["task_id"], status="running")
        for _ in range(3):
            self.assertEqual(self.submit().status_code, 202)
        self.assertEqual(self.submit().status_code, 429)
        self.assertEqual(len(self.store.tasks), 4)
        self.store.update(first["task_id"], status="completed")
        self.assertEqual(self.submit().status_code, 202)

    def testConcurrentRequestsCannotExceedQueueBound(self):
        def submitOne(_):
            with TestClient(service.app) as client:
                return client.post("/api/tasks", json={"sample_id": "default"},
                                   headers=self.headers).status_code

        with ThreadPoolExecutor(max_workers=12) as callers:
            statuses = list(callers.map(submitOne, range(12)))
        self.assertEqual(statuses.count(202), 4)
        self.assertEqual(statuses.count(429), 8)
        self.assertEqual(len(json.loads(self.store.path.read_text())), 4)

    def testExecutorFailurePersistsFailedTaskAndReleasesCapacity(self):
        self.executor.submit.side_effect = RuntimeError("executor unavailable")
        response = self.submit()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(len(self.store.tasks), 1)
        task = next(iter(self.store.tasks.values()))
        self.assertEqual(task["status"], "failed")
        self.assertIn("finished_at", task)
        self.executor.submit.side_effect = None
        for _ in range(4):
            self.assertEqual(self.submit().status_code, 202)

    def testApiHidesInternalPathsButAuthenticatedResultStillDownloads(self):
        task = self.submit().json()
        output = self.root / "result.mp4"
        output.write_bytes(b"result fixture")
        self.store.update(task["task_id"], status="completed", output=str(output),
                          log=str(self.root / "worker.log"), metrics={"pipeline_ms": 10.5})
        response = self.client.get("/api/tasks/" + task["task_id"], headers=self.headers)
        self.assertNotIn("output", response.json())
        self.assertNotIn("log", response.json())
        self.assertNotIn(str(self.root), response.text)
        self.assertEqual(self.store.get(task["task_id"])["output"], str(output))
        result = self.client.get("/api/tasks/" + task["task_id"] + "/result", headers=self.headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.content, b"result fixture")
        metrics = self.client.get("/api/tasks/" + task["task_id"] + "/metrics", headers=self.headers)
        self.assertEqual(metrics.json()["metrics"], {"pipeline_ms": 10.5})
        self.assertNotIn(str(self.root), self.client.get("/api/samples", headers=self.headers).text)

    def testPersistedErrorAndMetricsDoNotExposeServerPaths(self):
        task = self.store.create("default")
        self.store.update(task["task_id"], status="failed",
                          error="Cannot open " + str(self.root / "private-input"),
                          metrics={"pipeline_ms": 1.2, "stages": {"path": str(self.root)}})
        for suffix in ("", "/metrics"):
            response = self.client.get("/api/tasks/" + task["task_id"] + suffix, headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(str(self.root), response.text)
        self.assertIn(str(self.root), self.store.get(task["task_id"])["error"])

    def testCorruptedTaskStoreNeverOverwritesExistingBytes(self):
        for content in (b"{broken", b"[]", b'{"task": "wrong-shape"}',
                        b'{"x":{"task_id":"x","status":"queued"}}',
                        b'{"x":{"task_id":"x","sample_id":"default",'
                        b'"created_at":"2026-10-02","status":"completed"}}'):
            with self.subTest(content=content):
                path = self.root / "corrupt.json"
                path.write_bytes(content)
                with self.assertRaises(RuntimeError):
                    service.TaskStore(path)
                self.assertEqual(path.read_bytes(), content)

    def testCreateKeepsDefaultSampleCompatibility(self):
        self.assertEqual(self.store.create()["sample_id"], "default")


if __name__ == "__main__":
    unittest.main()
