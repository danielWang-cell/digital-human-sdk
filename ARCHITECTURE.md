# Digital Human SDK · 架构与数据流

[English overview](README.md) · [中文入口](README.zh-CN.md) · [基线审查](docs/review.md) · [验证记录](docs/validation.md)

**当前主路径**　C++17 进程读取一张静态正脸图和一条音频流，在 CPU 上为每个目标视频帧创建一次 Wav2Lip 推理任务。离线模式交付 MP4。实时模式用麦克风驱动窗口预览。下图只画实际调用关系，能否成功合成还取决于资源、后端与输入。

## 1. 进程和线程

```mermaid
flowchart TD
    File["离线 CLI · 首音轨"] --> Decode["AudioLoader · FFmpeg"]
    Pulse["实时 CLI · PulseAudio"] --> Capture["采集线程 · FFmpeg 子进程"]
    Decode --> Audio["AudioProcessor 线程 · PCM → Mel"]
    Capture --> Audio
    Photo["OpenCV 静态底图"] --> Callback["特征回调 · InferenceTask"]
    Audio --> Callback
    Callback --> TQ["任务队列 · 50"]
    TQ --> Infer["InferenceProcessor 线程"]
    Models["dlib 68 点与 ncnn 权重"] --> Infer
    Infer --> Adapter["PipelineFrameScheduler"]
    Adapter --> RQ["渲染队列 · 50"]
    RQ --> Renderer["RenderProcessor 线程"]
    Renderer --> AVI["离线 · 临时 AVI"]
    AVI --> Mux["FFmpeg 合流"]
    File --> Mux
    Mux --> MP4["H.264 与 AAC · MP4"]
    Renderer --> Window["预览 · OpenCV 窗口"]
```

两个入口分别是 [main.cpp](src/main.cpp) 和 [main_realtime_pulse.cpp](src/main_realtime_pulse.cpp)。它们创建音频处理器，回调在音频线程执行。[Pipeline::Impl](src/core/pipeline.cpp) 持有两个队列、模型、调度适配器、执行器以及检查积压的 watchdog。主入口没有调用独立的 `AudioFramer` 做特征分帧。实时示例关闭 AudioPlayer 时钟。

## 2. 一秒音频怎样产生 25 帧

| 边界 | 数据与约定 | 源码 |
|---|---|---|
| 音频源 | 离线首音轨解码并重采样至 16 kHz 单声道 S16，按 512 点分块转 float。采集端以小端 S16 读取，短读可跨样本。 | [解码](src/audio/audio_loader.cpp) · [采集](src/audio/ffmpeg_pulse_capture.cpp) |
| 频谱 | 800 点窗、200 点步长，预加重系数 0.97、Hamming 窗、DFT、80 个 Mel 频带，裁剪至 [-4,4]。 | [流式处理](src/audio/audio_process.cpp) · [Mel 提取](src/audio/audio_mel_feature_extract.cpp) |
| 时间轴 | 第 k 帧 PTS 为 40k ms。起始频谱索引为 floor(3.2k)，取 16 个时间步。展平下标为 freq × 16 + time。 | [分帧与尾部填充](src/audio/audio_process.cpp) |
| 任务 | `InferenceTask` 包含 pts_ms、1,280 个 float 和 BGR 底图。ncnn 形状均按宽 × 高 × 通道描述。 | [结构](include/core/pipeline.h) |
| 推理 | in0 为 16 × 80 × 1。in1 为 96 × 96 × 6，先遮挡嘴部的 BGR，再原 BGR，8 位输入归一化到 [0,1]。out0 为 96 × 96 × 3。 | [输入](src/model/input_processor.cpp) · [推理](src/model/model_inference.cpp) |
| 输出 | 逆仿射恢复人脸和 mask，羽化后回填细节。正常路径给渲染器的是已融合整帧，background 为空。 | [融合](src/model/inference_process.cpp) · [渲染](src/video/render_process.cpp) |

第一个无填充块需要 800 + 15 × 200 = 3,800 个样本，即 237.5 ms。每次交付 512 个样本时，要等第 8 块才齐。这个数字描述输入积累量。显示端还会受驱动缓冲、排队、推理和窗口刷新影响。

离线结束时，最后不足 16 步的窗口复用末个 Mel 向量。对可处理的 N 个样本，目标视频帧数是 `ceil(N × 25 / 16000)`。例如 16,000 点为 25 帧，16,001 点为 26 帧，257,920 点为 403 帧。若不足一窗，独立处理器可以退出且不产出特征，CLI 明确拒绝。

## 3. 生命周期与背压

```mermaid
sequenceDiagram
    participant Main as 离线主线程
    participant A as 音频线程
    participant I as 推理线程
    participant R as 渲染线程
    Main->>A: 输入音频并标记 EOF
    A->>I: 通过队列提交常规帧与尾帧
    A-->>Main: isDrained 为真
    Main->>Main: 检查任务与渲染队列
    Main->>I: 关闭任务队列并等待在途推理
    I->>R: 提交最后的渲染帧
    I-->>Main: join 完成
    Main->>R: 关闭队列并排空存量
    R-->>Main: join 完成并关闭写入器
    Main->>Main: 验收帧数后合流
```

| 行为 | 离线 | Pulse 实时预览 |
|---|---|---|
| 音频缓存 | 整段解码，原始输入队列没有硬上限 | 原始队列保留至多 20 个待处理块，满时丢旧块 |
| 任务入口 | 有界队列满时阻塞音频回调 | 回调看到队列已有 5 项时跳过新任务 |
| 渲染入口 | FIFO，排空后关闭文件 | 适配器先清旧结果再推入新帧 |
| 时间控制 | VideoWriter 按 25 FPS 写 mp4v AVI，主进程再合流 | 跳过音频时钟等待。示例加在 PTS 上的 320 ms 仅为标签偏移 |
| 完成信号 | 音频无后续提交、队列消费、线程 join、合流返回与产物验收 | SIGINT、采集 EOF、渲染窗口 ESC 或管线失效 |

[ThreadSafeQueue](include/utils/thread_safe_queue.h) 的 `pop(-1)` 立即返回，`pop(0)` 一直等到有数据或关闭，正值表示超时毫秒。shutdown 唤醒两侧等待者，拒绝新写入并允许读取剩余项。队列为空时仍可能有正在运行的推理。SDK 调用方要先停止生产并等待任务队列被取空，再调用 stop。直接 stop 不是通用的任务完成屏障。

## 4. 所有权和错误边界

- 传入 `cv::Mat` 时按只读快照使用。OpenCV 自有内存的浅拷贝共享像素。外部内存仍由调用者保活。原地修改同一存储时应关闭静态缓存，配置请在启动前完成。
- 静态缓存保留源图引用、矩阵、对齐图、六通道张量与 mask。重启时清空。新分配的同尺寸底图不会单凭尺寸命中。缓存命中仍需逆变换和整帧融合。
- `pushTask(const InferenceTask&)` 进入按值队列时会复制 Mel 向量。默认 50 张独立 1080p BGR8 图约占 297 MiB，另有浮点遮罩、模型和中间缓冲。尚未完成整条路径的分配剖析。
- Pipeline 持有 ncnn 网络，ModelInference 借用指针。独立 ModelLoader 的回调运行在加载线程，应在回调返回后才销毁所有者。重载前停止使用旧网络。
- 采集线程独占子进程和管道，EOF 后外部 stop 仍会 join。回调中发起 stop 仅请求停止。实时预览和麦克风需要在目标设备验收。
- 检测或推理失败可能输出底图。只有生成并融合的帧进入 `successfulFrames()`。CLI 比较预期、提交与成功数，再用参数数组启动合流。基准另外解码核验双流与帧数。两者都不能证明口型自然。

## 5. 已有接口与后续工作

[FrameContext](include/core/frame_context.h)、[ModelBackend](include/model/model_backend.h) 和 [PerformanceMetrics](include/core/performance_metrics.h) 是可继续接入的结构。当前 Pipeline 直接选 Wav2Lip。独立 [MuseTalk 实验](src/core/musetalk_engine.cpp) 未实现完整的音频编码和 VAE 流程。动态跟踪、多人脸、HTTP 任务服务及前端真实数据接入均无本次验收。后续优先核对真实素材、历史 SIGILL 和板端内存预算。

[基准方法](docs/performance_baseline.md) · [ARM64 验收](docs/ARM.md) · [设计追问](docs/design-questions.md)
