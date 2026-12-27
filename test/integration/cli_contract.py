"""Exercise real application error paths. No model or external media required."""
from pathlib import Path
import subprocess
import sys
import tempfile
import wave


def check(command, code, detail):
    process = subprocess.run(command, capture_output=True, timeout=8)
    log = (process.stdout + process.stderr).decode(errors="replace")
    if process.returncode != code or detail not in log:
        raise RuntimeError(f"{command} exited {process.returncode}, expected {code} and {detail!r}: {log}")


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    image, voice, output = root / "still.ppm", root / "test.wav", root / "result.mp4"
    image.write_bytes(b"P6\n64 64\n255\n" + bytes(3 * 64 * 64))
    app, benchmark = sys.argv[1:]
    for n, message in [(799, "50 ms"), (16000, "shape_predictor_68_face_landmarks.dat")]:
        with wave.open(str(voice), "wb") as audio:
            audio.setparams((1, 2, 16000, n, "NONE", ""))
            audio.writeframes(bytes(n * 2))
        check([app, image, voice, output, root], 2, message)
        if output.exists():
            raise RuntimeError("unusable input produced a video")
    check([benchmark, root, "0"], 2, "invalid_iterations")
    check([benchmark, root, "5"], 2, "model_load_failed")
