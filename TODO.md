# 任务看板

更新于 2026-12-27（Asia/Shanghai）。`codex/cloud-foundation` 从 `6bf683d0a290b20945bfac9ee5742a106d576e23` 同步云端私有 API 的可发布源码、测试和部署说明。保留 Wav2Lip CPU 作为计算路径，停止本机计算服务及独立 Worker 的后续开发，服务端已有协议继续保留。

本次同步核验见 L-019。线上历史验收见 L-011 和[验收记录](docs/cloud-foundation-2026-10-02.md)。T-001 至 T-108 和 L-004 仅保留历史背景。

## 状态说明

- `DONE`：已实现并完成验证
- `IN_PROGRESS`：当前有人正在修改
- `READY`：依赖已满足，可以领取
- `BLOCKED`：有明确外部阻塞
- `PARKED`：暂缓，不得擅自启动

## 全局锁

当前没有活跃代码锁。领取任务前必须把任务改为 `IN_PROGRESS`，填写 Agent、分支和文件范围。

锁格式：

```text
T-XXX | owner=<name> | branch=<branch> | status=IN_PROGRESS
files: <具体文件或目录>
started: <时间>
```

## 已完成

| ID | 模块 | 状态 | 结果 |
|---|---|---|---|
| T-001 | C++ 服务端融合 | DONE | 音频、模型、Pipeline、渲染和测试已合入 `main` |
| T-002 | Docker 构建 | DONE | Ubuntu 22.04 容器完整 CMake 构建通过 |
| T-003 | Pipeline 配置 | DONE | 线程数、FP16/Vulkan、锐化和 light mode 可配置 |
| T-004 | 统一基础抽象 | DONE | `FrameContext`、`ModelBackend`、`PipelineConfig` 已建立 |
| T-005 | 单帧性能基准 | DONE | 输出平均/最小/最大耗时和 FPS |
| T-006 | 端到端基准脚本 | DONE | 采集墙钟、首帧、阶段耗时、RSS、队列和 JSON |
| T-007 | 展馆原型 | PARKED | React/Vite 原型已提交，等待视觉方向确认 |
| T-008 | Git 同步 | DONE | 当前融合版本已推送到 GitHub `main` |

## 当前优先级

| ID | 模块 | 状态 | 目标 | 文件范围 |
|---|---|---|---|---|
| T-101 | dlib SIGILL 排障 | READY | 找到完整应用触发非法指令的依赖或编译选项 | `docker/`, `CMakeLists.txt`, `src/core/face_detector.cpp`, `scripts/` |
| T-102 | 真实 30 秒基准 | BLOCKED | 在 T-101 完成后获得端到端基线 | `scripts/run_e2e_benchmark.sh`, `docs/` |
| T-103 | 阶段级计时 | READY | 音频、检测、对齐、融合、编码统一输出指标 | `src/audio/`, `src/core/`, `src/video/`, `include/core/performance_metrics.h` |
| T-104 | 动态视频跟踪 | READY | 单人检测、跟踪、重检测和丢失恢复 | `include/core/frame_context.h`, `src/core/`, `src/model/inference_process.cpp` |
| T-105 | Wav2Lip 后端统一 | READY | 将现有 Wav2Lip 接入 `ModelBackend` | `include/model/`, `src/model/`, `include/core/pipeline.h` |
| T-106 | MuseTalk 完整后端 | BLOCKED | 等待 VAE、音频编码器和完整模型资源 | `src/core/musetalk_engine.cpp`, `src/model/` |
| T-107 | FastAPI 任务服务 | READY | 样本、任务状态、结果和指标 API | 新增 `server/` |
| T-108 | Docker Compose 部署 | READY | Nginx、FastAPI、SDK 服务统一启动 | `docker/`, 新增 `docker-compose.yml` |

## 领取规则

1. 优先领取 `READY` 且依赖已满足的任务。
2. `BLOCKED` 任务必须先写清阻塞证据，不得通过假数据标记完成。
3. 动态跟踪依赖 `FrameContext`，MuseTalk 依赖完整模型契约，API 服务依赖稳定的任务输出格式。
4. 同一时间只允许一个 Agent 修改同一任务的锁定文件。
5. 子任务完成后更新本表，并附测试命令和结果。

## 推荐执行顺序

```text
T-101 dlib SIGILL
  -> T-102 真实 30 秒基准
  -> T-103 阶段级计时
  -> T-104 动态视频跟踪
  -> T-105 Wav2Lip ModelBackend
  -> T-106 MuseTalk
  -> T-107 FastAPI
  -> T-108 Docker Compose
```

## 暂缓事项

- 前端视觉和页面细节：等待产品方向审批后再修改 `web/`。
- 多人脸、复杂姿态、遮挡恢复：单人动态视频稳定后再做。
- 公网部署和上传安全策略：API 服务跑通后再做。

## L-004 云端 API 迁移与联调

L-004 | owner=codex/root | branch=codex/cloud-api-integration | status=BLOCKED
files: include/core/performance_metrics.h, src/model/inference_process.cpp, include/model/wav2lip_backend.h, src/model/wav2lip_backend.cpp, server/README.md, server/__init__.py, server/app.py, server/requirements.txt, docker/nginx/default.conf, docker/server.Dockerfile, docker-compose.yml, docs/deployment.md, TODO.md, docs/cloud_api_validation.md, ARCHITECTURE.md
started: 2026-10-01 Asia/Shanghai

用户已授权迁入现有开发副本必要改动、验证后推送功能分支并通过 PR 审查；不迁入 FaceTracker，不合并 main。模型、样本、构建及任务结果不提交。

Additional L-004 files: .gitignore, .dockerignore, tests/test_server.py (runtime exclusions and API failure verification).

Migration/build/API internal checks complete; file locks released. L-004 remains BLOCKED for local-client access and visual acceptance; see docs/cloud_api_validation.md. No production/public deployment or main merge.

## L-011 Cloud foundation (2026-10-02)

L-011 | owner=codex/root | branch=codex/cloud-foundation | status=DONE
files: server/app.py, server/auth.py, server/remote_tasks.py, tests/test_server.py, tests/test_api_foundation.py, tests/test_remote_tasks.py, tests/test_server_cwd.py, docker-compose.yml, scripts/check_health.py, scripts/cloud_smoke.py, scripts/protocol_smoke.py, scripts/cloud_stack.sh, server/README.md, docs/deployment.md, docs/cloud-foundation-2026-10-02.md, ARCHITECTURE.md, TODO.md
started: 2026-10-02 Asia/Shanghai
dependency: private deployment and restricted tunnel configuration
acceptance: auth, bounded queue, durable lease, upload validation, regression tests, real CPU output, client HTTP validation; no false GPU acceptance

验收：57 个 Python 测试全通过，零跳过（3.939s）；单 API 容器 dh-foundation-api-1 healthy，仅监听 127.0.0.1:8080。Windows 经受限 SSH 隧道的真实 CPU 任务已完成、下载、全片解码及两端 SHA256 一致。GPU 协议任务验证重启持久化、领取/续租/输入下载与错误拒绝后明确回报 failed，仅用于协议验证。

记录：本轮复用父工作区 CPU 构建，修复每任务 cwd 与 dlib 模型绝对路径；未修改 C++，未运行或声称 CTest 通过。L-004 的本机私有访问阻塞已解除；没有开放公网 API。完整动态质量、WSL 到业务入口、真实 MuseTalk Worker、正式性能基线、备份恢复演练尚未验收。详细命令、产物、风险与回退见验收记录。文件锁已释放。

## L-019 云端版本同步（2026-12-27）

L-019 | owner=codex/root | branch=codex/cloud-foundation | status=DONE
files: server/, scripts/, tests/, docker-compose.yml, docs/deployment.md, docs/cloud-foundation-2026-10-02.md, ARCHITECTURE.md, TODO.md
started: 2026-12-27 22:50 Asia/Shanghai

- 逐文件比对云端变更。服务、脚本、测试与 Compose 文件内容保持一致。文档隐去环境标识和真实任务编号，个人计划、凭据、模型、媒体、构建与运行状态未纳入快照。
- 在隔离的 CPU 容器中按 `docker/server.Dockerfile` 的固定版本运行 `python3 -m unittest discover -s tests -p 'test_*.py' -v`，57 项全通过，零跳过。Compose v2 的 `config --quiet` 与 `bash -n scripts/cloud_stack.sh` 通过。
- 以 Release 配置从 `/workspace` 重建 `.docker-build` 下的 `digital_human_app`，程序与核心动态库的 SHA-256 分别匹配部署产物。`ctest -N` 为 0 项，未获得 CTest 测试覆盖。
- 使用本地 3 秒、16 kHz 单声道替代样本，在无外网的独立容器中运行 `scripts/cloud_smoke.py --render`。鉴权、查询和下载通过，FFmpeg 完整解码通过，视频为 512×512、75 帧、H.264，音频为 AAC。此核验不代表云端耗时或主观质量。未重启或改写云端服务。
