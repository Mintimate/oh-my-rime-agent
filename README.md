# oh-my-rime Agent

React 前端和 OpenAI Agents SDK 由同一个 Node.js 24 服务提供。服务检索 CNB 文档、生成 Rime 补丁，调用私有 Dify Sandbox 做 YAML 行号及缩进检查。无需安装 Dify 全套平台。

## 本地开发

复制 `.env.example` 为 `.env`，填写 OpenAI 兼容网关、模型名、CNB 知识库和 Dify Sandbox 的地址及密钥。直接在沙箱宿主机调试时用 `SANDBOX_BASE_URL=http://127.0.0.1:8194`。配置保存在服务端，不能使用 `VITE_` 前缀。

```sh
npm ci
npm run test:offline
npm run build:all
node --env-file=.env build/index.mjs
```

打开 http://127.0.0.1:9001 。如需前端热更新，用两个终端分别执行 `npm run dev:server` 和 `npm run dev`。本地数据位于 `data/agent.sqlite`。

## 接口

- `GET /health` 返回进程状态和镜像版本。此接口不调用模型。
- `POST /chat` 接收 JSON，使用 `makers-conversation-id` 传递随机会话 ID。支持 message、context、configFiles 和 pastedImages。响应为 SSE，保留 thinking、tool_call、tool_result、ai_response、usage、ping 和 error_message。只有收到 `[DONE]` 才表示回答正常完成。
- `POST /stop` 使用 JSON 字段 `conversation_id`，中止当前会话。浏览器通过 HttpOnly Cookie 隔离历史和停止操作。外部服务可配置独立的 `AGENT_SERVICE_TOKEN` 并带上 Bearer 请求头，使用随机的、已绑定用户的会话 ID。此选项提供共享服务命名空间，不能代替公网鉴权。

```sh
curl -N http://127.0.0.1:9001/chat \
  -H 'Content-Type: application/json' \
  -H "makers-conversation-id: $(uuidgen)" \
  -d '{"message":"小狼毫如何设置横向候选栏？"}'
```

当前单实例使用 SQLite，保留最近 10 批消息并按小时清理超过 7 天的记录。模型输入可能包含上传的配置摘要。存储卷按敏感数据保护。截图不写入会话历史。用户上传内容以字符串传入固定脚本，无任意代码执行 HTTP 接口。上游沙箱限制为 1 MiB 请求体，大于限制或执行失败时回退静态检查。

## 发布

普通 push 保留仓库同步，不部署。CNB 构建 linux/amd64 镜像并运行离线测试与容器健康检查。通过后推送到 `docker.cnb.cool/mintimate/rime/oh-my-rime-agent`。

- `vX.Y.Z-rc.N` 发布试用版本和提交标签，不更新生产。
- `vX.Y.Z` 发布正式版本、提交标签和 latest。只允许可信发布者创建版本标签，禁止覆盖已发布版本。

```sh
git tag -a v0.1.0 -m 'Release v0.1.0'
git push origin v0.1.0
```

## iSrvd 自动部署

在与沙箱同机的中控上使用 iSrvd 计划任务，依赖 Docker Compose v2 或更新版本、Python 3、PyYAML 和 flock。在宿主机创建名为 `nexus-net` 的用户自定义 Bridge 网络，并在 Caddy 和沙箱代理各自的 Compose 中声明该外部网络。Dify 执行容器只连接沙箱内部网络。

Agent 通过 `http://dify-sandbox-local:8194` 调用沙箱。Caddy 的上游使用 `oh-my-rime-agent:9001`，健康检查在容器内执行。无需向宿主机发布 9001。更新宿主机部署模板和脚本时，需同时更新 iSrvd 任务中对应的 SHA-256 校验值。

1. 在仅管理员可写的 `/srv/isrvd/omr-agent-deploy` 放置本仓库 `deploy/compose.yml` 和 `deploy/reconcile.py`。部署脚本是受信任的宿主机代码，改动后需审核并单独更新。
2. 首次将六个模型与知识库配置放入该目录的 `agent-runtime.env`，每行写一个 KEY=VALUE。脚本从本机 `/opt/dify-sandbox/config.yaml` 读取沙箱密钥，生成项目目录下的 `.env`（0600），完成后清除导入文件。也可以在 iSrvd 的项目编辑器中维护完整的八项配置并重建。Compose 使用 `env_file: .env` 注入运行环境。能查看容器详情的管理员可能看到变量值，请限制面板和 Docker 的访问权限。
3. 创建 iSrvd Shell 任务，执行 `python3 /srv/isrvd/omr-agent-deploy/reconcile.py`，首次手动运行，之后每 5 分钟检查一次。主控不向 CNB 发放管理令牌。仅拉取更高的正式版，按镜像摘要更新 `/srv/isrvd/container/oh-my-rime-agent/compose.yml`。项目通过 Compose 标签在 iSrvd 内管理。
4. `./data:/data` 对应 `/srv/isrvd/container/oh-my-rime-agent/data`。脚本在部署前创建目录并设置属主为 10001:10001。首次直接用 iSrvd 部署时需要提前创建该目录。迁移旧版时先暂停写入，用 SQLite 备份接口将 `/srv/oh-my-rime-agent/data/agent.sqlite` 连同已提交的 WAL 事务迁入新目录，检查数据库完整性和属主后再重建。公网接入前应配置 HTTPS、访问控制和限流。
5. 用 `docker inspect -f '{{.State.Health.Status}}' oh-my-rime-agent` 和 `docker exec oh-my-rime-agent node build/check-sandbox.mjs` 检查状态。面板创建的容器可能无法被 Compose CLI 识别。升级时脚本会先停止并保留这类旧容器，单独启动新容器，验证通过后再移除旧容器。升级失败会尝试恢复旧版，数据库不随镜像回退。核对日志、修复故障后再清除 `failed-digest` 或发布更高版本。
