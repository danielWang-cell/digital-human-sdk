# Digital Human SDK 系统架构

## 云端 Wav2Lip CPU 服务

2026-12-27 同步说明。当前计算路径为云端 Wav2Lip CPU。保留已有的远程任务协议以兼容现有 API，本机计算服务与独立 Worker 的开发、优化计划已停止。下方验收数据来自 2026-10-02。

API 源码只读挂载。构建产物、模型和预制输入来自 `DH_RUNTIME_ROOT`，与源码分离。启动前须准备不会覆盖既有文件的嵌套挂载点。详见[部署说明](docs/deployment.md)。

当前 Compose 只有一个 API 服务、一个 Uvicorn 进程，发布 `127.0.0.1:8080:8000`；没有 Nginx 或公网 API 入口。Windows 经专用受限 SSH 隧道访问 `127.0.0.1:18080`，专用 SSH 远端命令为 `false`。客户端和 Worker 使用独立应用 token，SSH 授权不替代业务鉴权。

```text
Windows HTTP 客户端 → 私有 SSH 隧道 → 云端回环 API
  ├── /api/tasks → 单线程执行 C++ Wav2Lip CPU → 状态 / 指标 / MP4
  └── /api/gpu/tasks → SQLite 任务队列
                         ↑ Worker 出站领取 / 心跳 / 上传 / 完成
                         └── 兼容接口，未随本仓库部署 GPU 推理端
```

CPU 状态使用 `tasks.json`，API 重启将原排队/运行任务标记失败。GPU 队列使用 SQLite 事务原子领取，租约 120 秒，建议 30 秒心跳；最多 3 次领取尝试，过期 token 不能接受或发布结果。GPU 任务和有效租约可跨 API 重启保留。上传上限 128 MiB，须通过 MP4 音视频解码检查，再显式完成后才可下载。两类任务共享持久化状态卷，不相互静默回退。

`/api/health` 只表示进程响应；鉴权后的 `/api/ready` 表示 CPU 文件资源就绪，均不证明推理质量或真实 GPU Worker 可用。详细接口见 [server/README.md](server/README.md)。

**本轮验证：** 云端 57 个测试全部通过、零跳过，`dh-foundation-api-1` 为 healthy。Windows 经 `127.0.0.1:18080` SSH 私有入口提交的 CPU 任务已完成，输出 30.040 秒、512×512、751 帧、H.264/AAC；云端 FFmpeg 完整解码退出 0，本机与云端 SHA256 一致。每任务可写工作目录和 dlib 绝对模型路径修复已由该真实任务验证，临时媒体属于任务产物，不写入只读源码或构建目录。

GPU 协议任务已验证重启持久化、领取续租、输入下载、角色拒绝、Unicode 租约 409、损坏 MP4 拒绝和未上传结果时拒绝完成，最后显式调用 fail 结束。它仅验证协议，真实 MuseTalk Worker 尚未实现。CPU 视频仅完成抽帧检查，整段动态口型与音画同步未获完整人工验收。详见[本轮验证记录](docs/cloud-foundation-2026-10-02.md)。

任务终态和成功结果保留在命名卷，当前没有自动 GC；采用人工容量检查、明确保留范围和停服整卷备份。局部无效上传处理不代表已实现完整结果生命周期管理。模型、凭据、构建和运行产物不提交 Git。

## 历史记录：API integration branch (2026-10-01)

> 以下为原集成分支记录；无鉴权、没有远程 Worker 协议和代理部署的描述已被上方当前状态取代，不能作为本轮操作说明。

The `codex/cloud-api-integration` branch migrates the existing development
copy's Wav2Lip backend, stage metrics, FastAPI sample task service and Compose
configuration. FaceTracker changes are not part of this branch.

`POST /api/tasks` accepts only `sample_id=default`. A single executor runs the
local C++ renderer; task status and output are persisted. Renderer processes
start in a separate process group so timeout terminates FFmpeg descendants.
Queued/running task records become failed after API restart.

The default proxy binds to loopback. This service has no authentication or
remote Worker claim/heartbeat/result upload protocol. See `docs/deployment.md`
for build/resource requirements and `docs/cloud_api_validation.md` for evidence.
Historical baseline descriptions below predate this integration branch.

## 业务目标

> 从本节至文末保留更早架构基线和演进设想。旧的“当前”“尚未实现”、SIGILL、MuseTalk 资源和 API 状态不是本轮验证结果；以顶部当前状态及对应验收记录为准。

系统将静态照片或视频中的人脸与音频特征结合，生成嘴型同步的数字人视频。当前实现优先支持 CPU、单人、静态图片加音频和 Wav2Lip；动态视频、MuseTalk 和在线任务服务按阶段接入。

## 历史基线：运行边界

已支持：Linux/Docker、x86-64 通用编译、ncnn CPU Wav2Lip、16 kHz 音频处理和 Mel 特征、dlib 68 点人脸关键点、静态人脸缓存、实时预览、离线输出和 FFmpeg 音视频合并。

当前限制：

- 动态视频跟踪尚未生产化。
- MuseTalk 目前只有 UNet 探索代码，尚未接通 VAE 和真实音频编码。
- 完整应用在当前容器中曾触发 dlib `SIGILL`，端到端基准需先完成兼容性排障。
- API、上传任务和公网部署尚未实现。

## 总体数据流

```text
图片/视频 + 音频
       │
       ├── 音频加载/重采样 → 分帧 → Mel 特征 → AudioFeature
       │
       └── 视频解码/图像输入 → 检测 → 关键点 → FrameContext

AudioFeature + FrameContext
       │
       ├── FaceInput / 对齐 / mask
       ├── ModelBackend
       │       ├── Wav2Lip（实时、CPU 优先）
       │       └── MuseTalk（离线、高质量）
       ├── InferenceResult
       ├── 嘴部融合与细节回填
       ├── PTS 调度和队列反压
       └── RenderProcessor → FFmpeg → 输出视频
```

## C++ 模块依赖

```text
Pipeline
 ├── ThreadSafeQueue<InferenceTask>
 ├── AudioPlayer / AudioProcessor
 ├── InferenceProcessor
 │    ├── InputProcessor
 │    ├── ModelInference / ncnn::Net
 │    ├── FaceDetector / dlib
 │    ├── FaceAligner
 │    └── OutputProcessor
 ├── FrameScheduler
 └── RenderProcessor / FFmpeg
```

### Audio

- `AudioLoader`：FFmpeg 解码和重采样。
- `AudioFramer`：音频分帧和窗口处理。
- `AudioMelFeatureExtract`：生成 Wav2Lip 所需 Mel 特征。
- `AudioPreprocessor`：音量、预加重和 VAD 等预处理。
- `AudioPlayer`：实时模式下提供音频时钟。

### Face 与 FrameContext

`FrameContext` 是 Wav2Lip、MuseTalk 和动态跟踪共享的帧级数据对象，包含原始帧、帧号、PTS、人脸框、关键点、对齐矩阵、逆矩阵、嘴部 ROI、mask 和跟踪状态。

静态图片模式可缓存检测结果、对齐结果、人脸输入张量和嘴部 mask；动态视频模式必须按帧更新会变化的字段。

### ModelBackend

上层模型契约由 `AudioFeature`、`FaceInput`、`InferenceResult` 和 `ModelBackend` 组成。Wav2Lip 和 MuseTalk 应在该接口下被任务级选择，不能在每帧之间频繁切换。

## Pipeline 生命周期

```text
构造 → 配置 PipelineConfig → 加载模型和关键点资源
  → 启动音频/推理/渲染线程 → pushTask / pushAudioData
  → 队列调度、推理、融合、渲染 → stop / 释放资源
```

`PipelineConfig` 当前控制 ncnn 线程数、Vulkan、FP16、light mode、锐化开关和锐化强度；后续可扩展队列大小、检测间隔和跟踪阈值。

## 队列和时序

- 输入任务进入推理队列，推理结果进入渲染队列。
- 离线模式保留完整帧序列。
- 实时预览模式可以清理旧渲染帧，只保留较新的结果。
- `pts_ms` 是音频和视频同步的主要时间基准。
- 队列积压必须进入性能指标，不能只依赖日志判断。

## 性能指标

基线至少记录音频特征、检测与对齐、单帧推理、融合、编码、首帧延迟、端到端墙钟时间、峰值 RSS、推理队列和渲染队列最大长度。单帧 benchmark 和端到端 benchmark 位于 `examples/` 与 `scripts/`；单帧结果不能替代真实视频端到端结果。

## 历史设计：模型策略（静默回退已废止）

> 下方回退分支仅作历史保留。本轮 CPU/GPU 端点明确区分，MuseTalk Worker 不可用时保持等待或报告失败，不静默替换模型。

```text
realtime / CPU / low_latency -> Wav2Lip
offline / quality_first      -> MuseTalk
MuseTalk 资源不完整          -> 回退 Wav2Lip
```

MuseTalk 完整接入必须具备音频编码器、VAE encoder、UNet、VAE decoder 和明确的输入输出尺寸契约。现有 UNet 探索代码不能作为生产后端。

## 服务层演进

后续服务层建议分为：

```text
FastAPI
 ├── /api/samples
 ├── /api/tasks
 ├── /api/tasks/{id}
 ├── /api/metrics
 └── /assets/results
```

第一版 API 使用预制样本和已有输出；上传、任务队列、文件限制、清理策略和公网安全在核心链路稳定后加入。

## 版本与部署

- `main`：当前融合开发基线。
- `master`：同步前的历史版本，仅供对照。
- Docker 镜像：`weijhang/digital-human-env:ubuntu22.04-cpu-v1.0`。
- 运行时模型放在本地 `models/`，不提交 Git。
- 构建目录、日志、视频、音频、前端依赖不提交 Git。

## 变更原则

涉及公共数据结构、线程生命周期、PTS、模型输入输出或队列行为的改动，必须同时更新本文件和 `TODO.md`，并在 Docker 中完成至少一次构建和相关测试。
