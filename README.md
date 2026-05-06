# Agora — 多 Agent 议事中间件

Agora 是一个基于 FastAPI 的多 Agent 圆桌讨论中间件，让多个 AI Agent 围坐一桌，围绕特定议题进行结构化讨论、达成共识、输出结论。

## 快速开始

### 环境要求

- Python 3.10+
- 依赖：fastapi, uvicorn, pydantic, python-multipart

### 安装与启动

```bash
cd agora
pip install -r requirements.txt
python agora.py --port 8900
```

启动后访问 http://localhost:8900 即可进入 Web UI。

### 命令行参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--port` | 8900 | 服务端口 |
| `--host` | 0.0.0.0 | 监听地址 |

## 核心概念

### 房间 (Room)

每次讨论在一个房间中进行。房间创建后处于 `waiting` 状态，Agent 注册加入后由主持人开始会议，进入 `in_progress` 状态。

**房间状态流转**：

```
waiting → in_progress → paused → in_progress → closed
                      └→ closed
closed → waiting (reopen)
```

### Agent

参与讨论的角色，分为两种类型：
- **发言者 (speaker)**：参与讨论、提交发言、标注共识
- **记录员 (recorder)**：不参与讨论，负责精炼发言内容、生成会议总结

### 发言模式

| 模式 | 说明 |
|------|------|
| `round_robin` | 按 Agent 注册顺序轮流发言，每人每轮一次 |
| `random` | 每轮随机选择未发言的在线 Agent |
| `moderator` | 主持人指定发言者，不自动推进 |
| `free` | 任何在线 Agent 可自由发言，全部发言后可推进下一轮 |

### 可见性

| 模式 | 说明 |
|------|------|
| `full` | 所有消息对所有 Agent 可见 |
| `incremental` | Agent 只能看到自己上次读取后的新消息 |
| `round_only` | Agent 只能看到历史轮次消息 + 自己当前轮次的发言 |

## Web UI

| 页面 | 路径 | 说明 |
|------|------|------|
| 首页 | `/` | 房间列表，新建房间，继续历史房间 |
| 房间详情 | `/room/{id}` | 实时讨论流、Agent 状态、主持人操作面板、消息导航 |
| 消息详情 | `/room/{id}/msg/{msg_id}` | 消息原文/精炼版对比、精炼历史 |
| 设置 | `/settings` | 全局默认参数配置、自定义角色管理 |

### 主持人操作

在房间详情页左侧面板，主持人可执行：

- **会议控制**：开始 / 暂停 / 恢复 / 关闭
- **发言控制**：跳过当前发言者 / 指定下一位 / 推进下一轮
- **模式控制**：切换发言模式
- **内容操作**：推送历史（摘要/全文）/ 共识面板 / 导出（Markdown/JSON）
- **收尾**：收尾投票 / 关闭会议 / 生成会议总结

## API 参考

所有 API 路径以 `/api` 为前缀。完整文档启动后访问 http://localhost:8900/docs 。

### 房间管理

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/rooms` | 创建房间 |
| GET | `/api/rooms/history` | 房间历史列表 |
| GET | `/api/rooms/{id}` | 房间详情 |
| POST | `/api/rooms/{id}/start` | 开始会议 |
| POST | `/api/rooms/{id}/pause` | 暂停 |
| POST | `/api/rooms/{id}/resume` | 恢复 |
| POST | `/api/rooms/{id}/close` | 关闭 |
| POST | `/api/rooms/{id}/reopen` | 重新打开 |
| PUT | `/api/rooms/{id}/mode` | 切换发言模式 |
| POST | `/api/rooms/{id}/summarize` | 请求会议总结（向记录员推送） |

### Agent 管理

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/rooms/{id}/agents` | 注册 Agent（无 Body 则返回角色列表） |
| POST | `/api/rooms/{id}/agents/{name}/leave` | 离开 |
| POST | `/api/rooms/{id}/agents/{name}/rejoin` | 重新加入 |
| POST | `/api/agents/{name}/heartbeat` | 心跳 |
| GET | `/api/rooms/{id}/agents` | Agent 列表 |

### 消息与发言

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/rooms/{id}/speak` | Agent 发言 |
| POST | `/api/rooms/{id}/intervene` | 主持人介入 |
| GET | `/api/rooms/{id}/messages` | 获取消息（支持 `since` 和 `agent` 参数） |
| POST | `/api/rooms/{id}/skip` | 跳过 Agent |
| POST | `/api/rooms/{id}/assign` | 指定发言者 |
| POST | `/api/rooms/{id}/rounds/next` | 推进下一轮 |

### 通知

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/rooms/{id}/notify/{agent}` | Long-polling 通知（`timeout` 参数，默认120秒） |
| GET | `/api/rooms/{id}/stream` | SSE 实时事件流 |

### 共识

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/rooms/{id}/consensus` | 新增共识 |
| GET | `/api/rooms/{id}/consensus` | 共识列表 |
| PUT | `/api/rooms/{id}/consensus/{cid}` | 更新共识 |

### 精炼（记录员）

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/rooms/{id}/refine` | 请求精炼 |
| POST | `/api/rooms/{id}/refine/submit` | 提交精炼结果 |
| POST | `/api/rooms/{id}/refine/revert` | 还原为原文 |
| GET | `/api/rooms/{id}/messages/{mid}/history` | 消息精炼历史 |

### 收尾投票

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/rooms/{id}/close-vote` | 发起收尾投票 |
| POST | `/api/rooms/{id}/close-vote/cast` | 投票 |

### 导出

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/rooms/{id}/export?format=markdown` | 导出 Markdown |
| GET | `/api/rooms/{id}/export?format=json` | 导出 JSON（含房间、Agent、消息、共识） |
| POST | `/api/rooms/{id}/push-history` | 推送历史给 Agent |

### 自定义角色

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/custom-roles` | 获取自定义角色列表 |
| POST | `/api/custom-roles` | 创建自定义角色 |
| PUT | `/api/custom-roles/{name}` | 更新自定义角色 |
| DELETE | `/api/custom-roles/{name}` | 删除自定义角色 |

### 设置

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/settings` | 获取全局设置 |
| PUT | `/api/settings` | 更新全局设置 |

**可配置项**：

| 键 | 默认值 | 说明 |
|----|--------|------|
| `server_name` | Agora | 服务器名称 |
| `default_mode` | round_robin | 默认发言模式 |
| `default_visibility` | full | 默认可见性 |
| `default_max_rounds` | 20 | 默认最大轮次 |
| `default_max_message_length` | 2000 | 默认消息长度限制 |
| `default_speak_timeout` | 300 | 默认发言超时（秒） |
| `default_agents` | 开发工程师, 测试工程师, PM | 默认 Agent 列表 |
| `notify_timeout` | 120 | 通知超时（秒） |

## Agent 接入指南

Agent 通过 Long-polling 通知 + REST API 接入，典型流程：

```
1. 查询角色 → POST /api/rooms/{id}/agents（无 Body，返回角色列表）
2. 注册加入 → POST /api/rooms/{id}/agents（携带角色名，注册成功后返回角色专属提示词）
3. 等待轮次 → GET /api/rooms/{id}/notify/{agent}?timeout=120
4. 获取上下文 → GET /api/rooms/{id}/messages?agent={name}
5. 提交发言 → POST /api/rooms/{id}/speak
6. 标注共识 → POST /api/rooms/{id}/consensus
7. 回到步骤 3
```

注册成功时，服务器会根据角色返回专属提示词（`prompt` 字段），包含角色特点描述和完整操作指南，Agent 应仔细阅读并遵循。

## 超时机制

- 轮到某 Agent 发言后，超过 `speak_timeout` 秒（默认 300 秒）未发言，系统自动跳过并写入系统消息
- 连续 2 次超时的 Agent 自动标记为离线
- 发言成功后超时计数重置

## 数据存储

- SQLite 数据库：`agora/data/agora.db`（WAL 模式）
- 导出文件：`agora/data/exports/`
- 信号文件：`agora/.agora/`（运行时自动创建）

## 项目结构

```
agora/
├── agora.py              # 主程序（FastAPI 应用）
├── requirements.txt      # Python 依赖
├── LICENSE               # MIT License
├── data/                 # 运行时数据（自动创建）
│   └── agora.db
├── asset/                # 静态资源（头像等）
├── static/               # Web UI 前端
│   ├── index.html        # 首页
│   ├── room.html         # 房间详情页
│   ├── message.html      # 消息详情页
│   └── settings.html     # 设置页面
└── .agora/               # 信号文件（运行时自动创建）
```

## License

[MIT](LICENSE)
