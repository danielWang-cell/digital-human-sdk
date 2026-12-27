# Linux ARM64 移植与验收

首个目标是 **AArch64 小端 Linux、glibc、CPU FP32、静态单人照片与离线音频**。先跑通无模型组件，再检查媒体依赖、真实模型和板上持续负载。ARMv7、Android、Vulkan、Jetson GPU 与专用 NPU 需要独立验证。

[验证记录](validation.md) 列出本次执行环境、通过项与失败项。已在 x86-64 主机上交叉编译 ARM64 组件并通过 QEMU 执行测试。下面的原生构建、完整 SDK 交叉编译和实机验收仍待执行。仿真耗时不能推算板端 FPS。

| 阶段 | 需要什么 | 通过标准 |
|---|---|---|
| 组件 | 交叉编译器与 QEMU，或 ARM64 板 | ELF 为 AArch64，构建参数无 x86 专用选项，全部组件测试退出 0 |
| 媒体 | 对应架构的开发库和命令行程序 | 核心库与应用正常加载，媒体测试通过，FFmpeg 能解码、编码和复用 |
| 模型 | 同一版本的 ncnn 权重、68 点模型、参考输入 | 单帧输出形状正确，离线结果含有效双流，帧数和时长符合预期，检查嘴部变化 |
| 长时运行 | 真实板卡、仪器或系统监控 | 对照记录吞吐、尾延迟、队列、RSS、温度和降频，按目标设备预算判断 |

以下命令从仓库根目录启动。原生构建与交叉构建使用不同的构建目录。每次更换编译器、系统根目录或指令集后新建目录，避免复用旧的 CMake 缓存。

## 1. 在 x86-64 Linux 主机上先跑组件

Debian 或 Ubuntu 可安装 `g++-aarch64-linux-gnu`、`binutils-aarch64-linux-gnu`、`qemu-user`、`cmake` 和 `make`。检查目标加载器实际位于 `/usr/aarch64-linux-gnu/lib`。发行版布局不同可调整 `ARM_RUNTIME`。该目录只用于 QEMU 寻找运行库。

```bash
set -eu
ARM_RUNTIME=/usr/aarch64-linux-gnu
test -f "$ARM_RUNTIME/lib/ld-linux-aarch64.so.1"
aarch64-linux-gnu-g++ -dumpmachine
qemu-aarch64 --version
cmake -S . -B build-arm-cross \
  -DCMAKE_TOOLCHAIN_FILE="$PWD/cmake/toolchains/aarch64-linux-gnu.cmake" \
  -DCMAKE_CROSSCOMPILING_EMULATOR="$(command -v qemu-aarch64);-L;$ARM_RUNTIME" \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
  -DDH_BUILD_SDK=OFF -DBUILD_TESTING=ON -DDH_BUILD_BENCHMARKS=ON
cmake --build build-arm-cross --parallel 2
LC_ALL=C readelf -h build-arm-cross/bin/portable_tests | grep 'Machine:.*AArch64'
if grep -E 'march=x86|mtune=generic|mavx|msse' build-arm-cross/compile_commands.json; then
  exit 1
fi
(cd build-arm-cross && ctest -N && ctest -L component --output-on-failure)
```

[工具链文件](../cmake/toolchains/aarch64-linux-gnu.cmake) 默认使用 GNU 交叉编译器。定制编译器可传 `-DCMAKE_CXX_COMPILER=/绝对路径/编译器`，仍要用 `readelf` 核实目标。根 [CMakeLists.txt](../CMakeLists.txt) 按 `CMAKE_SYSTEM_PROCESSOR` 选择指令集。轻量构建仅依赖标准运行库、线程和 Linux 系统接口。

[采集测试](../test/unit/runtime_tests.cpp) 使用独立临时目录和替身进程。它检查管道读写与子进程回收，未连接真实麦克风。若 QEMU 与原生环境在子进程启动失败时表现不同，保留失败用例和跟踪结果，换真机复测。可单独追踪错误路径。

```bash
qemu-aarch64 -strace -L "$ARM_RUNTIME" build-arm-cross/bin/runtime_tests capture_errors
```

## 2. 在板上原生编译

优先走这条路线。板上原生工具链与驱动、系统库的架构一致，适合先排除硬件、系统镜像与包版本的问题。内存紧张时将并行度降到 1。

```bash
set -eu
uname -m
getconf LONG_BIT
lscpu
free -h
df -h .
c++ --version
cmake -S . -B build-arm-lite -DCMAKE_BUILD_TYPE=Release \
  -DDH_BUILD_SDK=OFF -DBUILD_TESTING=ON -DDH_BUILD_BENCHMARKS=ON
cmake --build build-arm-lite --parallel 2
(cd build-arm-lite && ctest -L component --output-on-failure)
./build-arm-lite/bin/component_benchmark 100 > build-arm-lite/components.csv
```

确认 `uname -m` 为 `aarch64`、用户空间为 64 位。完整构建需要 C++17、OpenMP、OpenCV、ncnn、FFmpeg、PortAudio 和 dlib。即使只运行离线应用，当前 [核心库](../src/CMakeLists.txt) 也会编译和链接音频播放模块。

可按 [Dockerfile](../docker/Dockerfile) 在 ARM64 机器构建同一套开发环境。镜像默认使用普通用户进入 Bash，模型和样本留在宿主机。只将 `docker/` 发送给构建器。转换环境按需附加 `--build-arg NCNN_BUILD_TOOLS=ON` 或 `--build-arg INSTALL_PYTHON_TOOLS=ON`。后者包含未锁定的 Python 依赖，需另行验证 ARM64 轮子，推理应用无需该选项。

```bash
docker build --platform linux/arm64 -t dh-sdk:arm64-cpu -f docker/Dockerfile docker
docker run --rm -it --platform linux/arm64 --user "$(id -u):$(id -g)" \
  -v "$PWD:/workspace" -w /workspace dh-sdk:arm64-cpu bash
```

若直接在板上安装，下面以 Ubuntu 22.04 为例。使用 [ncnn 20250916 的固定提交](https://github.com/Tencent/ncnn/tree/c4193aadbbb56582aa87b1850dd3d98fb8fd936d)，保留运行时 CPU 分派。此路径与上面的容器二选一。

```bash
sudo apt-get update
sudo apt-get install -y build-essential cmake git pkg-config python3 procps \
  libopencv-dev libdlib-dev libopenblas-dev liblapack-dev libsqlite3-dev \
  portaudio19-dev ffmpeg libavformat-dev libavcodec-dev libavutil-dev \
  libswresample-dev libswscale-dev
git clone --depth 1 --branch 20250916 https://github.com/Tencent/ncnn.git build-arm-ncnn
test "$(git -C build-arm-ncnn rev-parse HEAD)" = c4193aadbbb56582aa87b1850dd3d98fb8fd936d
cmake -S build-arm-ncnn -B build-arm-ncnn/out -DCMAKE_BUILD_TYPE=Release \
  -DNCNN_VERSION=20250916 -DNCNN_RUNTIME_CPU=ON -DNCNN_VULKAN=OFF \
  -DNCNN_BUILD_TOOLS=OFF -DNCNN_BUILD_EXAMPLES=OFF -DNCNN_BUILD_BENCHMARK=OFF \
  -DCMAKE_INSTALL_PREFIX=/usr/local
cmake --build build-arm-ncnn/out --parallel 2
sudo cmake --install build-arm-ncnn/out
```

在容器内或安装好依赖的板上继续执行。保留 `compile_commands.json` 供指令集排查。

```bash
set -eu
pkg-config --modversion portaudio-2.0 libavformat libavcodec libavutil libswresample libswscale
ffmpeg -hide_banner -encoders | grep -E 'libx264| aac '
cmake -S . -B build-arm-native -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DDH_BUILD_SDK=ON \
  -DBUILD_TESTING=ON -DDH_BUILD_BENCHMARKS=ON
cmake --build build-arm-native --parallel 2
(cd build-arm-native && ctest -N && ctest --output-on-failure)
readelf -h build-arm-native/lib/libdigital_human_core.so
ldd build-arm-native/bin/digital_human_app
```

检查 `ctest -N` 有组件和媒体用例。若要验证脚本，还需检测到 Python 3、FFmpeg 和 ffprobe。检查 `ldd` 没有 `not found`。只对自己编译的程序运行 `ldd`。新系统若在 [AudioLoader](../src/audio/audio_loader.cpp) 编译失败，先核对 FFmpeg 头文件中的声道布局与重采样接口，再决定按版本适配。

## 3. 完整 SDK 的交叉编译

批量部署时采用。先准备与目标板系统及 ABI 一致的**开发用 sysroot**，包含目标动态加载器、libc、C++ 库、启动对象、上面的开发头文件、`.so` 链接名、CMake 包配置及 `.pc` 文件。板端运行时文件集可能缺开发文件。确认绝对软链接在 sysroot 内解析，避免从主机引入同名库。

工具链将编译工具留在主机，将库、头文件、包配置及 pkg-config 搜索限制到目标目录。下例假设 ncnn 安装在目标 `/usr/local`。按实际路径替换第一行。完整 SDK 未显式指定 sysroot 或误传宿主根目录时，配置会失败。

```bash
set -eu
SYSROOT=/opt/sysroots/arm64
test -d "$SYSROOT/usr/include"
test -f "$SYSROOT/usr/local/include/ncnn/net.h"
cmake -S . -B build-arm-sdk-cross \
  -DCMAKE_TOOLCHAIN_FILE="$PWD/cmake/toolchains/aarch64-linux-gnu.cmake" \
  -DCMAKE_SYSROOT="$SYSROOT" -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DDH_BUILD_SDK=ON -DBUILD_TESTING=ON
cmake --build build-arm-sdk-cross --parallel 2
readelf -h build-arm-sdk-cross/bin/digital_human_app
readelf -d build-arm-sdk-cross/lib/libdigital_human_core.so | grep NEEDED
```

核对编译和链接命令没有主机的 `x86_64-linux-gnu` 路径。将构建目录的 `bin/` 与 `lib/` 一并放在目标板同一目录，设置 `LD_LIBRARY_PATH` 指向该 `lib/`，在板端重新检查动态依赖。需要板上运行原生 CTest 时用第 2 节重新配置，交叉构建生成的测试文件可能包含主机绝对路径。

## 4. 板端功能与性能验收

从项目根目录执行。将 `B` 设为板上含 `bin/` 和 `lib/` 的目录，使用同一张授权正脸图和精确 30 秒、16 kHz 单声道 PCM16 语音。准备 `models/wav2lip.ncnn.param`、`models/wav2lip.ncnn.bin` 及 68 点模型。

```bash
set -eu
B="$PWD/build-arm-native"
M="$PWD/models"
F="$PWD/face.jpg"
A="$PWD/test_audio_30s_sync.wav"
export LD_LIBRARY_PATH="$B/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export DLIB_LANDMARK_MODEL="$M/shape_predictor_68_face_landmarks.dat"
sha256sum "$F" "$A" "$M"/wav2lip.ncnn.{param,bin} "$DLIB_LANDMARK_MODEL"
"$B/bin/inference_benchmark" "$M" 50
OUT=$(mktemp -d "$B/arm-run.XXXXXX")
BUILD_DIR="$B" TIMEOUT_S=600 ./scripts/run_e2e_benchmark.sh "$F" "$A" "$M" "$OUT"
ffprobe -v error -count_frames \
  -show_entries stream=codec_type,codec_name,avg_frame_rate,nb_read_frames,duration \
  -of json "$OUT"/*.mp4
```

1. 核实单帧结果为 `96×96×3`，确认日志中加载了正确关键点和模型。单帧耗时只统计其声明的推理范围。
2. 30 秒、25 FPS 对应 750 帧。检查解码帧数、音视频双流和时长，出现差异时查尾帧补齐、编码和合并。逐段对照输出的开头、中间和结尾，确认嘴部随声音变化，排除仅重复底图的结果。
3. 固定输入摘要、CPU 核数、调频策略、功耗模式和环境温度。每组先预热，再至少重复 3 次，记录原始结果、墙钟时间、首帧延迟、采样 RSS、队列深度与失败次数。另看 `/sys/class/thermal/thermal_zone*/temp` 与 `/sys/devices/system/cpu/cpufreq/policy*/scaling_cur_freq`，设备不提供时标为不可观测。仿真、组件及模型数据分开报告。
4. 使用 4 线程、FP32、关闭锐化作为起点。按 [PipelineConfig](../include/core/pipeline_config.h) 单独调整线程数并确认配置真正生效，检查 OpenMP、OpenBLAS 与 OpenCV 线程叠加。测试 FP16 或 Vulkan 前先验证处理器、ncnn 构建能力和模型加载前的配置，再逐层对齐输出。当前 CPU 镜像关闭 Vulkan。

**内存预算。** [渲染队列](../src/core/pipeline.cpp) 可容纳 50 帧。若每项独占连续 1920×1080 BGR8 图，像素本身约占 297 MiB（`1920 × 1080 × 3 × 50` 字节），尚未计入模型和中间张量。这个估算取决于实际帧大小、队列占用和共享方式。优先观测积压，再按板上预算确定队列容量。离线保留帧序，预览可丢弃过期帧。

**SIGILL。** 用带符号的 `RelWithDebInfo` 构建，在出错环境中以 `gdb --args "$B/bin/digital_human_app" "$F" "$A" "$B/debug.mp4" "$M"` 启动，依次执行 `run`、`bt`、`x/i $pc`、`info sharedlibrary`。把故障地址和指令对应到 SDK、dlib、ncnn 或 BLAS 的实际模块，核对该模块编译参数和 CPU 功能。已有历史记录不足以判定具体依赖。

**实时采集。** 在带桌面和音频服务的目标板上，用 `ffmpeg -hide_banner -devices` 检查 Pulse 输入，用 `pactl list short sources` 确认实际源名。使用 `"$B/bin/digital_human_realtime_pulse_app" "$F" "$M" "$SOURCE"` 指定该输入源。验证断开设备、重复启停与 Ctrl+C 后没有残留子进程。无图形环境先跑离线验收。WSLg 的 `RDPSource` 和挂载路径只适用于对应环境。
