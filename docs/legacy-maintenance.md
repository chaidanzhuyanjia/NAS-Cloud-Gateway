# NAS 115 迁移工具

现有 NAS Cloud Gateway 工程，唯一云端后端为115开放平台原生接口。保留原任务数据库、网页、批量选源、秒传、OSS限速上传和中断续传、核验及安全清理预检。原OpenList运行依赖已移除，不修改MoviePilot、Emby、STRM或其他业务。

## 一次性接管原授权及升级

在既有部署目录 `/volume1/docker/nas-cloud-gateway`，先确认迁移任务已结束。以 root 执行，旧服务必须停止，禁止同时刷新同一授权。

```sh
cd /volume1/docker/nas-cloud-gateway
git checkout dev/deployment-diagnostics
git -c http.version=HTTP/1.1 pull --ff-only origin dev/deployment-diagnostics
docker compose -f compose.yaml build gateway
docker compose -f compose.yaml stop gateway
docker stop nas115-migration-openlist
docker compose -f compose.yaml run --rm --no-deps --user 0:0 --cap-add DAC_OVERRIDE --cap-add CHOWN -v /volume1/docker/openlist/data:/legacy:ro gateway python -m app.import_legacy115
docker compose -f compose.yaml up -d --no-deps gateway
docker compose -f compose.yaml exec -T gateway python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8188/health').read().decode())"
```

导入器只读读取停止后的旧SQLite挂载配置，按当前逻辑前缀选择唯一115 Open挂载，保存令牌和CID到/data/service-settings.json，凭证不打印，检查真实账户和目录并验证刷新所有权。只要开始导入，旧容器不得重新启动，否则轮换令牌可能冲突。若失败，不删除旧容器或数据，不继续部署后续步骤；查看简短错误并修复。若Docker Compose老版本使用docker-compose。请核对当前NAS的实际绑定端口和原有媒体挂载覆盖文件，不覆盖.env或data。

网页确认115根目录及真实文件后，执行 `docker rm nas115-migration-openlist`。旧数据目录只在确认独占刷新、真实秒传/上传以及所有其他应用均无依赖后按用户选择删除；不要删除挂载目录/volume1/CloudNAS/mount/115或媒体目录。此前旧的OpenList环境字段不再被读取，导入后旧设置字段从持久配置移除。旧compose叠加服务不再使用，不能使用 --remove-orphans 清理不相关容器。

## 已接管授权的群晖日常升级（优先使用）

生产已确认 `compose.media-recovery.yaml` 的 `group_add: ["100"]` 及 `/volume1/Download/movies:/media/movies:ro`、`/volume1/Download/TV:/media/TV:ro` 可读取。后续更新必须保留该覆盖文件、.env 和 data/。不要再执行上面的首次授权接管步骤。先取消排队并确认运行任务结束，再使用两个 compose 文件构建及重建 gateway；不使用 --remove-orphans。

## 日常

仅人工选择允许迁移的影视，默认不删除源文件；先预览再提交。仅秒传不会发送文件内容；普通上传需要UPLOAD_ENABLED=true，默认1 Mbps目标（文件载荷112 KiB/s，可调整或关闭），实际公网总流量须测量。失败时不盲目重传；重新核验或显式续传。旧云端证据需重新核验；安全清理仍须独立宿主机保护及真实STRM/Emby、QB、硬链接验收。现有源码部署路径和账号不变；不使用GitHub Actions。真实NAS部署、真实115授权/OSS及生产删除待验收。


## 批量迁移与隔离（2026-12-14 新流程，待实机验收）

默认仅秒传：先跑可秒传的全部文件，再筛选“秒传未命中”，明确选择限速迁移或重新秒传。队列暂停仅在当前文件结束后停止新任务；取消仅影响排队。重启后的任务保持中断，不自动恢复上传。上传需 UPLOAD_ENABLED=true；默认112 KiB/s 是文件载荷预算，不保证公网总流量（协议、重传另计）。

网页任务筛选“已核验”后点击批量安全预检，每页最多50条；需要真实STRM挂载、QB路径映射和凭证。结果是候选任务编号，不是删除授权。Emby进度诊断为可选抽检。停止网关及相关下载、整理、写入后，管理员才可在维护容器中执行隔离。不要启动旧OpenList、不要重新导入令牌。预览和隔离均只用当前持久化Access Token，不进行刷新。若令牌失效，恢复原网关授权后再操作。

维护容器必须使用同一个真实共享目录的单一绑定挂载（不同bind挂载点即使同卷也可能EXDEV）。以下示例假设实际影视、STRM均位于 /volume1/Download；如不满足，先核实真实路径，不扩大挂载到整个NAS。隔离目录为 Download/.nas115-isolation，必须确认它不在任何媒体库/下载整理扫描范围内。

```sh
cd /volume1/docker/nas-cloud-gateway
# 先停止提交及相关写入；在网页确认没有当前执行中的任务
docker compose -f compose.yaml -f compose.media-recovery.yaml stop gateway
# 只读预检；替换 JOB_ID 为网页提供的真实24位编号，可列多个
docker run --rm --user 0:0 --env-file .env \
  -v "$PWD/data:/data:ro" -v /volume1/Download:/work:ro \
  nas-cloud-gateway-gateway python -m app.batch_cleanup preview JOB_ID
# 预检通过，且人工确认播放抽检及暂停所有相关写入后才执行
docker run --rm --user 0:0 --pid host --cap-add SYS_PTRACE --env-file .env \
  -v "$PWD/data:/data:ro" -v /volume1/Download:/work:rw \
  nas-cloud-gateway-gateway python -m app.batch_cleanup isolate JOB_ID --writers-paused --playback-confirmed
# 恢复批次（如需），替换 BATCH_ID
docker run --rm --user 0:0 -v /volume1/Download:/work:rw \
  nas-cloud-gateway-gateway python -m app.batch_cleanup restore BATCH_ID --writers-paused
# 完成后恢复网关（不启动旧OpenList）
docker compose -f compose.yaml -f compose.media-recovery.yaml up -d --no-deps gateway
```

不自动删除隔离内容，不允许跨设备复制回退，不覆盖任何已存在路径。若中途失败，保留 manifest.json 和实际文件，按批次恢复；恢复时原目录必须仍存在。观察播放及种子情况后，通过 File Station 手工删除指定隔离批次的 files 子目录；保留 manifest 直到确认。隔离不释放磁盘空间，实际释放取决于硬链接、快照和共享数据块。

### 部署前回归（无生产数据、无网络）

在既有DSM部署目录拉取开发分支，保留 .env、data/ 及 compose.media-recovery.yaml。先构建，随后执行：

```sh
docker compose -f compose.yaml -f compose.media-recovery.yaml build gateway
docker run --rm --network none --read-only --tmpfs /tmp \
  -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$PWD/tests:/app/tests:ro" nas-cloud-gateway-gateway \
  python -m unittest discover -s tests -p test_audit_followup.py -v
```

另需回归 test_direct115.py、test_migration_efficiency.py、test_migration_plan.py、test_native115.py 及 test_cleanup_tasks.py（分别替换上面-p参数）。有失败不得上线，不将任何测试文件或授权上传GitHub。完成回归后使用原两个Compose文件重建gateway；不删除其他容器。

仅秒传未命中若返回明确的未完成上传对象，将保存对象身份（不上传内容）。同一任务切换为限速迁移可续传；仅秒传不会自动启动OSS。隔离目录为维护账户独占，若File Station无权限，须由管理员在SSH核对真实批次目录后手工处理，禁止清空整个Download。已部署的CD2、115挂载及授权均不变。

## 网页上传限速设置

设置页首项“上传限速”独立保存，不需要修改 .env 或重启。默认开启 1 Mbps；输入 0.001 至 1000 Mbps，开启时约按目标速率的91.75%限制文件载荷，预留协议开销（公网总速率并非严格保证）。极低速率可能因115临时凭证有效期而不能完成大文件分片。关闭则不做程序内上传节流，保存后下一个开始上传的文件生效，正在上传的文件不变。保留原 UPLOAD_ENABLED 普通上传许可，不改变仅秒传、授权、挂载和其他应用。旧配置自动补齐开关，旧速率保留。
