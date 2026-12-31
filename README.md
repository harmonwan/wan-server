# 玩服务（Wan Server）

自托管订阅与规则服务：把上游的 TVBox 订阅、IPTV 直播清单、sing-box 配置统一收拢到自己的域名下，每天自动更新，同时提供状态 API、Swagger 文档和官网页面。

线上实例：`https://api.ethanwan.cn`（官网 `https://ethanwan.cn`）

## 功能特性

### TVBox 订阅

- **单仓配置** `config.json`：读取 `tvbox-aggregator/input/tvbox_urls.json` 的 `single` 段（分组 → 多个 URL 主备，失败间隔 3 秒切换）；支持解析部分站点伪装的响应体（伪装成图片的 base64 内容）；校验 `spider` jar 可达（HEAD/GET 探测），jar 不可达则换下一个 URL；清洗内容（剔除 `push_agent` 站点、重命名部分 `csp_*` 站点）。
- **多仓订阅** `config_multi.json`：读取同一文件的 `multi` 数组（按顺序主备），校验顶层 `urls` 为非空数组且至少一条合法 `http(s)` 地址，原样保存。
- 上游聚合由 GitHub Actions 每日运行 `tvbox-aggregator/scripts/tvbox_aggregator.py` 生成并提交；服务端调度器再从 GitHub 拉取到 `server/output/tvbox/`。

### IPTV 清单

- `iptv-aggregator/scripts/iptv_aggregator.py` 读取 `iptv-aggregator/input/iptv_urls.txt` 聚合上游 M3U，解析频道后用 ffmpeg 检测可用性、流畅度与码率，排序输出 `iptv-aggregator/output/playlist.m3u`。
- 检测结果带缓存（`whitelist_cache.json`，每周日清空），减少重复探测。
- 服务端保留 `IptvScheduler`（定时从 GitHub 同步 `playlist.m3u`）；当前 `main.py` 启动的调度线程不包含 IPTV，GitHub Actions 的 IPTV 工作流也已注释停用。

### sing-box 配置

服务端每天拉取一次机场订阅（UA 固定 `sing-box`），加工后输出 `server/output/proxy/singbox.json`：

- **节点探活**：按协议类型做 TCP / UDP（`hysteria2`、`tuic` 走 UDP）连通性探测，全部不可达时本次不同步。
- **国家标签**：解析节点域名 → IP 归属地 → 标签关键词推断，为节点 tag 追加国家代码（如 `-JP`）。
- **配置标准化**：统一本地监听端口（默认 `7890`）、对齐 TUN HTTP 代理端口、清理冗余 `certificate` 与 `geoip-cn`、修复 DNS `detour` 与失效的 outbound 引用、`sniff` 规则前置。
- **自维护规则集**：
  - `Direct_All.json`：实测可直连的 A 级域名，规则集优先级最高，命中强制 `direct`；
  - `Global_All.json`：需要代理的域名，指向第一个 selector 出口；
  - `geosite-cn.srs`：采集官方 `SagerNet/sing-geosite` 二进制规则集，供 DNS 分流使用；
  - 自有域名（`ethanwan.cn`）强制直连：DNS 走真实解析（跳过 fakeip）+ 路由 `direct`，开着代理也能访问本机服务；
  - 另有一组特殊域名后缀/精确域名强制走代理。

### GitHub 资源加速

`server/utils/github_accel.py` 是三类资源（规则集 / TVBox / IPTV）共用的加速模块：

- 候选源统一配置在 `config.json` 顶层的 `proxy_domains`，可混放 jsDelivr 系与 gh-proxy 系域名，按域名特征自动识别 URL 拼法；
- 并发探测同一个探针文件，取耗时最短的源；进程级单例 + 12 小时缓存，`main.py` 启动时预热一次，运行期零重复测速；
- 全部候选失败时退回第一个候选（仅防空值，不构成回退链）。

### 其他

- **nano 每日签到**：每天定时查询并签到领取流量；token 失效时用配置的账号密码自动登录，并把新 token 原子回写 `config.json`。
- **官网**：`website/index.html` 为单文件静态页，主域名访问 `/` 返回官网（`api.ethanwan.cn` 仍跳转 `/docs`）。
- **状态与统计 API**：健康检查、连通性、服务时间、动态路由统计。

## 目录结构

```
wan-server/
├── main.py                      # FastAPI 入口，启动调度线程
├── website/                     # 官网单文件静态页
├── server/
│   ├── api/
│   │   ├── base/                # 统一响应、路由注册（根路径直挂业务分组）
│   │   ├── common/              # 健康检查、状态、统计、时间
│   │   ├── iptv/                # IPTV 清单下发
│   │   ├── proxy/               # sing-box 配置下发
│   │   └── tvbox/               # TVBox 单仓 / 多仓配置下发
│   ├── schedulers/              # TVBox / IPTV / Proxy / nano 签到 调度器
│   ├── utils/                   # 加速、探测、DNS、地理归属、配置构建等
│   ├── input/config.json        # 运行配置（不入库，含密钥）
│   └── output/                  # 同步结果（tvbox/ iptv/ proxy/）
├── tvbox-aggregator/            # TVBox 单仓 + 多仓聚合脚本与输入输出
├── iptv-aggregator/             # IPTV 聚合与 ffmpeg 检测脚本
├── singbox-rules/               # Global / Direct / geosite-cn 规则集构建
├── tests/                       # 单元测试
└── .github/workflows/           # 每日规则集/TVBox 聚合、镜像构建
```

## 快速开始

### Docker 运行

```bash
docker run -d \
  --name wan-server \
  -p 8016:8016 \
  -v $(pwd)/server/input:/app/server/input \
  -v $(pwd)/server/output:/app/server/output \
  -e TZ=Asia/Shanghai \
  --restart unless-stopped \
  ghcr.io/harmonwan/wan-server:latest
```

或使用 `docker-compose.yml`：

```bash
docker compose up -d
```

启动前需在 `server/input/config.json` 准备好配置（该目录被 gitignore，不随仓库分发）。启动后访问 `http://localhost:8016/` 为官网，`/docs` 为 Swagger 文档。

### 配置说明（`server/input/config.json`）

```json
{
  "request_timeout": 10,
  "proxy_domains": [
    "https://cdn.jsdmirror.com",
    "https://fastly.jsdelivr.net",
    "https://gh-proxy.org",
    "https://gh-proxy.com"
  ],
  "tvbox": {
    "source_url": "https://raw.githubusercontent.com/harmonwan/wan-server/main/tvbox-aggregator/output/config.json",
    "multi_source_url": "https://raw.githubusercontent.com/harmonwan/wan-server/main/tvbox-aggregator/output/config_multi.json",
    "use_proxy": true,
    "output_dir": "tvbox",
    "output_file": "config.json",
    "multi_output_file": "config_multi.json",
    "schedule_time": "06:00"
  },
  "iptv": {
    "source_url": "https://raw.githubusercontent.com/harmonwan/wan-server/main/iptv-aggregator/output/playlist.m3u",
    "use_proxy": true,
    "output_dir": "iptv",
    "output_file": "playlist.m3u",
    "schedule_time": "06:30"
  },
  "proxy": {
    "proxy_url": "https://your-subscription.example/singbox",
    "output_dir": "proxy",
    "output_file": "singbox.json",
    "schedule_time": "07:00",
    "fixed_listen_port": 7890
  },
  "nano": {
    "token": "<JWT>",
    "email": "<email>",
    "password": "<password>",
    "api_base": "https://47.83.147.68",
    "schedule_time": "01:00"
  }
}
```

说明：

- `proxy_domains` 不填时使用 `server/utils/constants.py` 的默认候选池；填了则以配置为准。
- `nano` 段为必填（服务启动时会创建签到调度线程）；不需要签到功能时，从 `main.py` 的调度线程元组中移除 `nano_checkin_scheduler`。
- `iptv` 段为保留配置，按需可单独运行 `PYTHONPATH=. python server/schedulers/iptv_scheduler.py`。

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 官网页面（Host 为 `api.ethanwan.cn` 时跳转 `/docs`） |
| GET | `/docs` | Swagger 文档 |
| GET | `/health` | 服务存活检查 |
| GET | `/common/stats` | API 统计与动态路由列表 |
| GET | `/common/health` | 健康检查 |
| GET | `/common/ping` | 连通性与当前时间 |
| GET | `/common/status` | 服务状态摘要 |
| GET | `/common/time` | 服务器当前时间 |
| GET | `/tvbox/config.json` | TVBox 单仓配置 |
| GET | `/tvbox/config_multi.json` | TVBox 多仓订阅 |
| GET | `/iptv/playlist.m3u` | IPTV 直播清单（M3U） |
| GET | `/iptv/{file_name:path}` | IPTV 目录下其他文件 |
| GET | `/proxy/singbox.json` | sing-box 客户端配置 |

## 定时任务

服务进程内调度（每天定时，启动时立即执行一次）：

| 任务 | 默认时间 | 说明 |
| --- | --- | --- |
| nano 签到 | 01:00 | 查询并签到，token 失效自动登录回写 |
| TVBox 同步 | 06:00 | 拉取单仓 + 多仓配置 |
| Proxy 同步 | 07:00 | 拉取并加工 sing-box 配置 |

GitHub Actions 定时任务：

| 工作流 | 时间（北京时间） | 说明 |
| --- | --- | --- |
| `tvbox-aggregator.yml` | 每日 00:00 | 聚合 TVBox 单仓/多仓并提交输出 |
| `singbox-rules.yml` | 每日 01:00 | 更新 Global / Direct / geosite-cn 规则集 |
| `iptv-aggregator.yml` | 已停用（注释） | IPTV 聚合检测 |
| `docker-build.yml` | 推 `v*` tag 触发 | 构建 amd64/arm64 镜像并发布 Release |

## 本地开发

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py      # 监听 0.0.0.0:8016
```

单元测试：

```bash
.venv/bin/python -m unittest discover -s tests -v
```

聚合脚本也可单独运行：

```bash
python tvbox-aggregator/scripts/tvbox_aggregator.py
python iptv-aggregator/scripts/iptv_aggregator.py     # 需要本机安装 ffmpeg
python singbox-rules/scripts/build_rules.py
```

## 发布

推送 `v*.*.*` tag 会触发 `Docker Build and Push`，构建 `linux/amd64` 与 `linux/arm64` 镜像推送到 GHCR，并生成 GitHub Release：

```bash
git tag vX.Y.Z
git push origin vX.Y.Z
```

部署端把 `docker-compose.yml` 中的镜像 tag 改为新版本后执行 `docker compose pull && docker compose up -d`。
