# PROJECT_STATUS

- 项目：NAS Cloud Gateway；仓库 https://github.com/chaidanzhuyanjia/NAS-Cloud-Gateway 。已确认原始权威分支 `main`，本轮开发分支 `dev/deployment-diagnostics`，基于 `df3a1f1153409ab433d3ad9fa3e19ca15a526e90`。本轮代码以开发分支 HEAD 为准，未合并 main。
- 开发环境：隔离 Linux/Python（FastAPI 0.128.2、httpx 0.28.1、uvicorn 0.48.0），部署目标 Volume1 Docker Compose，`/volume1/docker/nas-cloud-gateway`。不使用 GitHub Actions。
- 现场：用户截图确认 OpenList 容器启动、5244 已监听，数据目录 `/volume1/docker/openlist/data`；115 开放平台授权和实际直连未确认。OpenList 独立 SPK 已有 UI 注册链接，桌面显示未验收；不是网关主线阻塞。NAS Cloud Gateway 尚未部署。保留 Emby 8099、MoviePilot、Immich 和其他容器。
- 已完成：原有 Basic 认证、路径校验、Range、OpenList 直链规则、批量任务、SHA-1、同名上传阻止、任务中断处理、清理预检；本轮新增云端连接和路由诊断、STRM 完整路径匹配（仅明确路径式映射）、限量同 inode 扫描、对应中文管理界面及配置文档。
- 测试：隔离环境 unittest 11/11 通过；Python compileall 与 Node 语法检查通过。未构建 Docker 镜像，未修改群晖、未连接真实 115/QB、未验证公网流量、秒传或客户端播放。
- 待完成：接入实际 OpenList 授权及 HTTPS，检查真实 STRM 格式（pickcode 等尚不支持）、专用媒体目录和 QB 路径映射；验证外网 302/Range、实际流量和 1 Mbps 出口限速；之后完成迁移/安全清理闭环、DSM 网关图标、WebDAV 实测及客户端/原生套件适配。
- 禁止/废弃：通用 NAS 全流量 302、改写已有 Emby 8099、扫描或接入 Immich、付费公网服务器、GitHub CI、未验证文件删除。媒体挂载只读，上传默认禁用，没有删除 API。
- 下一轮：基于实机配置先部署网关并执行只读诊断，再根据真实 STRM 格式适配。不得将路径匹配、云端元数据或同 inode 定位单独视为删除授权或真实播放验收。
