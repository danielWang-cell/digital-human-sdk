# 云端任务 API

单进程 API 提供云端 Wav2Lip CPU 任务与远程 GPU 任务协议。2026-12-27 起，主线使用云端 CPU，停止独立本机 Worker 的开发与优化。保留的 GPU 协议需要外部执行端，当前没有随仓库提供的 MuseTalk 计算服务。

2026-10-02 云端验收中 **57 个测试全部通过、零跳过**，`dh-foundation-api-1` 为 healthy。Windows 经 `127.0.0.1:18080` SSH 私有入口提交的真实 CPU 任务已完成；输出为 30.040 秒、512×512、751 帧、H.264/AAC，云端 FFmpeg 完整解码退出 0，本机与云端 SHA256 一致。可写任务目录和 dlib 绝对模型路径修复已在该任务中验证。

真实 API 的 GPU 协议任务验证了重启持久化、领取、续租、输入下载、角色拒绝、Unicode 租约返回 409、损坏 MP4 拒绝和未上传结果时拒绝完成；最后显式调用 fail 结束，属于协议测试。视频质量仅做抽帧检查，未完成整段人工口型与音画同步验收；真实 MuseTalk Worker 尚未实现。详见[本轮验证记录](../docs/cloud-foundation-2026-10-02.md)。

## 入口与鉴权

Compose 仅发布 `127.0.0.1:8080:8000`，没有 Nginx 服务或公网 API 入口。Windows 经受限 SSH 隧道访问 `http://127.0.0.1:18080`，操作见[部署说明](../docs/deployment.md)。

- `GET /api/health` 无需鉴权，只返回 `{"status":"ok"}`，表示进程能响应。
- 客户端使用 `Authorization: Bearer <API token>`；Worker 使用独立的 `Authorization: Bearer <Worker token>`，两个角色不能互换。
- 两个 token 必须不同且各不少于 32 个字符；部署从 Docker secret 文件读取，不放入命令参数、日志或 Git。
- `GET /api/ready` 需要客户端鉴权，返回 `ready` 与资源检查 `checks`。文件资源就绪不代表实际推理、视频质量或 GPU Worker 可用。

## 客户端接口

| 方法与路径 | 请求或含义 |
|---|---|
| `GET /api/ready` | 检查 CPU renderer、预制输入和模型文件 |
| `GET /api/samples` | 预制样本及其资源可用状态 |
| `POST /api/tasks` | JSON `{"sample_id":"default"}`，创建云端 Wav2Lip CPU 任务 |
| `GET /api/tasks/{task_id}` | CPU 任务状态 |
| `GET /api/tasks/{task_id}/result` | 下载已完成的 CPU 任务视频 |
| `GET /api/tasks/{task_id}/metrics` | CPU 任务记录的阶段指标 |
| `POST /api/gpu/tasks` | JSON `{"sample_id":"default"}`，创建远程 GPU 任务 |
| `GET /api/gpu/tasks/{task_id}` | GPU 状态；不暴露租约 token 或服务器路径 |
| `GET /api/gpu/tasks/{task_id}/result` | 下载已完成的 GPU 任务视频 |

当前输入仅来自服务器配置的 `default` 样本，没有任意客户端输入上传或任意路径推理接口。CPU/GPU 使用独立端点；GPU Worker 离线时不会静默改用 Wav2Lip。

CPU 任务由单个执行线程调用 C++ renderer，运行超时 300 秒，不含排队时间。API 重启时原 `queued/running` CPU 记录标记失败。CPU 活跃任务限制为 4 个，GPU 活跃任务限制为 1000 个，达到限额返回 429。

## GPU Worker 协议

Worker 主动出站访问 API，不要求家庭网络入站端口。以下端点均需要 Worker token。

| 方法与路径 | 请求或含义 |
|---|---|
| `POST /api/worker/claim` | JSON `{"worker_id":"worker-1"}`；空队列返回 JSON `null`，否则返回任务、`lease_token`、`lease_expires_at` 和输入 URL |
| `GET /api/worker/tasks/{task_id}/inputs/{kind}` | `kind` 为 `face` 或 `audio`；请求头含 `X-Worker-ID`、`X-Lease-Token` |
| `POST /api/worker/tasks/{task_id}/heartbeat` | JSON 含 `worker_id` 和 `lease_token` |
| `PUT /api/worker/tasks/{task_id}/result` | 直接上传 MP4 字节，`Content-Type: video/mp4`，带上述两个租约请求头 |
| `POST /api/worker/tasks/{task_id}/complete` | JSON 含 `worker_id` 和 `lease_token`；必须先上传合格结果 |
| `POST /api/worker/tasks/{task_id}/fail` | JSON 含 `worker_id`、`lease_token`、非空 `error`；错误文本最多 1024 字符 |

`worker_id` 长度为 1–64，只允许字母、数字、下划线、点和连字符，并以字母或数字开头。租约 token 应原样传回。

SQLite 事务保证多个 Worker 原子领取。每次领取授予 **120 秒租约，建议每 30 秒心跳**；推理和上传期间继续续租。过期租约最多重新领取至第 3 次尝试，第 3 次过期后失败；显式 `/fail` 直接进入终态。过期状态在创建、领取或查询 GPU 任务时整理，没有独立后台扫描器。

上传上限 **128 MiB**，服务逐块计数。空文件、超限、错误媒体类型、没有可解码音视频的 MP4 均被拒绝；媒体检查超时 15 秒。验证后再次检查租约，过期 token 不能接受或发布结果。上传成功只保存候选结果，任务仍为 `running`；`complete` 后才允许客户端下载。同一归属重复完成是幂等操作，已完成结果不能被后到上传覆盖。

常见响应：401 为角色凭据错误；409 为租约或状态冲突；413 为超限；415 为媒体类型错误；422 为输入或媒体校验失败；429 为活跃队列已满；503 为鉴权配置、资源或验证器不可用。租约失效后不得继续提交旧执行结果。

## 保留与验证

`task-state` 命名卷保存 CPU 的 `tasks.json`、GPU 的 `gpu-tasks.sqlite3` 和产物。GPU 排队任务和有效租约可以跨 API 重启保留，超期后按上述规则处理。

任务终态记录保留。**当前没有自动 GC 或成功结果保留期限**；采用人工保留、定期检查容量、按需停服备份。成功结果及状态记录在用户确认清理前保留。失效租约对应的已接受结果在状态事务提交后删除；`cleanupUploads()` 可显式回收中断上传，保留活跃租约和完成结果，命令见部署说明。这不等于完整状态卷已自动清理。

不要执行 `docker compose down -v`，也不要在线单独复制 SQLite 文件作为完整备份。停止服务后备份整个状态卷，校验备份可读取，再启动并抽查已完成任务。凭据另行受限备份，模型和媒体不进入 Git。

从云端源码目录运行 `bash scripts/cloud_stack.sh test`，执行 `tests/test_*.py`。单元测试、真实媒体测试、部署健康、本机隧道请求、真实推理和主观质量分别验收；未执行的项目标记未验证。启动准备与 CPU 冒烟命令见[部署说明](../docs/deployment.md)。
