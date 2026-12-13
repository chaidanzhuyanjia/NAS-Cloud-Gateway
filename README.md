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

仅人工选择允许迁移的影视，默认不删除源文件；先预览再提交。仅秒传不会发送文件内容；普通上传需要UPLOAD_ENABLED=true，OSS文件载荷上限112 KiB/s，实际公网总流量须测量。失败时不盲目重传；重新核验或显式续传。旧云端证据需重新核验；安全清理仍须独立宿主机保护及真实STRM/Emby、QB、硬链接验收。现有源码部署路径和账号不变；不使用GitHub Actions。真实NAS部署、真实115授权/OSS及生产删除待验收。
