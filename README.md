# NAS 115 影视迁移工具

当前开发分支：dev/deployment-diagnostics。三个网页入口：迁移、任务、设置。115原生直连，保留现有授权、数据库及目录。默认仅秒传；普通上传和限速开关在设置页独立保存。无需CD2会员、无需修改宿主机网卡。

## 日常使用
1. 迁移：选择群晖文件及115保存位置，选择仅秒传或自动迁移，检查后确认。
2. 任务：正在迁移、等待上传、待释放空间、隔离区、迁移失败、已完成/取消。支持选中任务处理和批量操作。
3. 待释放空间：先检查所选已核验文件，确认115或Emby可播放、相关写入暂停后隔离；隔离不会释放空间。隔离区中可恢复，确认永久释放后再次检查云端哈希/大小、实际范围读取、STRM、全部链接、做种和打开句柄。失败保留文件及记录，不自动续删。永久释放不可撤销，空闲空间变化受快照/共享块等影响。
4. 设置：115授权、普通上传、限速、清理连接、登录账号。后台技术配置折叠；不需要在日常操作中输入路径或SSH命令。

## 已有部署的一次性升级
保留现有 .env、data/、compose.media-recovery.yaml 及实际媒体挂载，不重新导入令牌，不删除或重启CD2、MoviePilot、Emby、qBittorrent。网关仍只读挂载媒体。新增可选清理服务，只允许指定的独立影视父目录（本机为 /volume1/Download；确认真实 movies、TV、STRM 路径及其同卷/子卷情况，禁止挂载 /volume1、Immich或混合个人文件目录）。清理服务使用本地Unix socket，无公网端口、无Docker socket、无网卡操作，独立权限用于硬链接和进程检查；不通过网页提升权限。需要先确认 Download/.nas115-isolation 不会被其他程序扫描或重新导入。

```sh
cd /volume1/docker/nas-cloud-gateway
git checkout dev/deployment-diagnostics
git pull --ff-only origin dev/deployment-diagnostics
# 先结束当前迁移、取消剩余排队；检查实际路径后设置专用清理范围
export CLEANUP_MEDIA_DIR=/volume1/Download
docker compose -f compose.yaml -f compose.media-recovery.yaml -f compose.web-cleanup.yaml build gateway cleanup
# 以下回归不连接公网、不挂载生产数据库或媒体
docker run --rm --network none --read-only --tmpfs /tmp \
  -e PYTHONDONTWRITEBYTECODE=1 -v "$PWD/tests:/app/tests:ro" \
  nas-cloud-gateway-gateway python -m unittest discover -s tests -p test_web_workbench.py -v
# 回归及实际只读验证通过后才上线
docker compose -f compose.yaml -f compose.media-recovery.yaml -f compose.web-cleanup.yaml up -d --no-deps gateway cleanup
```

还需运行 test_upload_switch.py、test_direct115.py、test_migration_efficiency.py、test_migration_plan.py、test_native115.py、test_audit_followup.py；未通过不应上线。持久保留 CLEANUP_MEDIA_DIR（可在 .env 中追加，不覆盖原内容）。不使用 --remove-orphans。若只需要迁移、不部署清理服务，仍使用原两个Compose文件，网页清理入口会明确显示未连接。清理服务不会刷新令牌；若失效，先在原网关测试115连接后再操作。DSM的宿主句柄权限、renameat2、不同Btrfs子卷、实际STRM及签名直链须真实验收，失败安全阻断。普通上传限速是文件载荷预算，公网总流量需实测。

## 旧版本授权接管与维护
仅用于首次接管旧OpenList或历史故障恢复，参见 docs/legacy-maintenance.md；现有授权有效时不再执行。旧兼容工具不属于日常界面。

### 安全边界
连接正常不代表实际核验通过。旧隔离记录缺少云端身份时仅允许恢复后重新核验。中断的永久释放不自动重试或宣称完整恢复；须核对实际清单。网页操作只有在专用清理服务已部署、正确映射且全部检查通过时可用。外部下载和整理需用户暂停，程序不会自动停用其他应用。

### 手机任务操作修订
自动迁移始终可选，若旧配置禁止普通上传，开始前直接弹出确认，并保留已有速度和限速开关；只有确认后才保存许可。任务采用紧凑网格、每页12项、详情弹窗及本页搜索。删除所选记录与清空分类分离；均只从任务列表移除，保留数据库归档、核验证据及续传记录，不删本地或云端文件。禁止删除运行中、已核验或隔离记录。已有DSM公网双栈部署的本地 compose.yaml 端口修改不纳入本轮源码变更。

失败页默认重新秒传，自动迁移与仅核验另行明确选择。成功重试后，旧失败任务从活动列表移除并归档，提交失败则保留原任务；不会删除源文件。

## 自动释放空间（本次任务授权）
迁移页可开启自动释放，默认关闭，提交前必须明确授权永久删除及保持相关下载、整理、写入暂停。仅秒传或自动迁移的本次新任务，在整个迁移队列结束后执行，不需逐个文件确认。仅核验、旧任务、失败/未命中、取消及多硬链接文件不自动删除；STRM尚未建立或任何安全检查失败留待人工处理，不自动重试。清理前后核验云端、实际范围读取、全哈希、QB、STRM、所有链接与打开句柄。未通过时源文件保留；若操作已进入隔离或部分释放，按隔离清单处理。取消待执行释放不保证中止已提交的操作；服务重启不重新发起自动释放。自动检查实际云端读取不等同于实际Emby完整播放。需部署现有专用清理服务；不用修改CD2或宿主机端口。

失败及未命中记录的详情或更多操作可选“迁移并释放空间”，每次重新确认授权。普通重试不会自动删除。自动释放在隔离和删除前重新查询本次授权；部分释放异常停止本组后续删除。部署前必须补跑 tests/test_auto_release.py。

## 持久登录
使用原账号密码登录新网页，默认勾选保持登录30天；关闭勾选为浏览器会话（服务端最长12小时）。切换App或刷新不应触发Basic弹窗，保留data即可在网关重启后复用未过期会话。退出撤销当前会话，修改账号密码需当前密码并撤销全部会话。浏览器清理Cookie、期限届满或账号变更仍须重登。公网HTTP无法保护密码及会话，建议DSM HTTPS反代。Cookie在HTTPS入口使用Secure；不新增端口，不修改Compose。部署前执行test_sessions.py及原test_account.py、test_gateway.py。

### 已有相同影片的处理
迁移页可选“云端已有相同影片时提示清理”（默认关闭）。只检查本次目标路径已存在且最终大小/SHA-1完全匹配的影片，不等同全网盘跨目录查重或单纯秒传命中。任务页显示重复影片待选择数量，详情可保留本地或进入现有安全清理流程；同时开启自动释放时，重复提示优先，需人工选择。保留不删文件，不绕过原安全检查。

### 重复影片自动清理（替代旧提示开关）
新开关开启后提交时仅确认一次，队列结束后目标路径已有完全相同的视频自动安全清理，无需逐项选择。仅开启重复清理时，新上传或新秒传命中的影片不删；同时开启普通自动释放时，所有符合条件的已核验影片均可释放。旧提示记录不会自动删除。下载器、STRM、可信域名等安全配置仍是前提。
