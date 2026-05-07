# AI辩论赛系统 (Debate Arena)

基于 Agora 的多Agent辩论系统，让三个TRAE Agent（正方、反方、裁判）自动进行完整的辩论赛。

## 系统架构

```
┌─────────────────────────────────────────────────────────────┐
│                     AI 辩论赛系统                            │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│   ┌─────────────┐     ┌─────────────┐     ┌─────────────┐ │
│   │  正方TRAE   │     │  反方TRAE   │     │  裁判TRAE   │ │
│   │ affirmative │     │   negative  │     │    judge    │ │
│   └──────┬──────┘     └──────┬──────┘     └──────┬──────┘ │
│          │                    │                    │        │
│          │        ┌───────────┴───────────┐        │        │
│          │        │                       │        │        │
│          ▼        ▼                       ▼        ▼        │
│   ┌─────────────────────────────────────────────┐          │
│   │              共享文件系统                     │          │
│   │   ├── announcements/ (裁判公告)              │          │
│   │   ├── transcripts/ (辩论记录)               │          │
│   │   └── judge_reports/ (裁判报告)             │          │
│   └─────────────────────────────────────────────┘          │
│                          │                                 │
│                          ▼                                 │
│   ┌─────────────────────────────────────────────┐          │
│   │         Agora 协调服务 (port 8900)            │          │
│   │         • 发言顺序控制                         │          │
│   │         • 消息传递                            │          │
│   │         • 状态同步                            │          │
│   └─────────────────────────────────────────────┘          │
│                          │                                 │
│                          ▼                                 │
│   ┌─────────────────────────────────────────────┐          │
│   │          Debate Manager (管理器)             │          │
│   │         • 流程控制                           │          │
│   │         • 公告发布                           │          │
│   │         • 阶段切换                           │          │
│   └─────────────────────────────────────────────┘          │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

## 辩论流程

```
准备阶段 (10分钟)
    ↓
开场陈述 (正方→反方, 2轮)
    ↓
驳论阶段 (正方→反方, 3轮)
    ↓
自由辩论 (交替发言, 10条)
    ↓
总结陈词 (反方→正方)
    ↓
结束
```

## 文件结构

```
debate-arena/
├── debate.yaml              # 配置文件
├── debate_manager.py        # 辩论管理器
├── trae_bridge.py           # TRAE桥接脚本
│
├── config/                  # 配置文件
│   ├── topic.txt            # 辩题
│   ├── rules.txt            # 辩论规则
│   └── current_phase.txt     # 当前阶段
│
├── affirmative/             # 正方文件夹
│   ├── preparation/         # 准备材料 (仅正方可见)
│   ├── openings/            # 开场陈述
│   ├── rebuttals/           # 驳论
│   ├── free_debate/         # 自由辩论
│   ├── closings/            # 总结陈词
│   ├── announcements/ ───────┼──→ shared/announcements
│   ├── transcripts/  ───────┼──→ shared/transcripts
│   └── judge_reports/ ──────┼──→ shared/judge_reports
│
├── negative/                # 反方文件夹
│   ├── preparation/         # 准备材料 (仅反方可见)
│   ├── openings/            # 开场陈述
│   ├── rebuttals/           # 驳论
│   ├── free_debate/         # 自由辩论
│   ├── closings/            # 总结陈词
│   ├── announcements/ ───────┼──→ shared/announcements
│   ├── transcripts/  ───────┼──→ shared/transcripts
│   └── judge_reports/ ──────┼──→ shared/judge_reports
│
├── judge/                   # 裁判文件夹
│   ├── reports/             # 裁判报告
│   ├── announcements/ ───────┼──→ shared/announcements
│   ├── transcripts/  ───────┼──→ shared/transcripts
│   └── judge_reports/ ──────┼──→ shared/judge_reports
│
├── shared/                  # 共享文件夹
│   ├── announcements/       # 裁判公告 (可读)
│   ├── transcripts/         # 辩论记录 (可读写)
│   └── judge_reports/       # 裁判报告 (可读)
│
├── prompts/                 # 角色提示词
│   ├── judge.md             # 裁判提示词
│   ├── affirmative.md        # 正方提示词
│   └── negative.md          # 反方提示词
│
└── logs/                    # 日志和导出
    └── debate_export.json   # 辩论记录导出
```

## 安装

1. 确保已安装Python 3.10+
2. 安装依赖:
   ```bash
   pip install fastapi uvicorn pydantic requests pyyaml
   ```

3. 进入agora目录安装:
   ```bash
   cd ../agora
   pip install -r requirements.txt
   ```

## 使用方法

### 方法一：完全自动化运行（推荐）

```bash
cd /workspace/debate-arena
python debate_manager.py
```

管理器会自动:
1. 创建所有目录和快捷方式
2. 启动Agora服务
3. 创建辩论房间
4. 自动运行所有辩论阶段

### 方法二：分步运行

**步骤1: 启动Agora服务**
```bash
cd /workspace
python agora/agora.py --port 8900
```

**步骤2: 启动管理器（仅流程控制，不包含TRAE）**
```bash
cd /workspace/debate-arena
python debate_manager.py --config debate.yaml
```

**步骤3: 分别启动三个TRAE桥接**
```bash
# 终端1: 正方
python trae_bridge.py --role affirmative --room-id <room_id>

# 终端2: 反方
python trae_bridge.py --role negative --room-id <room_id>

# 终端3: 裁判
python trae_bridge.py --role judge --room-id <room_id>
```

## 配置辩题

编辑 `debate.yaml`:

```yaml
topic: "你的辩题"
topic_summary: "辩题说明"

affirmative:
  name: "正方名称"
  position: "正方立场"

negative:
  name: "反方名称"
  position: "反方立场"
```

## 快捷方式说明

系统使用快捷方式实现"单向透明":

```
✅ 正方可见: 自己准备 + 共享发言 + 裁判报告
❌ 正方不可见: 反方准备

✅ 反方可见: 自己准备 + 共享发言 + 裁判报告
❌ 反方不可见: 正方准备

✅ 裁判可见: 所有公开发言和报告
❌ 裁判可见: 各方私下准备材料（无快捷方式）
```

## 自定义角色提示词

如需自定义TRAE的行为，修改 `prompts/` 下的文件:

- `judge.md` - 裁判的职责和行为规范
- `affirmative.md` - 正方辩手的策略和提示
- `negative.md` - 反方辩手的策略和提示

## 扩展功能

### 添加评分功能

修改 `prompts/judge.md`，添加评分逻辑:

```markdown
## 评分标准
- 论点清晰度: 1-10分
- 论据充分度: 1-10分
- 反驳有效性: 1-10分
- 逻辑严密性: 1-10分

最终得分 = (论点+论据+反驳+逻辑) / 4
```

### 添加观众角色

修改 `debate.yaml`:

```yaml
audience:
  - name: "观众1"
  - name: "观众2"
```

修改 `agora.py` 中的 `agent_order` 包含观众。

## 注意事项

1. **确保端口8900可用**
2. **每个TRAE需要在独立终端运行**
3. **快捷方式创建可能需要管理员权限**
4. **建议使用Linux/Mac，Windows可能需要调整路径**

## 故障排除

**问题: Agora启动失败**
- 检查端口是否被占用: `netstat -an | grep 8900`
- 查看agora日志

**问题: TRAE连接失败**
- 确认房间ID正确
- 确认Agora服务正在运行

**问题: 快捷方式创建失败**
- Linux: 检查是否有权限创建符号链接
- Windows: 可能需要管理员权限或使用 Junction

## License

MIT License
