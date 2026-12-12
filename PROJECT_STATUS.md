# PROJECT_STATUS

- 项目：NAS Cloud Gateway；仓库 https://github.com/chaidanzhuyanjia/NAS-Cloud-Gateway 。权威分支 `main`（新建空仓库首次完整导入，无稳定旧版被覆盖）；当前提交以该分支 HEAD 为准。原始本地源码基线：`151f75ebf16350e9f866d83096bdf103a52c2783`，原本地分支 `dev/gateway-initial`。
- 开发环境：当前隔离 Linux/Python 环境，非群晖实机；部署目标 Volume1 Docker Compose，推荐目录 `/volume1/docker/nas-cloud-gateway`。无 GitHub Actions。
- 已完成并本地验证：Basic 认证、路径校验、只读本地文件下载及 Range、OpenList 直链规则、批量任务、SHA-1 匹配及不匹配、同名上传阻止、硬链接预检、任务中断标记。前端通过 JavaScript 语法检查。
- 已实现但未实机验证：OpenList 115 浏览/上传、302 客户端直连、QB Web API 查询、Docker Compose 镜像构建及部署。秒传命中、公网上行限速均未验证，上传默认禁用。
- 未完成：STRM 精确对应与真实播放验证、全 inode 路径清理及安全删除、实际字节流量监控、DSM 独立图标、各原生服务和播放器接入。WebDAV 由 OpenList 提供，需要实机验证。当前没有删除 API。
- 废弃/禁止：通用 NAS 全流量 302、改写已有 Emby 8099、扫描或接入 Immich、付费公网服务器、GitHub CI、未验证文件删除。
- 最近修改：将独立首轮源码、测试、中文界面、部署模板及测试记录同步至新建 GitHub 仓库；本轮未修改功能源码，未执行新 NAS 实机测试。测试见 `TEST_RESULTS.txt`。
- 现场状态（用户确认）：OpenList 尚未安装、部署或配置；网关尚未实机部署。现有 Emby 8099、MoviePilot 和 Immich 保持原样。
- 下一轮：先在 `/volume1/docker/openlist/data` 部署独立官方 OpenList 稳定版容器（建议 5244，检查端口冲突）；用户完成独立 115 开放平台授权，避免复用 MoviePilot 正在刷新的令牌或使其失效。仅局域网或受控 HTTPS 访问。核实 302/Range、专用媒体目录和容器网络后接入网关；验证实际公网出口 1 Mbps 约束前保持上传禁用。之后验证 QB 路径、STRM 映射和清理验收。严禁未验收即删除本地影视源文件。
- 本次仅更新部署状态与下一轮任务，未操作群晖或执行新测试。
