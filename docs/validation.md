# 构建、运行与验证记录

2026-12-28 · 审查基线 [b7bb409](https://github.com/danielWang-cell/digital-human-sdk/tree/b7bb4090aee0c99780b610cad2f7d1b2ac971577) · 受测代码 [90ad52b](https://github.com/danielWang-cell/digital-human-sdk/tree/90ad52ba653a6f69f0de36f4d5152603391b2acd)

**结论**　x86-64 已构建 SDK、离线和实时程序、示例、测试与基准。AArch64 已构建并在 QEMU 中运行无媒体依赖的组件。真实 Wav2Lip、目标板性能、麦克风和 Docker 仍需分别验收。

## 验证矩阵

| 项目 | 结果 | 证据与限制 |
|---|---|---|
| x86-64 全量 Release | 通过 | 生成 libdigital_human_core.so、两个 CLI、示例与基准等，共 40 个 bin 目录可执行文件。检查主程序动态依赖无缺项。 |
| 全量 CTest | 25/25 通过 | 15 个组件、9 个媒体、1 个基准脚本测试。另一次 Debug 覆盖率构建，同一组 25/25 通过。 |
| 轻量 Release | 16/16 通过 | 上述 15 个组件和 1 个脚本测试，使用本机 FFmpeg 与 Python。没有重复累加到 25 项。 |
| AArch64 交叉构建 | 15/15 通过 | GNU 14.2 生成 ELF64 AArch64，QEMU 用户态 10.0.13。仅组件，子进程测试用模拟的 FFmpeg 和宿主 shell。没有 ARM 媒体栈或实机测量。 |
| ASan + UBSan | 15/15 通过 | x86-64 组件，关闭 LeakSanitizer。默认 LSan 在受限跟踪环境下无法可靠运行，不能据此断言无内存泄漏。 |
| TSan | 15/15 通过 | 单独构建的 x86-64 组件。未包含完整 Pipeline 或模型执行。 |
| 并发及尾帧重复 | 通过 | queue_waiters、buffer_clear、capture_stop、media.render、media.audio_features 各连续 3 次。 |
| 无模型基准 | 已测 3 轮 | [各组件的均值和分位数](performance_baseline.md)。第三轮较慢，未做跨版本加速承诺。 |
| 真实模型基准 | 未通过资源预检 | 单帧脚本执行缺模型路径时返回 2，model_load_failed。无可报告的 Wav2Lip FPS、口型效果或真实端到端 RSS。 |
| Docker 与历史 SIGILL | 未验证 | 执行容器命令返回 127，主机没有 docker。历史镜像故障没有在原环境复现。 |
| 实时设备与图形界面 | 未验证 | 采集退出和管道逻辑有替身测试。没有连接实体麦克风、音频服务器或显示设备。 |

## 环境及失败记录

- Debian 13 x86-64，GCC/G++ 14.2，CMake 4.5.2，GNU Make，OpenMP 4.5。OpenCV 4.10、dlib 19.24.6、PortAudio 19、FFmpeg 7 系列、Python 3.12。依赖解包到临时目录，使用 CMake 前缀、pkg-config 路径及本地动态库搜索路径，修正解包后 dlib 导出的系统绝对库路径。系统安装通常不需该步骤。
- ncnn 由 PyPI 源码包 1.0.20250916 编译为 CPU 静态库，开启 PIC、关闭 Vulkan、AVX、AVX2 和 AVX512。该源码构建自动写入编译日期作为 CMake 版本。Dockerfile 使用对应上游标签并显式核对提交。没有将 ncnn、模型或构建产物提交到项目。
- 首次配置在 OpenCV 开发配置处停止。补齐开发包后，旧的 FFmpeg 声道字段和重采样接口无法编译，另有非系统前缀 ncnn 头文件查找失败。已调整版本分支和 CMake 搜索路径并重新构建。独立解码测试也在 FFmpeg 4.4.6 最小静态构建（file、WAV、PCM S16LE）通过，未覆盖该版本所有编解码器。
- ARM 第一轮 14/15。缺少可执行文件时，QEMU 下子进程执行失败并退出，父进程仍可从 spawn 获得成功状态。测试改为同时覆盖立即失败和随后 EOF，要求两种情况均无 PCM 回调、限时结束、无遗留子进程。复跑 15/15。旧的同步返回值假设未在仿真中成立。

## 每项测试实际证明的内容

| 套件 | 检查点 |
|---|---|
| [基础组件](../test/unit/portable_tests.cpp) | FIFO、超时、关停唤醒、清空与复用、环形回绕、补零和窗函数、预加重与 VAD、时钟阈值、统计重置。Release 也执行显式检查。 |
| [运行时](../test/unit/runtime_tests.cpp) | 零容量、回调重入、clear 唤醒、分段字节、自然 EOF、重启、并发停止、回调停止、子进程回收。 |
| [解码](../test/integration/decoder_tests.cpp) | 合成 48 kHz 双声道 WAV，含奇数长度扩展块，验证 16,000 个单声道采样的数值。缺失、空、截断、乱码和非法采样率均应失败。 |
| [媒体](../test/integration/media_tests.cpp) | 实际 Mel 回调的时间、数量、长度和数值范围。16.12 秒应得 403 帧，旧浮点上取整可达 404。另测模型移动与失败、BGR 与频带布局、ncnn 无权重 Crop 图、六帧 AVI 写入并逐帧回读。 |
| [管线](../test/integration/pipeline_tests.cpp) | 缺模型失败后重新启动。临时 Crop 图、未训练的 dlib 预测器和纯色无脸输入驱动真实管线，确认写出一帧回退图且成功合成计数为 0。 |
| [CLI](../test/integration/cli_contract.py) | 真程序拒绝过短音频、缺失预测器，单帧基准拒绝非法次数和缺权重。 |
| [端到端脚本](../test/integration/verify_benchmark.py) | 3 组 13 次替身调用，FFmpeg 合成测试流，覆盖非零退出、空或损坏文件、漏音轨、错误计数、时长不符、超时与后代清理。没有运行真实人像推理。 |

## 覆盖率

GCC 14.2 和 gcovr 8.9，在新的 Debug 构建目录中运行 CTest。过滤范围为项目 src 与 include，含两个 CLI 和 SDK 库，排除依赖、示例、测试文件及 Python、Shell。模板实例化及编译器生成分支会影响分母。基线没有同口径原始记录，不能计算提升幅度。

| 口径 | 命中 / 总数 | 比例 |
|---|---:|---:|
| 可执行行 | 1,504 / 2,678 | 56.2% |
| 函数 | 237 / 354 | 66.9% |
| 分支 | 1,051 / 4,100 | 25.6% |

| 文件 | 已执行行 / 可执行行 |
|---|---:|
| src/audio/audio_loader.cpp | 87 / 90 |
| src/audio/audio_buffer.cpp | 94 / 99 |
| src/audio/ffmpeg_pulse_capture.cpp | 93 / 101 |
| src/audio/audio_process.cpp | 214 / 258 |
| src/core/pipeline.cpp | 116 / 187 |
| src/model/inference_process.cpp | 136 / 407 |
| src/video/render_process.cpp | 77 / 159 |
| src/main.cpp | 30 / 125 |
| src/main_realtime_pulse.cpp | 0 / 85 |

待补的重点是实际人脸对齐、成功合成后的逆变换与遮罩质量、真实音频回放和实时入口。独立 FaceAligner、FaceMaskGenerator、ImageLoader 和 MuseTalk 源文件在本轮均为零行命中。没有对每个测试示例逐一运行的声明。

## 复跑

先按 [中文 README](../README.zh-CN.md) 配置依赖。下列命令从仓库根目录执行，选择新的构建目录，防止旧 gcda 数据累计。

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON -DDH_BUILD_BENCHMARKS=ON
cmake --build build --parallel 2
(cd build && ctest -N && ctest --output-on-failure)
./build/bin/audio_process_test
ldd build/bin/digital_human_app

cmake -S . -B build-cov -DCMAKE_BUILD_TYPE=Debug -DBUILD_TESTING=ON \
  -DCMAKE_CXX_FLAGS="--coverage -O0 -g1"
cmake --build build-cov --parallel 2 --target portable_tests runtime_tests decoder_tests \
  pipeline_tests media_tests digital_human_app inference_benchmark digital_human_realtime_pulse_app
(cd build-cov && ctest --output-on-failure)
python3 -m gcovr --root "$PWD" --filter 'src/' --filter 'include/' \
  --json-summary build-cov/summary.json --txt build-cov/coverage.txt build-cov
```

两个检测器应在不同目录编译。若系统支持 LSan，请另做启用泄漏检查的运行。下面复现的是本次受限环境的设置。

```bash
set -e
for sanitizer in address,undefined thread; do
  dir="build-san-$sanitizer"
  cmake -S . -B "$dir" -DDH_BUILD_SDK=OFF -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Debug \
    -DCMAKE_CXX_FLAGS="-O1 -g1 -fsanitize=$sanitizer -fno-sanitize-recover=all -fno-omit-frame-pointer -fno-pie" \
    -DCMAKE_EXE_LINKER_FLAGS=-no-pie
  cmake --build "$dir" --parallel 2
  (cd "$dir" && ASAN_OPTIONS=detect_leaks=0 ctest -L component --output-on-failure)
done
```

ARM64 交叉编译、仿真及板上长测见 [ARM 指南](ARM.md)。需要模型的测试请依照[基准方法](performance_baseline.md)，不要把缺少输入的非零返回记作推理通过。
