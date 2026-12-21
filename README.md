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

## 在 CNB 发布和部署

普通 push 沿用 GitHub 同步。推送版本 Tag 后，CNB 构建并测试 linux/amd64 镜像，推送至 `docker.cnb.cool/mintimate/rime/oh-my-rime-agent`。只有在 [Tag 页面](https://cnb.cool/Mintimate/rime/oh-my-rime-agent/-/tags) 选择生产部署后才会更新 FlagShip。

| 操作 | 结果 |
| --- | --- |
| 推送 `vX.Y.Z-rc.N` | 生成候选版镜像和提交标签，生产部署会拒绝候选版 |
| 推送 `vX.Y.Z` | 生成 `X.Y.Z`、`sha-<commit>` 和 `latest` 镜像标签，线上保持原版本 |
| 选中已构建的正式 Tag，点击「部署」并选择 `production` | 校验镜像后，按摘要更新 `oh-my-rime-agent` 项目的 `agent` 服务 |

1. 将变更合入主干，给包含 `.cnb/tag_deploy.yml` 和部署流水线的提交打新的正式 Tag。CNB 读取该 Tag 的代码，已有旧 Tag 不会补上部署配置。不要移动或覆盖旧 Tag。
2. 等待「Agent 镜像发布」成功。仓库管理员或负责人在所选 Tag 的部署页面确认生产发布。部署前检查镜像平台、版本、源提交并锁定摘要。部署串行执行，已有发布在进行时请等待其完成。
3. 插件通过 iSrvd 更新指定服务的镜像，沿用服务器上的 Compose、环境配置、数据目录和网络。重建会短暂中断正在进行的对话。流水线最后通过公网 `/health` 核对版本。若健康检查失败，查看 iSrvd 部署记录和容器日志。需要回退时选择上一个可部署的正式 Tag，或在 iSrvd 中恢复历史配置。数据库不会随镜像回退。

### 运行环境与凭据

- 初次安装时，以 `deploy/compose.yml` 为模板，使用已核实的镜像摘要，创建运行中的 `oh-my-rime-agent` 项目。项目目录为 `/srv/isrvd/container/oh-my-rime-agent`。提前创建 `./data` 并将属主设置为 `10001:10001`。迁移已有数据库时先暂停写入，用 SQLite 备份接口导出包含已提交 WAL 事务的副本，再检查完整性和属主。
- 在 iSrvd 维护项目的 `.env`（0600），用 `env_file` 注入。模型、知识库、沙箱凭据均保留在服务器。限制面板和 Docker 访问权限。Caddy 通过外部网络 `nexus-net` 访问 `oh-my-rime-agent:9001`，Agent 通过 `http://dify-sandbox-local:8194` 访问代理。执行沙箱只接入内部网络。检查沙箱用 `docker exec oh-my-rime-agent node build/check-sandbox.mjs`。
- 将 `OMR_ISRVD_TOKEN` 存入 `Mintimate/secret` 的 `oh-my-rime-agent-isrvd.yml`，仅授权本仓库、正式版本 Tag、`tag_deploy.production` 事件与指定摘要的部署插件。更新插件时同步更新密钥文件的 `allow_images`。专用账号需要 `GET /api/overview/version`、`GET /api/docker/containers` 和 `PUT /api/compose/docker/:name`。该重部署权限覆盖其他 Compose 项目，须保护版本 Tag 和流水线变更，令牌到期前需轮换。
- 原 `deploy/reconcile.py` 依赖轮询 `latest`，切换后保持停用，避免覆盖手动选定的生产版本。

配置参考 [CNB 自定义部署流程](https://docs.cnb.cool/zh/build/deploy.html) 和 [iSrvd 部署插件](https://cnb.cool/bring/tools/isrvddeploy)。
