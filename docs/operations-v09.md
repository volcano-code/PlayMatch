# PlayMatch v0.9 P4.3 单机 HTTPS 部署

**从 P4.1 升级时请先备份并准备代理密钥。** 沿用旧版 Compose 命令备份旧库，随后在私有环境文件中增加 `PLAYMATCH_PROXY_SECRET`，再用新版本执行预检。迁移 0013 会保留用户和已登录会话，所有旧邮箱初始为未验证。

[生产叠加配置](../compose.production.yaml)适用于一台 Linux 主机。先保留默认回环绑定做封闭验收。访问路径为浏览器 → Nginx TLS → Next.js → API。数据库、推荐 worker、API 和 Web 均无宿主机发布端口。单机、单 API 进程仍有单点故障。

## 先在临时环境演练

需要 Python 3.12 或 3.13、uv、OpenSSL、Docker Engine、支持 [`!reset` 合并](https://docs.docker.com/reference/compose-file/merge/)和 `up --wait` 的 Compose 插件及 Buildx。在仓库根目录使用本机 Docker 上下文运行。首次构建需要拉取镜像和锁定依赖。无需实际域名、供应商凭据或模型。

```bash
uv sync --frozen --extra dev
uv run --frozen python scripts/smoke_production.py --disposable
```

脚本生成随机项目名、一次性证书和合成账号，在 `127.0.0.1` 随机端口用临时信任链验证 HTTPS。它检查错误 Host、跨站写入、Secure 会话和内部端点隔离。两台合成客户端经 HTTPS 验证额度隔离，演练先禁用中国区查价并验证配置，再请求 CN 报价路径，避免外部请求。暂停 worker 32 秒后提交任务，确认服务未就绪且一条任务排队。收到 SSE 进度才解除暂停，随后检查完成事件、结果和恢复就绪。最后将备份恢复到新库，停掉临时应用，切换并复查心跳、会话、结果和事件。

退出时清理该临时项目的容器、数据卷、网络和本地构建镜像。如果进程被强制中止，先核实临时项目归属再处理残留资源。**请勿将演练的清理参数用于保留数据的项目。**

## 准备受管主机

1. 使用独立项目 `playmatch-production` 和卷 `playmatch-production_postgres-data`。首次启用会使用独立库。迁移已有数据时先按[备份与恢复手册](backup-v09.md)建立恢复点，核实新库，避免直接复用开发卷。为数据库、备份与恢复临时文件预留空间。
2. 在仓库外建立仅操作账户可读写的 `/etc/playmatch` 目录。在 `/etc/playmatch/tls` 放置 PEM 格式的 `fullchain.pem` 和匹配的无口令 `privkey.pem`。证书需在有效期内，SAN 包含访问主机名或规范 IPv4，证书文件按叶证书到中间证书排序。私钥权限设为 `0600` 或更严格，确保 Nginx 主进程能读取绑定挂载。参见 [Nginx HTTPS 配置](https://nginx.org/en/docs/http/configuring_https_servers.html)。
3. 用受控密钥管理工具写入 `/etc/playmatch/production.env`，权限 `0600`。分别为下面留空的数据库密码和代理密钥生成两个独立的 32 字节随机值，转成十六进制再填入。不得把真实文件放进版本库或镜像。轮换既有数据库密码时还要同步修改数据库角色。

```dotenv
PLAYMATCH_PUBLIC_AUTHORITY=playmatch.example.test
PLAYMATCH_BIND_IP=127.0.0.1
PLAYMATCH_HTTPS_PORT=443
PLAYMATCH_TLS_DIR=/etc/playmatch/tls
POSTGRES_PASSWORD=
PLAYMATCH_DB_NAME=playmatch
PLAYMATCH_PROXY_SECRET=
ACCOUNT_EMAIL_ENABLED=false
STEAM_CN_PRICES_ENABLED=false
```

[中国区报价](regional-prices-v09.md)默认开启。上面的生产示例先将它关闭。核对来源适用范围和目标网络后可设为 `true`，重新创建 API 与 worker。

[客户端限流](client-limits-v09.md)要求网关、Web 和 API 同步轮换代理密钥。不要输出 `nginx -T` 的渲染结果。账户邮件默认关闭。启用前按[账户邮件配置](account-mail-v09.md)另行准备 SMTP 凭据和验证码密钥，完成验收。

替换示例域名。`PLAYMATCH_PUBLIC_AUTHORITY` 只填小写主机名或规范 IPv4，省略 `https://`、路径和默认端口。直接使用 8443 时写成 `playmatch.example.test:8443` 并同步设置 `PLAYMATCH_HTTPS_PORT=8443`。默认仅本机可连。更改绑定前先落实网络访问控制。此模板只提供 TLS 入口，不提供 80 端口、自动签发、续期或跨端口转发。

## 预检与启动

使用干净的部署 Shell，核对 Docker 上下文。清除残留的 `COMPOSE_*`、`PLAYMATCH_*`、数据库和供应商变量。[Shell 变量可能覆盖环境文件](https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/)。预检与启动要在同一工作目录、同一环境下连续执行。请勿把 `docker compose config` 或容器环境转储写入日志。

以下命令用于首次启动。升级已有实例前先完成下节的备份和停写。

```bash
set -eu
env_file=/etc/playmatch/production.env
dc=(docker compose --env-file "$env_file" -f compose.yaml -f compose.production.yaml)
expected_db=playmatch
uv run --frozen python scripts/check_production.py \
  --env-file "$env_file" --expected-database "$expected_db"
"${dc[@]}" up -d --build --wait --wait-timeout 150
"${dc[@]}" exec -T api python -c \
  'import httpx; print(httpx.get("http://127.0.0.1:8000/readyz", timeout=5, trust_env=False).raise_for_status().json())'
```

使用受管私有 CA 时，给预检命令加 `--ca-file /etc/playmatch/ca.pem`，并让访问端信任对应 CA。预检解析全部服务与可选 profile，检查项目、卷、端口、四个运行进程的 HTTPS 来源、Secure Cookie、外置 worker、数据库目标及凭据要求。TLS 内存握手检验证书、信任链和私钥。预检不连接数据库或外部站点。启动后在真实客户端访问配置的 HTTPS 地址，实测注册、推荐、事件流和故障告警。`nginx -t` 仅检查配置。

## 升级与运行

- **版本升级**。备份并暂停接入，停止旧 API 与全部 worker，含已启用的目录同步与资料补全。新 API 先完成 Alembic `0013`，随后再启动同版本 worker。切换恢复库前对照独立恢复记录，将环境文件中的 `PLAYMATCH_DB_NAME` 和命令中的 `expected_db` 分别设为已核验的 `playmatch_restore_…` 目标。不要从同一个变量推导两者。核对[切换与回退步骤](backup-v09.md#人工切换与回退)。保留原库，后续备份指定实际目标库。
- **证书轮换**。提前监控到期时间，替换两个文件后重跑预检。文件只读挂载，原子替换后用 `"${dc[@]}" up -d --no-deps --force-recreate --wait gateway` 重新挂载。用受信客户端复核证书和 `/api/v1/capabilities`。保留可用旧证书以备切回。
- **监控**。按[指标与心跳说明](monitoring-v09.md)从内网探测 `/readyz` 和抓取 `/metrics`。`/health` 不依赖 worker。故障时先看依赖布尔值、积压与等待时间，再查各服务状态。不要把探针直接开放到公网。[网关](../infra/https.conf.template)关闭[响应缓冲](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_buffering)以便接收 SSE。
- **备份**。按恢复点要求安排定时备份、清单摘要独立保管、加密异地留存、保留策略及定期恢复演练。归档含账号与会话，工具本身不加密。只有临时项目的自动测试会切换运行库。

## 公网发布前

在目标环境完成域名、证书续期、主机加固、网络策略、受信入口限流、密钥轮换、告警通知与故障演练。当前模板按网关的直接来源地址限流。NAT、负载均衡或 CDN 后的用户可能共享同一出口，需在实际网络核实。还需验证真实邮件送达和灰度容量，审查供应商授权及隐私保留策略。在真实站点测量持续可用性、可恢复的数据时间点和恢复耗时。本仓库没有启动任何长期备份或监控服务。
