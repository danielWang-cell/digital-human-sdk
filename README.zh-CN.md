# Digital Human SDK

[English](README.md) · [架构与时序图](ARCHITECTURE.md) · [验证记录](docs/validation.md) · [性能基准](docs/performance_baseline.md) · [ARM64 移植](docs/ARM.md)

这是一个 Linux C++17 单人静态人像口型驱动项目。输入一张正脸照片与一段语音，dlib 定位人脸，音频线程提取 Mel 特征，ncnn 执行 Wav2Lip 推理，OpenCV 把生成的嘴部区域融合回原图。离线入口输出带声音的 MP4，实时入口提供麦克风预览。

**已经验证**　x86-64 全量编译通过，25 项 CTest 全部通过，覆盖解码、特征时间轴、无训练权重的 ncnn 测试图、原图回退和 AVI 回读。AArch64 组件在 QEMU 中通过 15 项测试。仓库不含训练权重，真实口型效果、麦克风延迟、Docker 环境和 ARM 实机尚待验证。25 FPS 是媒体时间轴设定，实际吞吐需单独测量。

## 1. 先在没有模型的机器上运行

以下命令从仓库根目录执行。轻量版需要 Linux、C++17 编译器、CMake 3.16 以上和 Make 等构建工具。可验证队列、环形缓冲、分帧、时间戳及采集子进程退出。采集测试使用临时替身，不会打开真实麦克风。

```bash
cmake -S . -B build-lite -DCMAKE_BUILD_TYPE=Release \
  -DDH_BUILD_SDK=OFF -DBUILD_TESTING=ON -DDH_BUILD_BENCHMARKS=ON
cmake --build build-lite --parallel 2
(cd build-lite && ctest -N && ctest --output-on-failure)
./build-lite/bin/component_benchmark 100
```

预期有 15 个组件测试。安装 Python 3、ffmpeg 和 ffprobe 后会额外注册 1 项基准脚本测试。最后一条命令输出 CSV。轻量版只构建组件与测试，不生成推理应用。

## 2. 构建 SDK

完整依赖包括 OpenMP、OpenCV 4（含 videoio、highgui）、CPU 版 ncnn、dlib、PortAudio、pkg-config 和 FFmpeg 的 avformat、avcodec、avutil、swresample、swscale 开发库。命令行合流还需要带 libx264 与 AAC 编码器的 ffmpeg。Python 3 和 ffprobe 用于 CLI 与基准验收。自定义安装时配置 CMAKE_PREFIX_PATH 和 PKG_CONFIG_PATH。

[CPU 镜像配方](docker/Dockerfile) 提供 Ubuntu 包清单与固定的 ncnn 版本。已有本地依赖可直接编译。容器路线本次只检查了配方中的 Shell 语法，未验证镜像构建。

```bash
docker build -t dh-sdk:cpu -f docker/Dockerfile docker
docker run --rm -it --user "$(id -u):$(id -g)" \
  -v "$PWD:/workspace" -w /workspace dh-sdk:cpu bash
```

在依赖已就绪的终端执行以下命令。CTest 会列出实际注册的用例，历史 examples 示例仅参与编译。

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DBUILD_TESTING=ON -DDH_BUILD_BENCHMARKS=ON
cmake --build build --parallel 2
(cd build && ctest -N && ctest --output-on-failure)
./build/bin/component_benchmark 500
```

## 3. 准备本地素材

| 路径 | 要求 |
|---|---|
| `face.jpg` | 一张获授权使用的单人正脸图，嘴部清晰，宽高建议均为偶数以适配 yuv420p。 |
| `voice.wav` | 至少 50 ms，建议 16 kHz 单声道 PCM16。推理前会把第一条音轨解码并重采样。 |
| `models/shape_predictor_68_face_landmarks.dat` | dlib 68 点预测器。 |
| `models/wav2lip/wav2lip.param` 与 `models/wav2lip/wav2lip.bin` | 成对的 ncnn 结构与权重。也可使用平铺的 `models/wav2lip.ncnn.param` 和 `models/wav2lip.ncnn.bin`。 |

核对模型导出时的输入输出名。按 ncnn 的宽 × 高 × 通道顺序，in0 是 16×80×1 的 Mel，in1 是 96×96×6 的遮挡图与原图 BGR，out0 应为 96×96×3。素材、模型和生成文件均保留在本地。

## 4. 离线生成

选择新路径，FFmpeg 将覆盖同名目标。程序先核对提交数与合成数，再合并临时视频与音频。

```bash
mkdir -p out
./build/bin/digital_human_app ./face.jpg ./voice.wav ./out/avatar.mp4 ./models
ffprobe -v error -count_frames \
  -show_entries stream=codec_type,nb_read_frames,duration -of json ./out/avatar.mp4
```

使用精确 1 秒的 16 kHz WAV 时，预期日志为 `[Pipeline] submitted=25 inferred=25`，输出应有 25 个视频帧及一条音轨。抽查开头、中段、结尾的口型变化。出现底图回退时，单看视频可播放会漏掉问题。

## 5. 实时预览

在有桌面、PulseAudio 兼容音源、pactl 和支持 Pulse 输入的 FFmpeg 环境执行。前面的容器命令没有转发音频或图形显示。按 Ctrl+C 结束。

```bash
pactl list short sources
./build/bin/digital_human_realtime_pulse_app ./face.jpg ./models "$(pactl get-default-source)"
```

预览会按积压情况丢弃部分数据，不输出 MP4。示例给画面加上 PTS 偏移，实际显示路径跳过音频时钟等待。

## 6. 采样与排查

第一条命令使用真实权重与固定张量，仅统计 ncnn 提取输出的耗时。第二条命令运行完整离线入口，写入独立的 MP4、JSON、日志和内存采样，并核对有效双流、帧数和时长。

```bash
BUILD_DIR="$PWD/build" ./scripts/run_benchmark.sh ./models 50
BUILD_DIR="$PWD/build" TIMEOUT_S=240 ./scripts/run_e2e_benchmark.sh \
  ./face.jpg ./voice.wav ./models ./build/e2e
```

| 现象 | 优先检查 |
|---|---|
| CMake 找不到 OpenCV 或 ncnn | 安装开发包，检查 OpenCVConfig.cmake 与 ncnnConfig.cmake 所在前缀，使用新的构建目录。 |
| 初始化失败 | 核对模型文件对、关键点模型目录和输入输出名。 |
| 视频为空、全程静止或返回非零 | 依次看 JSON 的 error、应用日志、提交与合成帧数、ffprobe 输出和编码器支持。 |
| 非法指令 SIGILL | 保存故障 PC 和所在共享库，按 [ARM64 指南](docs/ARM.md) 核对目标架构与 CPU 特性。 |

默认 CPU、4 个推理线程、FP32、关闭锐化。离线缓存可用 `DH_STATIC_FACE_CACHE=0` 关闭。仅在确有需要时设置 `DH_DEBUG_IMAGES=1`，它会将含人脸的中间图写入工作目录和 tmp 子目录。测性能请保持关闭。本次采集类的私有布局有变化，更新后需重新编译已有 C++ 调用方。

## 7. 维护和阅读

[源码审查](docs/review.md) 按风险排序，[15 个设计追问](docs/design-questions.md) 对照审查前的源码。MuseTalk、动态跟踪与 Web 展示原型均未进入本次已验收的生成路径。贡献前请查看[开发规约](Agents.md)与[任务看板](TODO.md)。

审查版本没有仓库级许可证文件。再分发前请确认代码、模型和素材各自的授权范围。
