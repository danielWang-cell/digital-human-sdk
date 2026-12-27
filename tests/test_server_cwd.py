import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_state = tempfile.TemporaryDirectory()
os.environ["DH_SERVER_STATE_DIR"] = _state.name
from server import app as service


class RendererWorkingDirectoryTest(unittest.TestCase):
    def testRendererWritesTemporaryFilesOnlyInItsTaskDirectory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build_dir = root / "build"
            build_dir.mkdir()
            state_dir = root / "state"
            models_dir = root / "models"
            models_dir.mkdir()
            renderer_script = root / "renderer.py"
            renderer_script.write_text(
                "import json, os, pathlib, sys\n"
                "pathlib.Path('temp_silent.avi').write_bytes(b'temporary video')\n"
                "pathlib.Path(sys.argv[2]).write_bytes(b'rendered output')\n"
                "print(json.dumps({'cwd': os.getcwd(), 'ld': os.environ['LD_LIBRARY_PATH'], "
                "'models': sys.argv[3], 'landmarks': os.environ.get('DLIB_LANDMARK_MODEL')}))\n",
                encoding="utf-8")
            task_store = service.TaskStore(state_dir / "tasks.json")
            sample = {"face": str(renderer_script), "audio": str(root / "audio.wav"),
                      "models": str(models_dir)}
            with patch.multiple(service, store=task_store, APP_BINARY=Path(sys.executable),
                                BUILD_DIR=build_dir, STATE_DIR=state_dir,
                                samples=lambda: {"default": sample}):
                task = task_store.create()
                service.run_task(task["task_id"], "default")
            saved = task_store.get(task["task_id"])
            self.assertEqual(saved["status"], "completed")
            output_dir = state_dir / task["task_id"]
            details = json.loads(Path(saved["log"]).read_text().strip())
            self.assertEqual(details["landmarks"],
                             str(models_dir / "shape_predictor_68_face_landmarks.dat"))
            self.assertEqual(Path(details["cwd"]), output_dir)
            self.assertEqual((output_dir / "temp_silent.avi").read_bytes(), b"temporary video")
            self.assertFalse((build_dir / "temp_silent.avi").exists())
            self.assertTrue(details["ld"].startswith(str(build_dir / "lib") + ":"))
            self.assertEqual(Path(details["models"]), models_dir)


if __name__ == "__main__":
    unittest.main()
