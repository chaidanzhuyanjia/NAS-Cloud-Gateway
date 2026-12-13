# NAS Cloud Gateway

> 当前范围（2026-12-13）：CineNAS TV 仅使用既有 Emby 接入，不再专门适配本项目的直接 WebDAV/115 接入，也不以其编译或电视专项验收为发布条件。保留已提交的历史代码、网关通用 WebDAV 及 Emby 8099/MoviePilot 影视链路。以下旧轮次说明以本范围调整为准。

个人群晖云端网关 · 第一轮可运行源码。独立服务，不改现有 Emby 8096/8099、MoviePilot、Immich 或下载器。默认只读挂载专用影视/音乐目录，绝不挂载整个 Volume1 或个人照片目录。

## 已实现
- 单管理员 HTTP Basic 认证（公网仅允许 HTTPS），请求头保护写接口。
- 本地文件浏览、下载、HTTP Range；OpenList 云端文件浏览、分页、受信任下载链接 302；不自行转发云端视频。
- SQLite 持久化批量任务、串行执行、阶段进度、服务重启后标记未完成任务。
- 本地 SHA-1 + 云端文件大小/明确 SHA-1 比对；上传可选，发送 SHA-1 给 OpenList 以利用驱动的秒传能力（未实测）；已存在同名对象拒绝上传。避免其他程序同时写同一目标目录，OpenList 接口并非原子 no-clobber。
- 本地硬链接计数、inode、分配空间与 qBittorrent 全任务只读检查；任何文件均不自动删除。多个链接或未知目录保守阻塞。
- 独立中文 Web UI、请求类型计数、Docker Compose 配置。

## 预部署检查
1. 群晖检查 `docker ps`、`docker compose version`、`ss -lnt`；确认 8188 未占用。先确认是否已有 OpenList 实例，若已有则复用；若无，参照 [官方安装说明](https://doc.oplist.org/guide/installation/docker) 安装稳定版本，独立配置目录，禁止盲目覆盖现有服务。115 使用 [官方开放平台驱动](https://doc.oplist.org/guide/drivers/115_open)，需单独核实授权、令牌更新和 302 策略。不要复制 MoviePilot 凭证到未经授权的应用。
2. OpenList 建立仅面向允许的 115 专用目录的服务账号/token；确认 115 Web 代理关闭、WebDAV 302 模式可用。OpenList 自己提供 WebDAV，本项目不重复实现 DAV 协议；现有客户端是否支持跳转及 Range 要逐一验证。配置 OpenList 的公网 HTTPS 地址，确保签名链接及权限限制有效。
3. 在 `/volume1/docker/nas-cloud-gateway` 解压，复制 `.env.example` 到 `.env`，填写实际媒体目录、服务地址、密码及 Token。`CLOUD_HOSTS` 只填写实际验证过的云端 DNS 后缀，不要用泛域名或任意地址。`OPENLIST_URL` 必须是容器可访问地址，不是容器自己的 localhost；如需共享 Docker 网络，另行配置。`OPENLIST_PUBLIC_URL` 为客户端可访问的 HTTPS 地址。`EMBY_URL` 填现有 8099 HTTPS 入口，仅作为快捷入口。
4. `mkdir -p data; chown 10001:10001 data; chmod 700 data; chmod 600 .env`。确保容器 UID 10001 能读取专用媒体目录，勿扩大系统共享权限。以 DSM 反向代理 HTTPS 接入 8188，默认仅绑定 NAS 回环。`docker compose config --quiet`、`docker compose up -d --build`。若 Synology 使用旧版 compose，可使用其对应命令。
5. 先只读验证：登录网关、浏览本地和云端、下载、核验已转移的小文件。对外网播放同时检查群晖网络上行及客户端实际请求目标，不能从 302 次数推断节省流量。
6. QB 检查需配置容器可访问 URL、账号和路径映射 `QB_PATH_PREFIX`（QB 容器内路径）与 `QB_MOUNT_PREFIX`（本容器相应只读目录）。如需要额外只读映射，先明确实际目录后手动添加；未知路径不判为安全。

## 上传开关与限制
默认关闭 `UPLOAD_ENABLED`、`EGRESS_LIMIT_VERIFIED`。只有验证 OpenList 到 115 的实际公网出口合计不超过 1 Mbps 后才可开启两个开关。网关发送到 OpenList 的速率限制为 125000 bytes/s，不能保证 OpenList 缓存后二次上传仍遵守公网限速。不要将这个开关误认为出口限速器。上传状态仅显示网关到 OpenList 的发送进度，非 115 实时进度；上传完成仍需云端核验。秒传由 OpenList 驱动实现，未承诺一定命中。目标父目录需已存在。保留原件；不覆盖、不自动重试不确定的上传结果。

## 后续集成
- 保留 MoviePilot 生成 STRM；需要核实实际插件配置和 STRM 格式才能建立可验证的精确路径映射，禁止仅按文件名关联。
- 自研音乐 App：保留现有 Audio Station 唯一在线音乐源架构，不恢复废弃 WebDAV 音乐接入。CineNAS TV 沿用 Emby，不再要求网关专门适配。
- Audio Station、File Station、Synology Drive：先使用独立云端文件入口；原生接口改造待实际设备和协议验证，未实现。
- DSM 桌面独立快捷方式：先以 DSM HTTPS 入口验证，未安装原生套件。
- 实际硬链接清理：必须完成云端校验、STRM 文件对应关系、真实播放、全部 inode 路径、做种状态及文件占用验证后，再实现带单独确认的清理。当前没有删除 API，默认媒体只读。
- Immich 完全不接入、不扫描、不迁移、不清理。

## API
所有接口除 `/health` 都要求 Basic auth。写接口另需 `X-Gateway-Action: 1`。
- GET `/api/status`；GET `/api/list?source=local|cloud&path=...&page=1`
- GET/HEAD `/download?source=local|cloud&path=...`（路径相对于允许目录）
- POST `/api/jobs`：`{"jobs":[{"local":"电影/a.mkv","cloud":"电影/a.mkv","mode":"verify"}]}`，最多100条；可选 `upload`。
- GET `/api/jobs`，GET `/api/cleanup-preview?path=...`

## 本地测试
`python -m unittest discover -s tests -v`；`python -m compileall -q app tests`；`node --check app/ui.js`。测试不使用 GitHub Actions，也不连接真实 115。OpenList 与 qBittorrent 的接口版本及实际授权需部署验证。

## 现场部署诊断（第二轮）

- OpenList 已在群晖的 5244 端口启动，数据目录 `/volume1/docker/openlist/data`；115 授权、容器网络、HTTPS 与真实外网直连仍需确认。不要将管理密码和令牌通过明文 HTTP 提交，也不要向公网暴露管理端口。
- 「服务状态」新增云端连接检查。留空检查 `CLOUD_PREFIX` 目录，填写相对文件路径检查元数据及 302 候选路径。结果不表示客户端已直连或已节省带宽；不返回签名 URL。
- STRM 校验仅支持已确认的 URL 路径式映射。`STRM_URL_PREFIX` 是映射到 `CLOUD_PREFIX` 的完整地址前缀，以 `/` 结尾；例如云端 `/115` 对应 `https://files.example/d/115/`。以实际 MoviePilot STRM 内容为准，默认留空。文件必须位于已挂载的专用媒体目录内。仅校验完整路径，不按文件名猜测，不访问 STRM 中的 URL，不回显签名；pickcode 等查询参数式映射尚未适配。路径匹配不等于媒体已验证播放。
- 「空间清理预检」新增同 inode 路径定位，扫描上限 50,000 条目或约 4 秒；不跟随符号链接、不进入 Immich 命名目录、不跨文件系统。只返回授权媒体根目录内的路径；扫描不完整、链接总数不符或文件变化时不会报告全部定位。该功能不能证明文件可安全删除。
- 新接口：GET `/api/diagnostics/cloud?path=...`、`/api/diagnostics/strm?strm=...&cloud=...`、`/api/diagnostics/links?path=...`，均需管理员认证。媒体挂载继续只读，上传默认关闭，仍无删除 API。

## 外网客户端直连验收（第三轮）

先部署网关、设置有效的 HTTPS 入口和受限 OpenList token，确认 `/api/diagnostics/cloud` 可正常访问云端目录。不要将 NAS 上运行的探测视为外网验收。

群晖上可使用 `docker inspect --format '{{range $k,$v := .NetworkSettings.Networks}}{{println $k}}{{end}}' openlist` 查看现有 OpenList 网络。若网关与 OpenList 在同一用户自建 bridge 网络，可使用 `http://openlist:5244`；若仅有默认 bridge，则可配置群晖实际局域网 IP 的 5244 端口（需从网关容器验证可达）。不要为此重启 Docker 或更改 MoviePilot 网络。公网 HTTPS 地址与内部 API 地址分别设置。

从外部网络的 Python 客户端安装 `httpx` 后，在仓库根目录运行以下示例（域名、文件路径和云端 DNS 后缀均为占位，必须替换为已经核实的实际值）：

```sh
python tools/probe_route.py --gateway https://gateway.example.org \
  --path '电影/test.mkv' --intermediate https://files.example.org \
  --cloud-host cloud.example.org
```

工具交互式输入网关密码，不接受命令行密码，禁用环境代理，手动核对 HTTPS 跳转，并且只向初始请求发送认证。需使用至少 8192 字节的云端测试文件；验证两个独立 4096 字节范围。输出不含完整直链、签名或密码。

- `range_verified=true`：本次两段数据通过 HTTP 206 和字节长度校验。
- `cloud_endpoint_candidate=true`：两次最终端点均为指定的可信云端后缀且不是网关或中间服务地址；不是 NAS 上行流量实测证据。
- `cloud_endpoint_candidate=false`：可能由 NAS/OpenList 中转，或终端不是已指定的云端地址；不能据此认定卸载成功。
- 真实验收需另外进行长视频播放、拖动进度条、对照播放前后的 NAS 网卡上行流量，并检查客户端兼容性。只靠两个小 Range 样本无法证明整部视频播放、首次上传限速或长期上行节省。


## 网关登录密码

`GATEWAY_PASSWORD` 由使用者自行设置，不要求固定长度或字符类型，仅禁止空密码。公网访问建议选择独立且不易猜测的密码并使用 HTTPS；这是建议，不是强制复杂度规则。GitHub 下载令牌、OpenList API Token 与网关登录密码用途不同。不要公开令牌或配置文件。

## 可视化网关配置

管理后台新增「网关设置」。已有 .env 的服务参数作为初始值，保存后写入 data/service-settings.json（权限 0600）并即时生效，重启后保留。OpenList 地址、Token、公网 HTTPS 地址、115 挂载路径、可信云端域名、Emby 入口、STRM 前缀、qBittorrent 地址、凭证及目录映射均可修改。密钥不回显，空密钥输入保留原值；修改服务地址需重新填写对应已有凭证，避免误发送。测试按钮检查已保存的 115 目录连接，不等于公网直连验收。存在运行中任务时不更换云端配置。端口、宿主机挂载、登录密码与上传限速仍由部署层配置，删除仍不可用。不要将 data 或 .env 上传 GitHub。

## 可视化迁移计划与目录诊断

在文件管理中浏览本地媒体，点击文件或文件夹的「选择迁移」，可跨目录选择。切换115，进入目标目录并点击「使用当前115目录」。迁移与校验页面可移除来源、预览路径及大小、选择核验或上传方式，再提交任务。目录选择保留层级，跳过 DSM 元数据目录、回收站、快照、符号链接及 Immich 命名路径；检测同名目标和重叠选择。超过现有100文件队列容量会明确拒绝整个预览，不静默截断。预览与提交之间的本地元数据或服务配置变化会使预览失效。云端目标目录必须存在，子目录需事先创建；上传仍要求已验证出口限速，未实现实际秒传验收和自动删除。服务状态页可检查容器的独立媒体挂载和目录列出权限，不会修改 DSM ACL。

云端文件列表新增「直链诊断」，无需手填文件路径。诊断显示候选主机、协议、是否需额外请求头及未能生成跳转的原因；不显示签名链接、Cookie、请求头值或路径查询参数，不会自动信任未知域名。空目录 API 返回 content=null 且 total=0 时视为正常空目录。

## 大批量任务管理

每批最多5000文件、排队与运行总容量10000（当前内存工作队列的工程容量，非用户密码或权限限制）。SQLite 事务整批提交，重复目标拒绝整批，单工作线程执行。任务记录支持分页、按状态筛选、取消尚未启动的任务；已开始的任务不能强制取消。重启后未完成任务标记中断，需重新预览/核验，禁止自动重传不确定的上传。现有数据库表兼容。尚未完成全分支回归及实机压力测试。

## 云端目录、核验恢复与流量历史

上传任务（仍要求实际出口限速已验证）在配置的云端根目录内逐级检查并创建缺失父目录，使用 OpenList /api/fs/mkdir，创建后重新确认目录；分页不完整、同名对象、目录类型不明时停止。该检查不是远端原子 no-clobber，需避免其他工具同时写同一目标。核验不创建目录。中断、阻塞、取消的任务可按当前 OpenList 服务地址及115范围重新核验；保留原记录，不自动重传。服务状态新增近30个有记录的 UTC 日期下载负载和302响应历史，SQLite 持久化；仅统计网关交给 ASGI 的响应负载，不代表 NAS 网卡上行、115实际直连、最终客户端收到的字节或节省的流量。整机出口限速和真实秒传仍需独立验收。

已核验任务新增「清理证据」入口。新任务核验成功时持久化本地 fingerprint、明确 SHA-1、目标路径、OpenList 地址和时间；旧任务没有此记录时需重新提交核验。清理证据页重新读取云端元数据，并检查本地状态、当前云端配置是否匹配；不授权删除，仍需真实播放、全部硬链接、做种与打开句柄验证。

## 迁移结果复核与联合清理预检

已存在同名普通文件时不上传，重新核对 SHA-1 和大小；上传响应异常时重新查询目标，不自动重传。普通 OpenList 上传仍可能完整传输文件，成功响应不等同115秒传。参考 https://doc.oplist.org/seeds/rapid-upload 。从已核验任务进入清理证据，联合预检可递归扫描 /media/STRM 并按明确配置的 STRM URL 前缀匹配完整云端路径（不按文件名猜测，不访问 STRM 内 URL，不支持未确认的 pickcode 格式），同时定位硬链接、检查 QB、估算同 inode 全部链接删除后的已分配块上限。保持只读，不报告实际释放空间。扫描上限/错误会明确显示。

网页设置新增单账号登录凭证变更和 STRM 扫描目录选择。初次启动仍使用既有环境账号；改密后 data/account.json 中的 PBKDF2-SHA256 加盐哈希优先，旧密码立即失效，重启保留，不要求额外账号、固定密码长度或字符组合。原 .env 中历史凭证仍需安全保管，应用不会自动改写宿主机文件。STRM 目录可从已挂载目录中选取或填写其相对子目录，实际宿主机 bind mount 仍由部署层负责。公网应使用 HTTPS。

## DSM 独立入口与只读 WebDAV

离线构建工具 tools/build_dsm_shortcut.py 支持指定实际 HTTPS 网关地址和 SPK 版本。沿用已验证的 LocalMoviePilotShortcut 风格 dsmuidir 命名映射、SYNO.SDS 命名、systemd-unit 与启动脚本，只注册入口，不管理容器或数据；生成后仍需在 DSM 实机安装验收。群晖官方 App Config 允许绝对 URL（https://help.synology.com/developer-guide/integrate_dsm/config.html）。
网关 /dav/ 提供 local 与 cloud 两个只读目录，支持 OPTIONS、PROPFIND Depth 0/1、GET/HEAD、本地 Range 和原云端跳转规则；WebDAV 下载纳入网关流量计量。使用现有账号。当前是受限的只读协议子集，不支持写入、锁定、无限递归；未完成各播放器或群晖原生套件实机适配。

网页设置新增网关发送速率（默认1000 kbps，局域网请求输入节流）；这不保证 OpenList 二次缓存后上传或整机公网流量。tools/egress_limit.py 支持宿主机 HTB 限速方案规划、显式 apply 和 status，使用管理员明确选择的出口接口、LAN CIDR 及真实链路速率，代理端点优先限速。仅支持无自定义根 qdisc 的适用 Linux 网卡，拒绝覆盖现有策略；设置失败尝试删除本工具的 qdisc。DSM tc/flower/HTB 支持、IPv6/多网卡/旁路由真实路径、实际 WAN/LAN 吞吐、掉电恢复均未验证，禁止直接用于生产。Web 服务不获 root 或 Docker socket 权限，不自动执行宿主机限速。只有完成独立实测才能启用上传。

本地浏览器回归工具采用离线 Chromium DOM 与真实 ASGI TestClient、模拟 OpenList；实际 HTTP 导航在当前环境被管理员策略阻止，不能代表 HTTPS、真实 NAS、真实115或浏览器缓存行为验收。改进目录加载状态、来源选中样式、迁移预览失效处理、清理结果隔离及移动端表单排版。

## 115原生仅秒传与MoviePilot Pickcode

新增独立 rapid 任务，使用115开放平台 /open/upload/init，提交完整SHA-1、头128KiB SHA-1、大小和目标CID；状态6/7/8按服务端指定包含端点区间计算二次哈希，状态2为原生命中，状态1明确停止，不获取OSS token、不传文件内容、不自动改普通上传。异常只重新查询目标。Native /open/ufile/files 分页和OpenList目录交叉核验，成功后再查询两边文件大小与明确SHA-1。网页可选填同一115账号的有效OAuth Access Token（不是OpenList Token）、与挂载一致的根CID及实际MoviePilot redirect_url完整地址；不额外建账号。当前凭证不会自动刷新或从OpenList提取，目录名称一致不是账号身份的充分证明，必须正确配置同一账号和CID；目标子目录须先存在，不做跨账号猜测。Pickcode须与原生文件元数据和OpenList一致才匹配配置的精确MoviePilot跳转接口，不读取STRM内URL、不回显提取码或签名。参考 https://github.com/OpenListTeam/115-sdk-go/blob/main/upload.go 和 https://github.com/OpenListTeam/115-sdk-go/blob/main/fs.go ，以及 https://github.com/jxxghp/MoviePilot/issues/5458 。未执行真实115、实际MoviePilot/Emby或公网测试。现有上传和删除策略保持。

宿主机清理底层 app/host_cleanup.py 仅作为独立执行原语；显式维护窗口与确认、完整硬链接、实时外部检查通过才执行。未接生产调用方、未开放网页删除。多文件unlink非原子事务，失败保留剩余链接并返回部分结果。statvfs差值仅为文件系统空闲块实际观察，非单文件独占释放量；受并行写入、Btrfs共享块和快照影响。

宿主机限速网页控制已接入可选Unix socket代理 tools/host_egress_agent.py。管理员部署时配置实际网卡、链路Mbps、LAN CIDR、可选旁路由代理IP和端口、专用nas-cloud-gateway-agent/egress.sock及socket_gid。主网关仅通过部署变量EGRESS_AGENT_SOCKET连接；不开放任意shell、不会自动授予容器root/NET_ADMIN。状态记录boot id和tc规则签名，非本工具规则拒绝覆盖；规则变动需停用再启用；restore_on_start需管理员显式选择。默认速率1000 kbps，实际WAN/LAN、DSM tc兼容性及开机服务安装仍待实机确认；不自动启用上传。部署尚未执行。

### Emby 播放观察及跨硬链接做种检查
可选填写 EMBY_API_URL（含实际 API 前缀）、EMBY_API_KEY、EMBY_STRM_PATH_PREFIX，不改既有 Emby 访问地址。联合预检的播放观察按钮对匹配 STRM 的同一会话/媒体源进行两次只读采样，观察客户端报告播放进度变化；不代表实际解码、云端直连或删除许可。qBittorrent 全部任务（包括暂停）按路径映射检查同 inode，不因存在多个硬链接而跳过检查。生产清理仍禁用。

115独立授权的自动刷新已支持：可选专用Refresh Token，经官方SDK对应的passportapi /open/refreshToken 轮换后持久化至 data/pan115-tokens.json，权限0600；读取请求鉴权失败时可刷新并重试一次，写入不重放。刷新结果不明时停止自动重试。请勿复用正在由OpenList刷新的令牌；同一115账号可使用独立授权，仍需确认账号和CID。真实授权尚未验证。

清理闭环：从已核验任务进入网页清理区，宿主机代理依据root配置的媒体目录映射和现有服务凭证读取只读迁移数据库，生成全部硬链接路径计划；用户确认路径、云端实际播放和相关写入已暂停后方可提交。重新计算本地SHA-1并对比云端元数据、HTTPS头尾Range字节，观察同一Emby STRM播放进度，核对QB任务及宿主机进程引用。每个unlink前后持久化记录；中断不续删，显示原文件/替换/缺失/未知路径及文件系统空闲块变化。确认暂停写入为操作者声明，不代表服务被自动停止。生产代理默认未连接，cleanup_enabled未启用；需真实DSM配置与实机验收。主网关媒体仍只读。

## 宿主机服务发布准备

新增 tools/host_services.py：stage 离线打包Python源码和固定依赖（排除.env、数据库与凭证）；configure 根据管理员确认的真实部署布局，从现有网关容器环境及已保存设置复用服务凭证写入root私有配置；register 验证root控制路径、Python依赖和同名服务归属，注册独立systemd服务而不启动；activate 显式启动及开机启用；rollback 先检查清理任务状态，再停止本工具服务和移除经归属确认的限速规则，保留数据及记录。compose.host-agents.yaml 仅挂载root控制的Unix socket目录，主容器仍无root/NET_ADMIN。deployment/host-layout.example.json 为布局示例，旁路由SOCKS5为192.168.0.4:1081，网卡、LAN CIDR、链路和所有路径需最终实机确认。配置首次生成默认不启用清理和自动恢复；依赖使用现有Python环境或预先安装的固定依赖。DSM systemd兼容性及实际代理启动未测试。当前隔离Linux veth可创建，但HTB不可用，未测真实吞吐。

## 原生套件和客户端边界

WebDAV PROPFIND 支持明确属性、allprop/propname、未知属性404、文件长度、类型、修改时间及可用ETag，保留只读、Range和云端跳转。File Station 官方支持 WebDAV HTTPS Remote Connection：https://kb.synology.com/index.php/en-us/DSM/help/FileStation/connect?version=7 ，尚需真实File Station连接与跳转测试。DSM媒体索引禁止File Station远程挂载作为索引目录：https://kb.synology.com/index.php/en-nz/DSM/help/DSM/AdminCenter/application_mediaindexservice_general?version=7 ；Drive团队文件夹也不支持远程挂载：https://kb.synology.com/en-me/PAS/help/SynologyDrive/drive_admin_console 。保留Audio Station和Drive本地原生能力，不能宣称透过远程挂载实现透明云端索引/同步。两个自研客户端已有WebDAV能力，但当前远端分支陈旧、开发设备离线，未改客户端源码。

### CineNAS 和升级兼容
CineNAS 的权威开发分支已接入 /dav/ 标准端口和带 X-NAS-Cloud-Gateway: webdav-redirect-v1 的云端302；客户端新建无凭证GET、保留Range、限定HTTPS跳数、强ETag与资源身份复核。CineNAS提交21b38872b14ba93113e6b63b3b4d49cc4ee76803，独立JVM策略测试通过，尚未Android构建及电视播放。音乐App现行唯一Audio Station架构不得恢复退役WebDAV。普通上传保留部署核验标志，另外要求live代理有效规则≤1000kbps，队列执行和发送前检查；有普通上传活动时禁止网页修改规则。这不是对真实链路吞吐或外部root操作的保证。旧版SQLite及settings兼容测试通过；生产数据未改动。
