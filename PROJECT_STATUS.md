# PROJECT_STATUS

- 项目：NAS Cloud Gateway；仓库 https://github.com/chaidanzhuyanjia/NAS-Cloud-Gateway 。已确认原始权威分支 `main`，开发分支 `dev/deployment-diagnostics`，本轮基于 `0fd1d2576f9f33715a858b6a7e47b29c116d50a4`。本轮代码以开发分支 HEAD 为准，未合并 main。
- 开发环境：隔离 Linux/Python（FastAPI 0.128.2、httpx 0.28.1、uvicorn 0.48.0），部署目标 Volume1 Docker Compose，`/volume1/docker/nas-cloud-gateway`。不使用 GitHub Actions。
- 现场：用户截图确认 OpenList 容器启动、5244 已监听，数据目录 `/volume1/docker/openlist/data`；115 开放平台授权和实际直连未确认。OpenList DSM 套件图标已由用户确认解决，不再作为开发阻塞。用户截图确认 NAS Cloud Gateway 在 DS920+ 的 Volume1 成功构建 Docker 镜像，容器与 Uvicorn 已启动；用户截图确认升级后 /health HTTP 200，响应正文未显示；尚需核验实际目录权限、管理后台访问和云端连接。保留 Emby 8099、MoviePilot、Immich 和其他容器。
- 已完成：原有 Basic 认证、路径校验、Range、OpenList 直链规则、批量任务、SHA-1、同名上传阻止、任务中断处理、清理预检；本轮新增云端连接和路由诊断、STRM 完整路径匹配（仅明确路径式映射）、限量同 inode 扫描、对应中文管理界面及配置文档。
- 测试：隔离环境 unittest 11/11 通过；Python compileall 与 Node 语法检查通过。未构建 Docker 镜像，未修改群晖、未连接真实 115/QB、未验证公网流量、秒传或客户端播放。
- 待完成：接入实际 OpenList 授权及 HTTPS，检查真实 STRM 格式（pickcode 等尚不支持）、专用媒体目录和 QB 路径映射；验证外网 302/Range、实际流量和 1 Mbps 出口限速；之后完成迁移/安全清理闭环、DSM 网关图标、WebDAV 实测及客户端/原生套件适配。
- 禁止/废弃：通用 NAS 全流量 302、改写已有 Emby 8099、扫描或接入 Immich、付费公网服务器、GitHub CI、未验证文件删除。媒体挂载只读，上传默认禁用，没有删除 API。
- 下一轮：基于实机配置先部署网关并执行只读诊断，再根据真实 STRM 格式适配。不得将路径匹配、云端元数据或同 inode 定位单独视为删除授权或真实播放验收。

- 第三轮：新增 `tools/probe_route.py` 外网客户端实测工具，分别读取两个 4096 字节区间、核对 HTTP 206/Content-Range/文件长度/实际字节数、区分最终端点候选、只接受明确允许的 HTTPS 跳转，认证仅发送到初始网关，不记录签名 URL。新增 5 项 MockTransport 测试在隔离 Linux/Python 环境全部通过，新增文件 compileall 通过；此前 11 项为上轮记录，本轮未重跑全套。未执行 NAS 部署、实际外网测速或真实播放。后续优先接入已经启动的 OpenList，确认 115 授权和真实媒体路径，并从外网执行验收工具及 NAS 上行计量，再继续迁移清理闭环。

- 第四轮：按用户要求移除网关登录密码的固定最小长度和字符类型限制，密码由用户自行设置；仅保留非空校验和现有认证，公网仍应使用 HTTPS。原认证测试改用 5 字符密码作为回归用例；本轮尚未运行测试或构建镜像。群晖已成功以 HTTP/1.1 拉取上一提交，部署配置尚未完成。不再擅自增加密码复杂度要求。

- 第五轮：按用户要求增加真实 Web「网关设置」界面和认证 API，覆盖 OpenList、115目录、云端域名、Emby、STRM、QB 连接和路径配置；原 .env 作为初始值，保存至 data/service-settings.json 后立即切换运行配置，重启保留；不回显凭证，运行中任务结束前禁止变更配置。端口/挂载/登录密码/出口限速仍属部署层，上传与删除策略未放宽。新增持久化和认证回归测试源码，本轮尚未执行测试或实机升级。以本开发分支 HEAD 为最新源码，下一步升级已启动的群晖容器，验证健康检查、可视化配置保存和云端目录连接。

- 第六轮：新增可视化迁移来源与目标选择、目录递归预览（保留层级）、冲突与过期预览检查、明确提交至原任务队列，以及容器实际挂载和目录列出权限诊断。现有100文件队列容量不变；未新增自动删除、自动云端子目录创建或放开上传。本轮在隔离 Linux 中使用原始源码 ZIP 的 gateway.py（Git blob cded5f91e90725d19342bd513aa09fc228773407）及新模块运行12项测试通过（原始6项、新增6项）；新独立 JS 通过 Node 语法检查，新增模块、测试及 JS 的 Git blob 与实测文件 SHA 一致。未运行最新分支全量回归或浏览器交互测试，未升级群晖。下一步在群晖升级后完成实际挂载、HTTPS入口、115连接及核验任务测试；再开发大批量持久化队列、自动创建目标目录、真实出口限速与完整清理证据链。
