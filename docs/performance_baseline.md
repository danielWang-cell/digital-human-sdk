# 性能基准与判定标准

[验证记录](validation.md) · [架构图](../ARCHITECTURE.md) · [ARM64 验收](ARM.md)

## 1. 已实测的无模型组件

2026-12-28，Debian 13 x86-64 共享执行环境，CPU 列表显示 AMD EPYC 9V74，进程可见 9 个逻辑 CPU。GCC 14.2，Release，通用 x86-64，OpenCV 4.10。未绑核、未固定频率，未使用摄像头、麦克风或学习权重。测量的是分支代码，未做版本间提速比较。

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DDH_BUILD_BENCHMARKS=ON
cmake --build build --target component_benchmark --parallel 2
for n in 1 2 3; do
  ./build/bin/component_benchmark 500 > "build/components-$n.csv"
done
```

[实现](../test/benchmark/components.cpp) 用单调时钟。每项预热 5 次，再测 500 批。表中各列依次给出第 1、2、3 轮的数值，单位均为 **微秒/次**。P50、P95 按批次平均时间排序，取向上取整的秩。批量计时会平滑单次尾延迟。

| 操作 | 每批次数 | 平均时间 | P50 | P95 |
|---|---:|---:|---:|---:|
| 16,000 点分帧与加窗 | 1 | 31.483 / 34.037 / 47.354 | 28.913 / 29.704 / 29.525 | 41.082 / 57.216 / 66.491 |
| 16,000 点复制和预加重 | 10 | 3.666 / 3.793 / 4.041 | 3.295 / 3.296 / 3.296 | 4.831 / 6.486 / 6.815 |
| 800 点单窗 Mel 提取 | 1 | 22.111 / 22.342 / 28.953 | 19.960 / 20.060 / 28.123 | 31.377 / 31.437 / 47.382 |
| 512 点环形缓冲写入再读出 | 100 | 0.0678 / 0.0780 / 0.0864 | 0.0620 / 0.0596 / 0.0831 | 0.0638 / 0.0604 / 0.0932 |
| 1,280 个 float 复制入队再出队 | 100 | 0.0965 / 0.0982 / 0.1585 | 0.0934 / 0.0930 / 0.1534 | 0.0946 / 0.0941 / 0.1620 |

分帧器使用独立 AudioFramer 的 25/10 ms 参数并补零至 99 帧。真实音频主路径使用 50/12.5 ms。Mel 项只计单窗 extract。队列两项是单线程、无竞争、可复用内存的往返。轻量构建只运行四个标准库组件，跳过 Mel。上述时间不能相加预测视频吞吐，第三轮延迟上浮也不足以证明热降频。

## 2. Wav2Lip 单帧，待提供权重

```bash
BUILD_DIR="$PWD/build" ./scripts/run_benchmark.sh "$PWD/models" 50
```

[单帧程序](../examples/inference_benchmark.cpp) 读真实模型并使用固定输入，音频值为 0.5，图像值为 0。加载器尝试一次预热，单帧程序再执行一次检查并重置统计。记录 50 次成功的 `extract("out0")`，输出平均、极值、P50、P95、输出形状与平均耗时倒数。期望 96×96×3。倒数 FPS 不包含特征、检测、张量准备、融合、写文件和等待。缺权重已经验证为非零返回，本次无模型耗时。

## 3. 离线端到端，待真实样本

```bash
BUILD_DIR="$PWD/build" TIMEOUT_S=240 SAMPLE_MS=100 \
  ./scripts/run_e2e_benchmark.sh "$PWD/face.jpg" "$PWD/voice.wav" "$PWD/models" "$PWD/build/e2e"
```

[启动脚本](../scripts/run_e2e_benchmark.sh) 调用 [Python 标准库实现](../scripts/run_e2e_benchmark.py)。输入参数在切换目录前解析，每次运行独立生成日志、RSS 采样、MP4 和 JSON。预检缺输入或工具返回 2。启动后应用或验收失败返回 1，检查 JSON 中的 error、exit_code、timed_out 与 log。APP 可指定测试程序，正式采样时取消该变量，确认 app_override 为 false。

| 字段 | 如何解释 |
|---|---|
| validated | 进程成功，新 MP4 非空，两条流均可解码，submitted = inferred = 解码视频帧数 > 0，容器与双流时长相对源首音轨各自相差不超过 125 ms。源轨无时长则用容器。容差为本脚本验收选择，不能证明口型同步。 |
| wall_time_ms | 启动应用到退出，含调度及进程回收，不含事后 ffprobe。TIMEOUT_S 只限制应用，超时时终止同组子进程。每次探测另限 60 秒。 |
| decode_ms / pipeline_ms / ffmpeg_merge_ms | 解码、流水线创建至停止、合流三个区间。人脸诊断等开销在这些区间外，因此和不等于墙钟。 |
| first_frame_ms | 渲染模块启动至首个有效帧就绪，早于第一次写入。 |
| peak_app_rss_kb / peak_process_tree_rss_kb | 采样的应用与后代 RSS 峰值，单位 KiB。共享页可能重复，短峰可能漏记，结合 rss_samples 判断。 |
| max_task_queue / max_render_queue | CLI 约每 200 ms 输出的队列观测最大值。没有有效日志为 null，不能当作零积压。 |

固定同一 30 秒 PCM WAV、图片分辨率和模型摘要。先确认 750 帧、双流与口型变化，再分别比较缓存开关、线程数和分辨率，每组至少三轮。不要同时改两个变量。记录预热、CPU 频率、温度和后台负载。观察内存时可用 `/usr/bin/time -v` 对单进程交叉核对。候选热点包括全幅浮点遮罩和变换、批量 PCM 头删、视频编码与 watchdog 最长约 2 秒的轮询等待，均待实际负载剖析。
