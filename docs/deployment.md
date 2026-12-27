# 云端私有部署

更新日期：2026-10-02。本轮方案为单 API 容器，经 SSH 私有隧道访问；API 只绑定云端 `127.0.0.1:8080`。不部署 Nginx、不开放公网 API、不更改服务器全局 Docker 镜像代理。

**验证状态：57 个测试全部通过、零跳过，`dh-foundation-api-1` 为 healthy，Windows SSH 私有入口的真实 CPU 闭环已通过。** 视频质量仅做抽帧检查，未完成整段人工口型与音画同步验收；真实 MuseTalk Worker 尚未实现。完整证据见[本轮验证记录](cloud-foundation-2026-10-02.md)。旧的 [2026-10-01 验证记录](cloud_api_validation.md) 仅证明当时的代码与环境。

## 路径与配置

| 内容 | 云端位置 |
|---|---|
| API 源码 | 独立检出的 `codex/cloud-foundation` 目录 |
| 运行资源路径示例 | `/opt/dh-runtime`，须与源码目录分离 |
| CPU renderer | 资源根目录下 `.docker-build/bin/digital_human_app` |
| 模型 | 资源根目录下 `models/`，含 Wav2Lip param/bin 与 dlib 关键点权重 |
| 预制输入 | 资源根目录下 `face.jpg`、`test_audio_30s_sync.wav` |
| 私有运行配置 | 资源根目录下 `.cloud-foundation-runtime/compose.env` |
| 独立业务凭据 | 私有运行目录的 `secrets/api_token`、`secrets/worker_token` |
| 任务数据库、临时媒体与结果 | Compose 的 `task-state` 命名卷 |

`compose.env` 仅包含路径配置，不内联 token 值：

```dotenv
DH_RUNTIME_ROOT=/opt/dh-runtime
DH_SECRET_DIR=/opt/dh-runtime/.cloud-foundation-runtime/secrets
```

客户端和 Worker token 必须不同且各不少于 32 个字符，通过 Compose secrets 只读挂载为 `/run/secrets/api_token`、`/run/secrets/worker_token`。文件仅对授权账户可读，不打印内容、不放进 Git。

以下示例在 API 源码根目录执行。将 `DH_CLOUD_RUNTIME_DIR` 指向存有 `compose.env` 的私有目录。示例仅列出路径，不包含实际运行配置。

## 只读源码挂载的启动准备

源码以 `.:/workspace:ro` 挂入容器，真实构建、模型与输入由资源根目录分别覆盖挂载。嵌套挂载目标必须先存在于源码工作区，否则容器初始化可能在只读 `/workspace` 下创建目标失败。

启动前仅为不存在的目标创建空挂载点：目录 `.docker-build/`、`models/`、`.server-state/`，以及文件 `face.jpg`、`test_audio_30s_sync.wav`。**已有文件不覆盖、不截断**。挂载点忽略且不提交；真实资源仍在父目录，不复制模型、二进制或媒体进代码分支。

`cloud_stack.sh start` 已包含幂等挂载点准备。启动负责人仍须确认上述目标按类型存在，且资源根目录中存在真实文件；空挂载点不算资源通过，脚本修改本身也不代表实际容器启动通过。

CPU renderer 的临时媒体（包括 `temp_silent.avi`）、日志和结果位于状态卷内每任务的可写目录，不能写入只读源码或构建目录。任务工作目录和 dlib 绝对模型路径修复已通过下述真实 CPU 任务验收。

## 启停、日志和测试

在云端源码目录执行：

```bash
export DH_CLOUD_RUNTIME_DIR=/opt/dh-runtime/.cloud-foundation-runtime
bash scripts/cloud_stack.sh start
bash scripts/cloud_stack.sh status
bash scripts/cloud_stack.sh logs
bash scripts/cloud_stack.sh test
```

`start` 构建 API 镜像并等待健康，`status` 查看服务，`logs` 显示最近 80 行，`test` 执行全部 `tests/test_*.py`。固定 Compose 项目名 `dh-foundation`，单 Uvicorn 进程；源码、运行资源与 secret 均只读挂载，状态卷可写。

停止服务：

```bash
bash scripts/cloud_stack.sh stop
```

`stop` 保留任务卷，不要增加 `-v`。若需要构建 C++ renderer，应在运行资源所属工作区按明确版本构建，不能将本机 `-march=native` 产物直接拷到云端。

## 健康与真实 CPU 验收

无鉴权 `GET /api/health` 只验证进程响应。容器健康检查使用 API token 请求 `GET /api/ready`，检查 renderer、模型和输入文件；不执行推理，也不能证明输出质量。`/api/samples` 同样需要客户端鉴权。

启动通过后，从云端源码目录执行独立验收。脚本读取 token 文件，不把 token 值写进命令参数：

```bash
python3 scripts/cloud_smoke.py \
  --base-url http://127.0.0.1:8080 \
  --token-file "$DH_CLOUD_RUNTIME_DIR/secrets/api_token" \
  --output-dir "$DH_CLOUD_RUNTIME_DIR/validation" \
  --render
```

脚本验证未鉴权拒绝、资源就绪、CPU 任务创建/查询、下载和指标，保存任务 ID、报告与视频。`completed`、文件非空或健康检查成功不能代替质量验收。

本轮 Windows 经 `http://127.0.0.1:18080` 提交真实 CPU 任务。输出为 **30.040 秒、512×512、751 帧、H.264/AAC**；云端 FFmpeg 完整解码退出 0，本机与云端 SHA256 一致。该记录覆盖本机私有入口、云端推理、状态查询和结果下载。抽帧检查已完成，整段动态口型与音画同步的人工验收仍未完成。

## Windows 私有入口

通过受限的 SSH 本地转发访问服务，使用已获授权的账户、已核对的主机密钥和独立应用凭据。下例中的 `dh-private` 是本机配置的主机别名示例。

```powershell
ssh -N -o ExitOnForwardFailure=yes -o StrictHostKeyChecking=yes -L 127.0.0.1:18080:127.0.0.1:8080 dh-private
```

启动后访问 `http://127.0.0.1:18080`，映射为 Windows `127.0.0.1:18080` → SSH → 云端 `127.0.0.1:8080`。专用公钥仅允许该转发用途，远端命令设为 `false`，不用于管理命令；业务请求仍需对应角色 token。

隧道进程启动、API 可访问和真实渲染成功分别验收。

## GPU Worker 与数据保留

协议见 [server/README.md](../server/README.md)：SQLite 原子领取、120 秒租约、建议 30 秒心跳、最多 3 次领取尝试；结果不超过 128 MiB 且通过 MP4 音视频检查，旧租约不能发布结果。

真实 API 的 GPU 协议任务已验证重启持久化、领取续租、输入下载、角色拒绝、Unicode 租约 409、损坏 MP4 拒绝和未上传结果时拒绝完成。该任务最终显式调用 fail 结束，仅用于协议测试，没有执行 MuseTalk 推理。

2026-12-27 起停止本机计算服务和独立 Worker 的开发与优化。保留现有协议。没有可用执行端时 GPU 任务等待，不会自动切换到 Wav2Lip。

任务终态与成功结果采用**人工保留、容量检查和备份**，没有自动 GC。删除成功结果或历史须明确保留范围；停止服务后备份整个状态卷，核对备份，再启动抽查任务。不要在线单独复制 SQLite，不要清理仍被引用的结果，也不要提交 secret、模型或视频。

`RemoteTaskStore.cleanupUploads()` 提供显式回收失效 `.part`/`.mp4` 的维护入口，保留有效租约与已完成结果；它不负责成功结果或任务历史的保留期管理。在云端源码目录执行：

```bash
docker compose --project-name dh-foundation \
  --env-file "$DH_CLOUD_RUNTIME_DIR/compose.env" \
  -f docker-compose.yml exec -T api python3 -c \
  'import os; from pathlib import Path; from server.remote_tasks import RemoteTaskStore; print(RemoteTaskStore(Path(os.environ["DH_SERVER_STATE_DIR"])).cleanupUploads())'
```

该维护命令只导入 `server.remote_tasks`。**不要在运行容器额外导入 `server.app`**，避免触发 CPU 状态恢复逻辑。事务回滚不删除结果、提交后清理不影响新租约结果、显式清理保留有效租约和完成结果的回归测试均包含在本轮 57 项通过记录中。
