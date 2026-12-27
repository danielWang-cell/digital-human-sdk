# 数字人流水线的 15 个工程设计问题

以下问题按数据经过的顺序组织。源码链接固定到 [审查基线 b7bb409](https://github.com/danielWang-cell/digital-human-sdk/tree/b7bb4090aee0c99780b610cad2f7d1b2ac971577)，便于回看修改前的行为。文中的算例来自代码参数，实验建议需要另行执行。当前分支的验证情况见[验证记录](validation.md)。

## 一、从输入到模型

### 1. 收到一张图片和一段声音后，最先检查哪条调用链？

先找构建目标和入口。离线程序读取静态底图，把 PCM 分块交给 `AudioProcessor`。其回调组装 `InferenceTask`，推理线程将合成图交给渲染线程写出无声视频，主线程最后调用 FFmpeg 合流。实时程序也使用静态底图，音频来自 PulseAudio，结果送窗口预览。基线的离线入口自带 WAV 解析函数，流式特征计算由 `AudioProcessor` 自己分帧。仅凭仓库存在 `AudioLoader`、`AudioFramer` 无法证明入口使用了它们。

[两个可执行目标](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/CMakeLists.txt#L35-L48) · [离线 main](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/main.cpp#L139-L177) · [实时 main](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/main_realtime_pulse.cpp#L72-L114) · [合流](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/main.cpp#L203-L224)

### 2. 相同的 1 秒 WAV 为什么会产生不同数量的任务？

`parseWavToFloat` 跳过固定的 44 字节，再把余下数据按连续 16 位整数解释。多出的元数据会被当成样本。即使头部恰好 44 字节，48 kHz 双声道的 1 秒数据也有 96,000 个通道样本，按 16 kHz 单声道处理会被解释为 6 秒。验证时应分别检查容器、解码后的单声道采样数和目标视频帧数。尾部依靠 `-shortest` 截断无法修复中间的时间映射。

[parseWavToFloat](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/main.cpp#L37-L62) · [main 中的采样率](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/main.cpp#L146-L170) · [flushRemainingVideoFrames](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/audio/audio_process.cpp#L240-L248)

### 3. 25 FPS 每帧 40 ms，怎么和 12.5 ms 的 Mel 步长对齐？

16 kHz 下每窗 800 个采样点，步长 200。视频帧号从 0 开始，第 `k` 帧取 `floor(k × 3.2)` 开始的连续 16 个 Mel 向量。前六个起点为 0、3、6、9、12、16。若每次固定推进 3，25 次后会少走 5 个 Mel 步长，偏移 62.5 ms。首个完整特征块需要 `800 + 15 × 200 = 3800` 个样本，即 237.5 ms 的音频。512 点整块推送时，至少要收到第 8 块。这是输入要求，真实端到端延迟还取决于采集、排队、推理和显示。

[AudioProcessor 构造](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/audio/audio_process.cpp#L65-L78) · [processLoop 的索引换算](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/audio/audio_process.cpp#L355-L374) · [实时分块](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/main_realtime_pulse.cpp#L40-L44)

### 4. 张量元素数量都对，嘴型仍然异常，先查什么？

先查布局、数值范围和输入名。音频按 `freq × 16 + time` 展平，ncnn 宽 16、高 80、通道 1，Mel 值裁到 `[-4,4]`。人脸宽高均 96，前 3 通道是下半脸置零的 BGR，后 3 通道是原 BGR，各通道除以 255。基线头文件把图像范围写为 `[-1,1]`，实现是 `[0,1]`。可用单色图和仅一个非零频点的矩阵检查通道、遮挡区域与转置，再核对实际模型导出时的约定。

[InputProcessor 声明](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/include/model/input_processor.h#L22-L36) · [processImage / processAudio](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/input_processor.cpp#L45-L95) · [Mel 归一化](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/audio/audio_mel_feature_extract.cpp#L102-L127) · [infer_internal 的 in0、in1、out0](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/model_inference.cpp#L45-L64)

### 5. 检测成功、MP4 也可播放，为何可能全是静帧？

入口从参数指定目录加载关键点模型做诊断。推理器另外搜索环境变量及相对路径，基线未把该目录加入候选。找不到关键点时，构建缓存会失败并送出原图。即使缓存成功，模型提取失败也可能保留原图。用同一绝对模型路径在两个工作目录运行，分别记录预测器实际路径、推理成功数、回退数和已写帧数。再对有声片段抽查嘴部变化，避免把编码噪声算作有效口型。

[入口诊断](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/main.cpp#L86-L104) · [buildLandmarkCandidates](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L323-L341) · [关键点要求](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L448-L466) · [回退路径](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L608-L638) · [送渲染](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L738-L744)

### 6. 静态人脸缓存能省掉什么？切同尺寸图片会怎样？

可复用人脸框、仿射与逆仿射矩阵、96×96 裁剪、六通道张量和嘴部遮罩。基线用尺寸和类型判断命中，换成同规格的新照片时仍可能沿用旧脸的位置和张量。建议把缓存绑定到不可变素材版本，并在重启或更换素材时失效。验证方式是依次输入同尺寸、脸部位置不同的 A 和 B，比较 B 帧缓存开关两组输出。记录重建次数比仅比较平均耗时更有解释力。

[StaticFaceCache](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L261-L299) · [getFaceCacheForTask](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L557-L592) · [setStaticFaceCacheEnabled](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L750-L759)

## 二、跨线程的数据与退出

### 7. 为什么回调中用了 std::move，入队仍可能复制数据？

回调把 `vector<float>` 移进任务，随后 `pushTask(const InferenceTask&)` 把具名左值交给按值接收的 `push(T item)`，该边界会复制向量。最后一次移动只作用于队列自己的形参。普通 OpenCV 自有内存上的 `cv::Mat` 浅拷贝共享像素，同一份像素被并发修改仍有风险。若调用方用外部缓冲区构造 Mat，还需另外保证缓冲区寿命。先测拷贝量，再决定是否增加右值重载。

[离线回调](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/main.cpp#L139-L146) · [Pipeline::Impl::pushTask](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/core/pipeline.cpp#L229-L234) · [ThreadSafeQueue::push](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/include/utils/thread_safe_queue.h#L19-L38)

### 8. 为什么需要两个条件变量？shutdown 后还能取到数据吗？

生产者等待“有空间或关闭”，消费者等待“有数据或关闭”。持锁检查谓词可处理虚假唤醒，等待期间会释放互斥锁。关闭时两类等待者都要被唤醒。关闭后生产者返回失败，消费者仍能取走存量。`pop(-1)` 立即返回，`pop(0)` 持续等待直到有数据或关闭，正数表示毫秒超时。`reset()` 只重置关闭标记，队列内容由 `clear()` 单独处理。

[push / pop](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/include/utils/thread_safe_queue.h#L19-L77) · [shutdown / reset / clear](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/include/utils/thread_safe_queue.h#L82-L107) · [Pipeline::Impl::start](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/core/pipeline.cpp#L86-L99)

### 9. 推理变慢时，离线和预览如何取舍？

离线要求顺序与完整性，满队列会阻塞生产者。注意基线离线原始音频入口仍可积压。实时入口在任务队列已有 5 项时跳过新任务，渲染适配器则清掉待显示的旧帧，再压入新帧。两处丢弃方向不同。25 FPS 输入下，5 项相当于约 200 ms 的源视频内容，实际排队耗时取决于消费速率。应分别计数输入丢块、任务跳过和渲染丢帧，并观测显示帧年龄。

[pushRawAudio](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/audio/audio_process.cpp#L148-L166) · [实时回调](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/main_realtime_pulse.cpp#L85-L101) · [PipelineFrameScheduler::pushFrame](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/core/pipeline.cpp#L20-L49)

### 10. 两个队列同时为空，能证明文件已写完吗？

推理线程刚取出末帧、渲染线程尚未收到结果时，两个队列都可能为空。基线的额外 200 ms 等待只改变观测时机。应区分停止接收、输入源结束、处理完成、写入完成、编码器关闭和取消。正常离线结束可按生产顺序关闭队列、消费剩余工作并逐级 join。验收时刻意延迟末帧，检查已接受、已完成、回退、失败、已写数量以及最终可解码帧数。

[main 的结束判断](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/main.cpp#L179-L202) · [InferenceProcessor::Impl::processLoop](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L594-L607) · [Pipeline::Impl::stop](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/core/pipeline.cpp#L202-L227) · [RenderProcessor::Impl::stop](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/video/render_process.cpp#L64-L86)

### 11. 用原子变量把 running 设为 false，可以保证录音线程退出吗？

基线线程可能卡在阻塞读中。控制线程调用 `pclose`，工作线程也会在退出时关闭同一个局部句柄。若先遇到 EOF，工作线程会清除运行标记，控制线程可能跳过对仍可 join 的线程的回收。设计时让一个所有者负责读端关闭和子进程回收，通过可中断的等待机制发出停止请求。用“立即 EOF、无输出、正常供数、重复停止”四个场景验证有界退出与资源回收。

[FFmpegPulseCapture::stop](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/audio/ffmpeg_pulse_capture.cpp#L45-L67) · [captureLoop 读取](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/audio/ffmpeg_pulse_capture.cpp#L106-L127) · [退出清理](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/audio/ffmpeg_pulse_capture.cpp#L171-L184)

## 三、性能、可移植性与扩展

### 12. 只有嘴部在变化，为什么大图仍然昂贵？

基线每帧有两次底图克隆，生成图和遮罩逆变换到原图尺寸，浮点融合又包含整图模糊和高频回填。1920×1080 的一份三通道 float 图约 23.73 MiB。若 50 个渲染槽全装独立的 8 位三通道原尺寸图，仅像素就约 296.63 MiB。两者是容量估算。按分辨率分别测阶段耗时和 RSS，隔离每 25 个成功帧写 6 张调试图的开销，再评估只处理嘴部及羽化边缘的收益。

[processLoop 克隆](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L603-L615) · [逆变换与调试写盘](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L649-L735) · [blendRestoredFaceWithDetail](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L141-L183) · [队列容量](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/core/pipeline.cpp#L43-L50)

### 13. 如何解释单帧 FPS、首帧和端到端时间？

基线单帧程序使用常量张量，预热一次后计算 `1000 / 平均 extract 毫秒`，不含检测、融合或编码。首帧从渲染器启动计到获得可显示图，尚未写入视频。端到端应从进程启动计到成功生成并关闭文件，另报验证耗时。日志轮询的队列最大值和 RSS 会漏掉采样间的尖峰。端到端成功需同时核对退出码、产物新鲜度、音视频流、帧数、时长与推理成功数。

[基准 main](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/examples/inference_benchmark.cpp#L31-L58) · [extract 计时](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/model_inference.cpp#L61-L75) · [首帧起点](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/video/render_process.cpp#L52-L57) · [首帧终点](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/video/render_process.cpp#L175-L193) · [基线采样](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/scripts/run_e2e_benchmark.sh#L64-L110)

### 14. 为什么模型接口已经定义，仍不能声称有两个可用后端？

`ModelBackend` 定义了虚函数契约。基线 Pipeline 直接初始化 Wav2Lip，`initMuseTalk` 返回 false。独立 UNet 探索代码使用随机 latent、全零音频嵌入，成功路径返回原图副本。接入第二个后端前，需要补齐编码与解码、校验输入输出、实现可用性判断及任务级选择。验收测试应固定底图、变化音频，检查输出对音频变化有响应，并单独覆盖资源缺失的降级行为。

[ModelBackend](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/include/model/model_backend.h#L26-L32) · [Pipeline 选择](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/core/pipeline.cpp#L136-L149) · [initMuseTalk](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/model/inference_process.cpp#L386-L389) · [MuseTalkEngine::Impl::run](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/core/musetalk_engine.cpp#L99-L152)

### 15. 从 x86-64 到 ARM64，第一次上板要证明什么？

先验证目标架构和依赖。基线全局指定 `-march=x86-64`，交叉编译需按目标平台选择参数，并让 CMake 与 pkg-config 指向同一目标 sysroot。用 `file` 和 `readelf -h -d` 核对 ELF、动态依赖，再在目标机依次运行无模型测试、检测器、CPU FP32 推理和完整输入。发生 SIGILL 时保留故障 PC、所属共享库、反汇编和 CPU 特性，再决定重编哪个组件。基线 Dockerfile 构建 ncnn 时关闭 Vulkan，运行时开关无法补齐编译能力。

[编译选项](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/CMakeLists.txt#L4-L21) · [第三方依赖](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/CMakeLists.txt#L31-L65) · [ncnn 构建参数](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/docker/Dockerfile#L31-L45) · [Pipeline 模型加载顺序](https://github.com/danielWang-cell/digital-human-sdk/blob/b7bb4090aee0c99780b610cad2f7d1b2ac971577/src/core/pipeline.cpp#L120-L141) · [本分支 ARM 方案](ARM.md)
