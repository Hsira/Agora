#!/usr/bin/env python3
"""
TRAE Agent 桥接脚本 (TRAE Bridge)
将 TRAE Agent 连接到 Agora 辩论系统

用法:
  python trae_bridge.py --role affirmative  # 正方辩手
  python trae_bridge.py --role negative     # 反方辩手
  python trae_bridge.py --role judge       # 裁判
"""

import argparse
import json
import os
import time
import requests
from datetime import datetime
from pathlib import Path
from typing import Optional

BASE_PATH = Path("/workspace/debate-arena")
PROMPTS_PATH = BASE_PATH / "prompts"


class TRAEBridge:
    def __init__(self, role: str, room_id: Optional[str] = None):
        self.role = role
        self.room_id = room_id
        self.api_base = "http://localhost:8900/api"
        self.prompt = self._load_prompt()
        self.current_phase = "init"
        self.message_count = 0

    def _load_prompt(self) -> str:
        prompt_file = PROMPTS_PATH / f"{self.role}.md"
        if prompt_file.exists():
            with open(prompt_file, "r", encoding="utf-8") as f:
                return f.read()
        return ""

    def _wait_for_turn(self, timeout: int = 180) -> dict:
        url = f"{self.api_base}/rooms/{self.room_id}/notify/{self.role}"
        try:
            response = requests.get(url, params={"timeout": timeout}, timeout=timeout + 30)
            if response.status_code == 200:
                return response.json()
            return {"event": "error", "detail": f"HTTP {response.status_code}"}
        except requests.exceptions.Timeout:
            return {"event": "timeout"}
        except Exception as e:
            return {"event": "error", "detail": str(e)}

    def _get_context(self) -> dict:
        url = f"{self.api_base}/rooms/{self.room_id}/messages"
        try:
            response = requests.get(url, params={"agent": self.role}, timeout=10)
            if response.status_code == 200:
                data = response.json()
                return {
                    "messages": data.get("messages", []),
                    "total": data.get("total", 0)
                }
        except Exception as e:
            print(f"  [错误] 获取上下文失败: {e}")
        return {"messages": [], "total": 0}

    def _read_latest_announcement(self) -> Optional[str]:
        announcements_dir = BASE_PATH / "shared" / "announcements"
        if not announcements_dir.exists():
            return None

        files = sorted(announcements_dir.glob("*.md"), key=lambda p: p.stat().st_mtime)
        if files:
            with open(files[-1], "r", encoding="utf-8") as f:
                return f.read()
        return None

    def _read_transcripts(self) -> list:
        transcripts_dir = BASE_PATH / "shared" / "transcripts"
        if not transcripts_dir.exists():
            return []

        transcripts = []
        for f in sorted(transcripts_dir.glob("*.md"), key=lambda p: p.stat().st_mtime):
            with open(f, "r", encoding="utf-8") as file:
                content = file.read()
                if self.role not in ["affirmative", "negative"]:
                    transcripts.append(content)
                elif f"/{self.role}_" in str(f) or f"/negative_" in str(f) or f"/affirmative_" in str(f):
                    if f"/{self.role}_" in str(f):
                        transcripts.append(f"[你的发言] {content}")
                    else:
                        transcripts.append(f"[对方发言] {content}")
        return transcripts

    def _get_current_phase(self) -> str:
        phase_file = BASE_PATH / "config" / "current_phase.txt"
        if phase_file.exists():
            with open(phase_file, "r") as f:
                return f.read().strip()
        return "init"

    def _speak(self, content: str, mentions: list = None) -> Optional[dict]:
        url = f"{self.api_base}/rooms/{self.room_id}/speak"
        data = {
            "speaker": self.role,
            "content": content[:500] if len(content) > 500 else content,
            "mentions": mentions or ["judge"]
        }

        try:
            response = requests.post(url, json=data, timeout=30)
            if response.status_code == 200:
                self.message_count += 1
                return response.json()
            else:
                print(f"  [错误] 发言失败: {response.status_code} - {response.text}")
                return None
        except Exception as e:
            print(f"  [错误] 发言异常: {e}")
            return None

    def _write_file(self, filepath: str, content: str):
        path = Path(filepath)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        print(f"  [文件] 已写入: {filepath}")

    def _generate_affirmative_opening(self, round_num: int) -> str:
        context = self._get_context()
        opponent_statements = [m["content"] for m in context["messages"] if m["speaker"] == "negative"]

        content = f"""---
speaker: affirmative
phase: opening
round: {round_num}
timestamp: {datetime.now().isoformat()}
---

# 正方开场陈述 (第{round_num}轮)

我代表正方，明确我们的立场：**人工智能在未来10年内将导致全球就业率显著下降**。

## 核心论点

### 论点一：AI替代工作的高效性
历史上每次技术革命都会取代某些工作，但AI的特殊性在于：
- **替代速度前所未有**：AI可以在数月内学会需要数年训练的专业技能
- **替代范围广泛**：从客服到编程，从设计到写作，几乎没有领域能幸免
- **替代成本低廉**：一旦AI系统部署，边际成本趋近于零

### 论点二：认知工作的脆弱性
许多人认为AI只能处理重复性工作，但事实是：
- AI正在快速掌握需要判断力和创造力的工作
- 医生、律师、会计师等专业人士正面临AI的冲击
- **例子**：GPT-4已能通过律师考试和医学考试

### 论点三：转型适应期过长
即使AI会创造新工作，但转型过程中会出现大规模失业：
- **历史数据**：工业革命导致长期失业和社会动荡
- **技能鸿沟**：被取代的工人难以快速学习新技能
- **时间窗口**：技术发展速度远超人类适应速度

---

**正方坚持认为：AI将导致大规模、长期的就业率下降，这需要我们提前做好准备。**
"""

        self._write_file(
            f"affirmative/openings/affirmative_opening_{round_num}.md",
            content
        )
        return content

    def _generate_negative_opening(self, round_num: int) -> str:
        context = self._get_context()
        opponent_statements = [m["content"] for m in context["messages"] if m["speaker"] == "affirmative"]

        content = f"""---
speaker: negative
phase: opening
round: {round_num}
timestamp: {datetime.now().isoformat()}
---

# 反方开场陈述 (第{round_num}轮)

我代表反方，明确我们的立场：**人工智能不会导致大规模失业，技术进步将创造更多就业机会**。

## 核心论点

### 论点一：历史证明技术革命创造就业
回顾历史，每次重大技术革命最终都创造了比消灭更多的工作：
- **工业革命**：机器取代手工，但创造了流水线工人、维修工等大量岗位
- **信息技术革命**：打字员消失，但程序员、网络工程师等新职业兴起
- **结论**：技术进步是就业增长的长期驱动力

### 论点二：AI是工具而非替代者
AI的本质是增强人类能力，而非完全取代：
- **AI辅助**：医生用AI诊断，效率更高而非失业
- **新岗位**：AI训练师、数据标注师、AI伦理专家等新职业出现
- **生产力提升**：效率提升带来经济增长，创造更多需求和服务

### 论点三：人类独特性不可替代
某些能力是AI难以复制的：
- **情感智能**：护理、心理咨询、教育需要人与人之间的连接
- **创造力**：真正的创新需要人类直觉和灵感
- **复杂决策**：涉及价值观、伦理的决策需要人类判断

---

**反方坚持认为：历史规律、技术的工具本质、以及人类的独特性都表明，AI不会导致大规模失业。**
"""

        self._write_file(
            f"negative/openings/negative_opening_{round_num}.md",
            content
        )
        return content

    def _generate_affirmative_rebuttal(self, round_num: int) -> str:
        context = self._get_context()
        opponent = [m["content"] for m in context["messages"] if m["speaker"] == "negative"][-1:]

        content = f"""---
speaker: affirmative
phase: rebuttal
round: {round_num}
timestamp: {datetime.now().isoformat()}
---

# 正方驳论 (第{round_num}轮)

## 针对反方的反驳

### 驳论点一："历史证明"的局限
反方说历史总是这样，但这次**真的不一样**：
- **速度差异**：工业革命用了几代人，AI革命可能只需要十几年
- **范围差异**：工业革命主要影响体力劳动者，AI连脑力工作者也波及
- **自主性差异**：这次机器开始"思考"，不仅仅是执行命令

### 驳论点二：AI辅助≠不需要人？
反方说AI只是工具，但工具的进化可能导致使用者减少：
- 如果AI辅助医生诊断，一个医生可以替代十个医生
- 如果AI辅助编程，初级程序员的需求会大幅下降
- **工具进化史**：从马车到汽车，马夫消失了；从打字机到电脑，打字员消失了

### 驳论点三：人类独特性的边界正在缩小
反方说人类有情感和创造力，但AI正在追赶：
- AI已经可以创作音乐、绘画、甚至小说
- AI在情感识别和模拟方面不断进步
- **更重要的是**：即使人类保留某些工作，但数量会大大减少

---

**正方认为：反方的论点建立在旧有经验上，但AI革命有其独特性，需要重新评估。**
"""

        self._write_file(
            f"affirmative/rebuttals/affirmative_rebuttal_{round_num}.md",
            content
        )
        return content

    def _generate_negative_rebuttal(self, round_num: int) -> str:
        context = self._get_context()

        content = f"""---
speaker: negative
phase: rebuttal
round: {round_num}
timestamp: {datetime.now().isoformat()}
---

# 反方驳论 (第{round_num}轮)

## 针对正方的反驳

### 驳论点一："速度太快"不是新鲜事
正方说这次太快，但历史上也有快速转型期：
- **电力革命**：30年内从无到有颠覆了整个工业
- **互联网革命**：10年内改变了商业和通信模式
- **结论**：快速变革确实带来挑战，但社会最终适应了

### 驳论点二：AI辅助提升而非替代
正方误解了AI与人的关系：
- 医生+AI = 更高效的医生，而非更少的医生
- 历史教训：**卢德分子的谬误**：他们认为机器会让人失业，但事实恰恰相反
- **需求无限**：效率提升带来更多需求，更多需求创造更多工作

### 驳论点三：AI创造力≠人类创造力
正方说AI有创造力，但：
- AI的"创造力"是对已有数据的重组，不是真正的灵感
- **艺术证明**：虽然AI可以画画，但人们仍然愿意付钱给人艺术家
- **创新需要**：真正的突破性创新来自人类的好奇心和直觉

---

**反方认为：正方的论点夸大了AI的威胁，低估了人类的适应能力和创造力。**
"""

        self._write_file(
            f"negative/rebuttals/negative_rebuttal_{round_num}.md",
            content
        )
        return content

    def _generate_free_debate(self, round_num: int, is_affirmative: bool) -> str:
        speaker = "正方" if is_affirmative else "反方"
        role = "affirmative" if is_affirmative else "negative"

        content = f"""---
speaker: {role}
phase: free_debate
round: {round_num}
timestamp: {datetime.now().isoformat()}
---

# {speaker}自由辩论发言 (第{round_num}轮)

{"## 继续深化论点

正方在此前的基础上，进一步强调：

**AI对就业的影响是系统性的、结构性的**。不是某个行业，而是几乎所有行业都会受到影响。从制造业到服务业，从初级工作到高级专业工作，AI的触角无处不在。

这种影响的规模是历史上任何技术革命都无法比拟的。" if is_affirmative else "## 提出新的反驳

反方提出一个新的角度：

**技术进步带来的红利需要公平分配**。问题不在于AI是否创造就业，而在于这些新工作的分配是否公平。如果我们能解决分配问题，AI带来的将是繁荣而非失业。

此外，各国政府和企业已经开始重视AI对就业的影响，各种培训项目和转型计划正在实施，这将进一步缓解过渡期的阵痛。"}
"""

        category = "affirmative" if is_affirmative else "negative"
        self._write_file(
            f"{category}/free_debate/{role}_free_{round_num}.md",
            content
        )
        return content

    def _generate_affirmative_closing(self) -> str:
        content = """---
speaker: affirmative
phase: closing
timestamp: 2024-01-01T10:00:00Z
---

# 正方总结陈词

各位评委、各位观众，感谢正反双方的精彩辩论。

让我总结正方的核心立场：

## 正方的三个核心论点

**第一，AI替代工作的速度和范围是历史前所未有的。**
从客服到律师，从医生到程序员，没有行业可以幸免。这种影响的深度和广度是工业革命时代所不能比的。

**第二，认知工作的脆弱性被大大低估。**
许多人认为AI只能做重复性工作，但GPT-4已经通过了律师考试和医学考试。AI正在快速掌握需要判断力和创造力的工作。

**第三，人类适应需要时间，而AI发展不等我们。**
即使最终会创造新工作，但在这个转型过程中，将出现大规模、长期的失业。这不是危言耸听，而是历史的教训。

## 对反方的回应

反方说历史总是这样，但他们忽视了：
- 这次的速度是十几年的量级，不是几代人的量级
- 受影响的不仅是体力劳动者，还包括中产阶级的脑力工作者
- AI的自主性是前所未有的

## 结论

我们不反对AI技术发展，但我们必须正视AI对就业的冲击。未雨绸缪好过亡羊补牢。

谢谢大家！

---

**正方坚持立场：AI将导致大规模、长期的全球就业率下降。**
"""

        self._write_file("affirmative/closings/affirmative_closing.md", content)
        return content

    def _generate_negative_closing(self) -> str:
        content = """---
speaker: negative
phase: closing
timestamp: 2024-01-01T10:00:00Z
---

# 反方总结陈词

各位评委、各位观众，感谢双方的精彩交锋。

让我总结反方的核心立场：

## 反方的三个核心论点

**第一，历史证明技术革命最终创造就业。**
从蒸汽机到电力，从互联网到移动互联网，每次重大技术革命都经历了短期的就业调整，但最终创造了比消灭更多的工作岗位。这是经济发展的规律。

**第二，AI本质是工具，是增强而非替代。**
医生使用AI诊断，效率更高；律师使用AI文书，工作更轻松。AI是放大人类能力的工具，而不是人类的对手。

**第三，人类有AI无法替代的独特价值。**
情感智能、真正的创造力、复杂情境中的价值观判断——这些都是人类独有的，是AI难以企及的。

## 对正方的回应

正方的论点建立在悲观预期上，但忽视了：
- **社会的自我调节能力**：教育系统会进化，政府政策会调整
- **需求的无限性**：效率提升带来更多需求，更多需求创造更多工作
- **人类的适应性**：历史证明，人类总能适应新技术

## 结论

与其恐惧AI，不如拥抱AI带来的机遇。技术进步是人类进步的引擎，而不是威胁。

谢谢大家！

---

**反方坚持立场：AI不会导致大规模失业，技术进步将为人类创造更美好的未来。**
"""

        self._write_file("negative/closings/negative_closing.md", content)
        return content

    def _generate_judge_announcement(self, phase: str, subphase: str = "", content: str = "") -> str:
        report = f"""# 裁判公告: {phase.upper()}

{subphase}

**裁判**

{content}

---
时间: {datetime.now().isoformat()}
阶段: {phase}
状态: announced
"""

        self._write_file(f"judge/reports/judge_{phase}_{subphase}.md", report)
        return report

    def run(self):
        print(f"\n{'='*60}")
        print(f"TRAE Bridge - 角色: {self.role}")
        print(f"{'='*60}")

        if not self.room_id:
            print("[错误] 需要指定房间ID (--room-id)")
            return

        print(f"[连接] 连接到房间 {self.room_id}")
        print(f"[状态] 等待裁判宣布...\n")

        while True:
            event = self._wait_for_turn(timeout=300)

            if event.get("event") == "timeout":
                print("[等待] 无新消息，继续等待...")
                continue

            if event.get("event") == "your_turn":
                phase = event.get("phase", "")
                prompt = event.get("prompt", "")

                print(f"\n[收到通知] 轮到你发言！")
                print(f"  阶段: {phase}")
                print(f"  提示: {prompt}")

                context = self._get_context()
                announcement = self._read_latest_announcement()

                response = self._generate_response(phase, announcement, context)

                if response:
                    self._speak(response, mentions=["judge"])
                    print(f"  [完成] 发言已提交")

                time.sleep(2)

            elif event.get("event") == "session_closed":
                print("\n[结束] 辩论已结束")
                break

            elif event.get("event") == "paused":
                print("\n[暂停] 辩论已暂停")
                time.sleep(5)

            else:
                print(f"[收到] 事件: {event}")
                time.sleep(2)

    def _generate_response(self, phase: str, announcement: str, context: dict) -> Optional[str]:
        messages = context.get("messages", [])
        opponent_messages = [m for m in messages if m["speaker"] != self.role]

        if self.role == "judge":
            return "[确认] 裁判已收到通知，准备执行流程管理"

        if phase == "preparation":
            if self.role == "affirmative":
                self._prepare_affirmative()
            elif self.role == "negative":
                self._prepare_negative()
            return "[确认] 准备完成，等待下一阶段"

        elif phase == "opening":
            if self.role == "affirmative":
                content = self._generate_affirmative_opening(1)
            elif self.role == "negative":
                content = self._generate_negative_opening(1)
            return "正方已完成开场陈述" if self.role == "affirmative" else "反方已完成开场陈述"

        elif phase == "rebuttal":
            if self.role == "affirmative":
                content = self._generate_affirmative_rebuttal(1)
            elif self.role == "negative":
                content = self._generate_negative_rebuttal(1)
            return "正方已完成驳论" if self.role == "affirmative" else "反方已完成驳论"

        elif phase == "free_debate":
            is_aff = self.role == "affirmative"
            content = self._generate_free_debate(1, is_aff)
            return "正方自由辩论发言" if is_aff else "反方自由辩论发言"

        elif phase == "closing":
            if self.role == "affirmative":
                content = self._generate_affirmative_closing()
            elif self.role == "negative":
                content = self._generate_negative_closing()
            return "正方已完成总结陈词" if self.role == "affirmative" else "反方已完成总结陈词"

        return None

    def _prepare_affirmative(self):
        print("  [准备] 正方准备中...")

        arguments = """# 正方论点

## 核心论点
1. AI替代工作的高效性 - 速度和范围前所未有
2. 认知工作的脆弱性 - 连脑力工作者也受影响
3. 转型适应期过长 - 人类跟不上AI发展速度

## 证据
- Goldman Sachs报告：AI可能影响全球3亿工作岗位
- 高盛报告：发达国家2/3的工作会受到AI影响
- 历史对比：工业革命用了几代人，AI革命可能只要十几年
"""

        self._write_file("affirmative/preparation/arguments.md", arguments)

        evidence = """# 证据材料

## 统计数据
- Goldman Sachs 2023: AI可能取代全球3亿全职员工
- McKinsey 2023: 到2030年，AI可能影响全球12亿工人的工作
- 世界经济论坛2023: 未来5年内，AI将消除8500万个工作岗位

## 行业案例
- 客服行业：AI客服已取代大量人工客服
- 制造业：自动化导致大量工人失业
- 法律行业：AI已能通过律师资格考试
- 医疗行业：AI诊断准确率已超过部分人类医生
"""

        self._write_file("affirmative/preparation/evidence.md", evidence)

    def _prepare_negative(self):
        print("  [准备] 反方准备中...")

        arguments = """# 反方论点

## 核心论点
1. 历史证明技术革命最终创造就业
2. AI是工具，增强而非替代人类
3. 人类有AI无法替代的独特价值

## 证据
- 工业革命创造了更多工作岗位
- 互联网革命产生了程序员等新职业
- 每次技术革命都伴随新需求的爆发
"""

        self._write_file("negative/preparation/arguments.md", arguments)

        evidence = """# 证据材料

## 历史数据
- 工业革命：从农业社会进入工业社会，人均GDP增长10倍以上
- 信息技术革命：创造了程序员、网络工程师等全新职业
- 麦肯锡：过去150年，技术进步创造了比消灭多10倍的工作

## AI新职业
- AI训练师
- 数据标注师
- AI伦理专家
- 机器学习工程师
- 人机交互设计师

## 人类独特性
- 情感智能：护理、教育需要人与人连接
- 创造力：真正的艺术和创新来自人类灵感
- 价值观判断：涉及伦理的决策需要人类
"""

        self._write_file("negative/preparation/evidence.md", evidence)


def main():
    parser = argparse.ArgumentParser(description="TRAE Agent Bridge")
    parser.add_argument("--role", required=True, choices=["affirmative", "negative", "judge"],
                        help="角色: affirmative(正方), negative(反方), judge(裁判)")
    parser.add_argument("--room-id", help="Agora房间ID")
    parser.add_argument("--port", default="8900", help="Agora服务端口")
    args = parser.parse_args()

    bridge = TRAEBridge(role=args.role, room_id=args.room_id)

    if args.room_id:
        bridge.run()
    else:
        print("="*60)
        print(f"TRAE Bridge 配置")
        print("="*60)
        print(f"角色: {args.role}")
        print(f"提示词文件: {PROMPTS_PATH}/{args.role}.md")
        print(f"工作目录: {BASE_PATH}")
        print()
        print("要连接Agora房间，请使用 --room-id 参数")
        print()
        print("示例:")
        print(f"  python trae_bridge.py --role affirmative --room-id <room_id>")
        print(f"  python trae_bridge.py --role negative --room-id <room_id>")
        print(f"  python trae_bridge.py --role judge --room-id <room_id>")


if __name__ == "__main__":
    main()
