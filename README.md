# NAS 115 迁移工具

原 NAS Cloud Gateway 工程现收缩为 NAS 本地媒体至115网盘的迁移、核验和安全清理工具。仓库、Docker服务标识、现有配置和任务数据库路径保持兼容；不提供通用云盘下载、WebDAV、播放器接入、原生套件云端索引及文件同步。

## 日常操作

1. 通过现有网关登录账号打开管理页面，在「迁移设置」配置 OpenList、115独立授权（Access/Refresh Token）、对应CID及已挂载目录。OpenList Token 不是115 OAuth Token；勿共享正在轮换的 OpenList Refresh Token。
2. 在「迁移选源」选择文件/目录及115目标目录，预览后提交。仅秒传只发送哈希与控制数据，未命中不上传内容；普通上传须实际出口核验且当前代理规则有效（不超过1000kbps），核验任务不创建云端目录或上传。
3. 在「迁移与校验」查看持久化队列、进度、结果、取消排队及重新核验；不盲目重传中断任务。
4. 在「安全清理」从已核验任务创建计划，核对云端大小/SHA-1、头尾Range字节、完整硬链接、STRM/Emby实际播放证据、QB做种及打开句柄。暂停相关写入并明确确认全部路径后，才能执行已启用的宿主机清理。逐项写入日志，中断不自动续删；文件系统空闲块变化不是单文件独占释放量。
5. 网页可管理迁移相关配置和宿主机限速状态；未验证真实公网1Mbps、LAN豁免及宿主机代理前不得启用生产普通上传或删除。

## 开发及部署边界

- 现有部署目录 /volume1/docker/nas-cloud-gateway、compose.yaml、数据目录及数据库保留；不覆盖 .env，不删除历史数据。实际媒体挂载保持只读，删除仅经独立受限宿主机代理。保留现有服务的配置字段以兼容旧数据。
- tools/host_services.py 提供 stage/configure/register/activate/rollback；compose.host-agents.yaml 为可选代理挂载，deployment/host-layout.example.json 仅是需核实的宿主机布局。首次配置禁止自动启用生产清理/限速恢复。旁路由 SOCKS5 192.168.0.4:1081，实际网卡及LAN范围须实测。
- tools/build_dsm_shortcut.py 仅用于独立迁移工具入口，保留原包标识，非原生套件深度集成。
- 不接入或修改 Audio Station、File Station、Synology Drive、自研音乐App、CineNAS TV、Immich。既有 Emby 8099 和 MoviePilot 保持独立，STRM/Emby只作安全清理依据。历史WebDAV及下载代码见Git历史，不再启动相关路由。
- 本地验证：python -m unittest discover -s tests -q；python -m compileall -q app tests tools；node --check app/ui.js；node --check app/migration-ui.js；python -m tools.browser_smoke（Playwright/Chromium，离线DOM与模拟云端）。不得使用GitHub Actions。
- 当前85项保留测试通过，真实DSM、115授权与迁移、公网吞吐、生产删除及Docker构建尚未验收。全量完成后统一部署，详见 RELEASE_CHECKLIST.md。

## DSM 旧版 tc 兼容
实机已证实HTB和u32可用，flower/JSON不可用。root代理配置明确指定 `tc_backend: "u32"`；使用文本状态和规则签名，不依赖 `tc -j`。为避免IPv4分片和IPv6扩展头绕过限速，兼容模式对配置的整个旁路由主机（当前192.168.0.4）优先限速，包含该主机非代理业务；其他已确认LAN网段豁免。不是实际吞吐验证；ovs_eth2上的OpenList容器和真实公网/IPv6/LAN路径必须测量后才允许普通上传。旧版容器688a935已在用户NAS构建且健康；新宿主机代理尚未安装。

## 当前限速范围（优先于旧整机说明）

仅迁移上传≤1000kbps。旧整机宿主机配置已退役，不再启动，不影响Emby、QB、共享OpenList、局域网或其他服务。OpenList会缓存/分片上传，网关到OpenList的节流不能证明真实公网上传限速。采用可选 compose.migration-uplink.yaml 的独立 migration-openlist 实例，复用现有镜像版本（先由管理员给现有镜像打本地 nas115-migration-openlist:local 标签），独立数据卷、独立桥接网络、仅本机管理5245端口、同一115账号独立授权；不复制原共享OpenList的轮换令牌。新root代理配置 scope=migration、restore_on_start=false，固定限定该容器标签/网络/命名空间和eth0，通过nsenter进入已打开的网络命名空间，HTB单限速类约束该实例出口（含少量控制流量），不在宿主机ovs_eth2上设置规则。网关迁移OpenList URL必须为http://migration-openlist:5244 且DNS匹配实时实例IP。普通上传仍需要真实吞吐验证及现有静态允许标志；先保留禁用。切换网关OpenList端点后旧迁移证据需重新核验；原共享OpenList保持不变。服务/容器重启后需要重新确认当前实例规则。91项本地测试通过，独立Docker和实际nsenter/吞吐尚未实测。

DSM 3.8.15 兼容更新：独立OpenList新数据卷按实际镜像UID/GID 1001:1001修复权限后启动成功。DSM实机已验证Python ctypes setns及独立eth0的HTB 1Mbit临时规则，正式代理以独立Python子进程setns并exec tc替代nsenter，不改变代理本身网络命名空间。真实吞吐和网页接入仍待验收；普通上传保持禁用。

## 最终限速方案（覆盖前述历史方案）
唯一OpenList沿用原5244、原数据目录和授权。仅使用其原生最大服务器上传速度120 KiB/s；4MiB实测36.1秒、约0.93Mbps，出口采样约1Mbps。弃用HTB/宿主机代理，不再挂限速socket。网关通过admin API实时验证115 Open挂载及上传速率1–120 KiB/s，页面只读；普通上传须显式设置UPLOAD_ENABLED=true和OPENLIST_UPLOAD_VERIFIED=true，旧EGRESS标记不能放行。不要在上传中更改OpenList设置。新的网关版本仍待NAS构建测试。
## 115原生直连

在迁移设置选择115原生直连，填入同一账户的独立Access/Refresh Token及CID（根目录0），保存前验证账户与目录。不使用OpenList API完成目录浏览/迁移。OSS未命中秒传走顺序分片上传，文件载荷最多112KiB/s，公网带宽待实测；仍需UPLOAD_ENABLED=true。旧OpenList配置和既有记录保留，切换不自动迁移证据。清理代理必须同步配置同一后端并通过既有安全验收，未配置不得删除。直连OSS分片记录持久化，失败后通过任务中的继续迁移显式续传；仅在账户、目标、源文件指纹及远端分片一致时使用原Upload ID。完成响应不明确时只核验，不重复完成请求。首次初始化响应丢失时需人工核查。
