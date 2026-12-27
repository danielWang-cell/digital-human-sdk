# Digital Human SDK

[简体中文](README.zh-CN.md) · [Architecture](ARCHITECTURE.md) · [Validation](docs/validation.md) · [Benchmarks](docs/performance_baseline.md) · [ARM64](docs/ARM.md)

A Linux C++17 pipeline for animating the mouth of a single portrait from speech. It aligns the face with dlib landmarks, feeds image and Mel tensors into an ncnn Wav2Lip network, blends the generated region into the source image and renders either a video file or a live preview.

**Verified scope** · On x86-64 the complete project builds and 25 CTest cases pass, including decoding, feature timing, an untrained ncnn test graph, fallback handling and AVI readback. Fifteen component tests pass on emulated AArch64. No trained weights ship here. Real lip sync, microphone latency, Docker and physical ARM hardware still need validation. The target cadence of 25 frames/s describes the media timeline.

## Run without models

Run all commands from the repository root. This path needs a Linux C++17 toolchain, CMake 3.16+ and a build tool such as Make. It exercises queues, audio buffering, framing, timing and child-process cleanup. CMake adds a separate script test if Python 3, ffmpeg and ffprobe are available. Capture tests use a temporary stand-in and never open a microphone.

```bash
cmake -S . -B build-lite -DCMAKE_BUILD_TYPE=Release \
  -DDH_BUILD_SDK=OFF -DBUILD_TESTING=ON -DDH_BUILD_BENCHMARKS=ON
cmake --build build-lite --parallel 2
(cd build-lite && ctest -N && ctest --output-on-failure)
./build-lite/bin/component_benchmark 100
```

Expect 15 component tests and, where available, one benchmark wrapper test. The executable prints CSV. The lightweight target does not build the SDK or the video applications.

## Build the SDK

Use OpenMP, OpenCV 4 (including video I/O and HighGUI), CPU ncnn, dlib, PortAudio, pkg-config and the FFmpeg development libraries avformat, avcodec, avutil, swresample and swscale. The applications also need ffmpeg with libx264 and AAC. Install Python 3 and ffprobe for the benchmark and CLI checks. The [CPU image recipe](docker/Dockerfile) lists Ubuntu packages and pins ncnn. For custom installations, set CMAKE_PREFIX_PATH and PKG_CONFIG_PATH to the corresponding prefixes.

To use the optional container, build it from the docker directory and mount the checkout. This recipe was syntax-checked only. Use a native shell with the dependencies above if you already have them.

```bash
docker build -t dh-sdk:cpu -f docker/Dockerfile docker
docker run --rm -it --user "$(id -u):$(id -g)" \
  -v "$PWD:/workspace" -w /workspace dh-sdk:cpu bash
```

Run the following in the configured shell. The full suite includes component, media and script checks. Building the historical examples does not execute them.

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DBUILD_TESTING=ON -DDH_BUILD_BENCHMARKS=ON
cmake --build build --parallel 2
(cd build && ctest -N && ctest --output-on-failure)
./build/bin/component_benchmark 500
```

## Supply local assets

| Path | Contract |
|---|---|
| `face.jpg` | One authorized, front-facing portrait with a visible mouth. Use even width and height for yuv420p. |
| `voice.wav` | At least 50 ms. Prefer PCM16, mono, 16 kHz. The first audio stream is decoded and resampled for feature extraction. |
| `models/shape_predictor_68_face_landmarks.dat` | dlib 68-point landmark predictor. |
| `models/wav2lip/wav2lip.param` and `models/wav2lip/wav2lip.bin` | Matching ncnn model and weights. The flat pair `models/wav2lip.ncnn.param` and `models/wav2lip.ncnn.bin` is also accepted. |

The model must expose in0 (16×80×1 Mel), in1 (96×96×6 masked and original BGR) and out0 (96×96×3), in ncnn width × height × channels order. Keep inputs, weights and outputs out of Git.

## Render a file

Choose a fresh output path. FFmpeg overwrites an existing destination. The offline application checks submitted and synthesized frame counts before merging the temporary video with audio.

```bash
mkdir -p out
./build/bin/digital_human_app ./face.jpg ./voice.wav ./out/avatar.mp4 ./models
ffprobe -v error -count_frames \
  -show_entries stream=codec_type,nb_read_frames,duration -of json ./out/avatar.mp4
```

For a one-second 16 kHz WAV, expect 25 submitted and inferred frames, a video stream and an audio stream. Inspect the mouth motion separately. A fallback frame can carry a valid image even when synthesis fails. The stricter benchmark below rejects missing frames and invalid media.

## Preview a microphone

Use a graphical Linux session with a PulseAudio-compatible source, pactl and an FFmpeg build with Pulse input. The container shell above does not forward audio or a display. Stop with Ctrl+C.

```bash
pactl list short sources
./build/bin/digital_human_realtime_pulse_app ./face.jpg ./models "$(pactl get-default-source)"
```

Preview may drop old audio and rendered frames under load. It does not save an MP4. The CLI adds a timestamp offset, but preview skips audio-clock waiting.

## Measure and troubleshoot

The first command uses real weights with constant tensors. The second runs the offline application and checks a fresh MP4. Both require local assets. The single-frame timer covers ncnn extraction only.

```bash
BUILD_DIR="$PWD/build" ./scripts/run_benchmark.sh ./models 50
BUILD_DIR="$PWD/build" TIMEOUT_S=240 ./scripts/run_e2e_benchmark.sh \
  ./face.jpg ./voice.wav ./models ./build/e2e
```

| Symptom | First check |
|---|---|
| CMake cannot find OpenCV or ncnn | Install the development files and locate OpenCVConfig.cmake or ncnnConfig.cmake. Use a fresh build directory. |
| Model initialization fails | Check both model files, blob names and the landmark predictor under the same model root. |
| Empty video, still portrait or nonzero status | Inspect the JSON error, application log, submitted vs. inferred counts, ffprobe and encoder availability. |
| Illegal instruction | Record the faulting instruction and shared library before rebuilding. See the [ARM64 guide](docs/ARM.md). |

CPU, four inference threads, FP32 and disabled sharpening are the defaults. `DH_STATIC_FACE_CACHE=0` disables the offline cache. `DH_DEBUG_IMAGES=1` writes identifiable intermediate images to the working directory and its tmp subdirectory. Leave it off for timing runs. Recompile C++ clients after updating the capture class layout.

## Project boundaries

The [architecture](ARCHITECTURE.md) traces the active pipeline. MuseTalk, dynamic tracking and the web prototype are outside the verified path. The [source review](docs/review.md) and [15 design questions](docs/design-questions.md) link to the pre-change source. See [contribution rules](Agents.md) and [work items](TODO.md) before sending changes.

No repository-wide license file was present at the reviewed revision. Confirm permitted use of the code, model weights, portraits and audio before redistribution.
