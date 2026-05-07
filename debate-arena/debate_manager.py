#!/usr/bin/env python3
"""
AI辩论赛管理器 (Debate Arena Manager)
控制辩论流程、协调三个TRAE Agent
"""

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Optional

import yaml


class Phase(Enum):
    INIT = "init"
    PREPARATION = "preparation"
    OPENING = "opening"
    REBUTTAL = "rebuttal"
    FREE_DEBATE = "free_debate"
    CLOSING = "closing"
    END = "end"


@dataclass
class DebateConfig:
    topic: str = ""
    topic_summary: str = ""
    affirmative: dict = field(default_factory=dict)
    negative: dict = field(default_factory=dict)
    judge: dict = field(default_factory=dict)
    settings: dict = field(default_factory=dict)
    paths: dict = field(default_factory=dict)


class DebateManager:
    def __init__(self, config_path: str):
        self.config_path = Path(config_path)
        self.base_path = Path("/workspace/debate-arena")
        self.config = self._load_config()
        self.current_phase = Phase.INIT
        self.room_id: Optional[str] = None
        self.transcripts: list = []
        self.announcements: list = []

    def _load_config(self) -> DebateConfig:
        with open(self.config_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)

        config = DebateConfig()
        config.topic = data.get("topic", "")
        config.topic_summary = data.get("topic_summary", "")
        config.affirmative = data.get("affirmative", {})
        config.negative = data.get("negative", {})
        config.judge = data.get("judge", {})
        config.settings = data.get("settings", {})
        config.paths = data.get("paths", {})
        return config

    def setup_directories(self):
        print("[管理器] 创建辩论场目录结构...")

        directories = [
            self.base_path / "affirmative" / "preparation",
            self.base_path / "affirmative" / "openings",
            self.base_path / "affirmative" / "rebuttals",
            self.base_path / "affirmative" / "closings",
            self.base_path / "negative" / "preparation",
            self.base_path / "negative" / "openings",
            self.base_path / "negative" / "rebuttals",
            self.base_path / "negative" / "closings",
            self.base_path / "judge" / "reports",
            self.base_path / "shared" / "announcements",
            self.base_path / "shared" / "transcripts",
            self.base_path / "shared" / "judge_reports",
            self.base_path / "config",
            self.base_path / "logs",
        ]

        for directory in directories:
            directory.mkdir(parents=True, exist_ok=True)
            print(f"  ✓ {directory}")

        self._setup_config_files()
        self._setup_symlinks()
        print("[管理器] 目录结构创建完成\n")

    def _setup_config_files(self):
        topic_file = self.base_path / "config" / "topic.txt"
        with open(topic_file, "w", encoding="utf-8") as f:
            f.write(f"辩题: {self.config.topic}\n")
            f.write(f"说明: {self.config.topic_summary}\n")

        rules_file = self.base_path / "config" / "rules.txt"
        with open(rules_file, "w", encoding="utf-8") as f:
            f.write("辩论规则\n")
            f.write("=" * 50 + "\n\n")
            f.write("1. 准备阶段: 各辩手独立准备论据\n")
            f.write("2. 开场陈述: 正方先,反方后,各2轮\n")
            f.write("3. 驳论阶段: 正方先,反方后,各3轮\n")
            f.write("4. 自由辩论: 交替发言,最多10轮\n")
            f.write("5. 总结陈词: 反方先,正方后\n\n")
            f.write("发言限制:\n")
            f.write("- 开场陈述: 1500字符\n")
            f.write("- 驳论: 1200字符\n")
            f.write("- 自由辩论: 800字符\n")
            f.write("- 总结陈词: 2000字符\n")

        phase_file = self.base_path / "config" / "current_phase.txt"
        with open(phase_file, "w", encoding="utf-8") as f:
            f.write("init\n")

    def _setup_symlinks(self):
        print("[管理器] 设置快捷方式...")

        affirmative = self.base_path / "affirmative"
        negative = self.base_path / "negative"
        judge = self.base_path / "judge"
        shared = self.base_path / "shared"

        symlinks = [
            (shared / "announcements", affirmative / "announcements", "announcements"),
            (shared / "announcements", negative / "announcements", "announcements"),
            (shared / "announcements", judge / "announcements", "announcements"),
            (shared / "transcripts", affirmative / "transcripts", "transcripts"),
            (shared / "transcripts", negative / "transcripts", "transcripts"),
            (shared / "transcripts", judge / "transcripts", "transcripts"),
            (shared / "judge_reports", affirmative / "judge_reports", "judge_reports"),
            (shared / "judge_reports", negative / "judge_reports", "judge_reports"),
            (shared / "judge_reports", judge / "judge_reports", "judge_reports"),
            (self.base_path / "config", affirmative / "config", "config"),
            (self.base_path / "config", negative / "config", "config"),
            (self.base_path / "config", judge / "config", "config"),
        ]

        for source, target_parent, link_name in symlinks:
            target = target_parent / link_name
            if target.exists() or target.is_symlink():
                target.unlink()
            try:
                os.symlink(source, target)
                print(f"  ✓ {link_name} -> {target_parent.name}")
            except OSError as e:
                print(f"  ! {link_name} -> {target_parent.name}: {e}")

    def start_agora_room(self):
        print("[管理器] 启动Agora房间...")

        agora_script = Path(__file__).parent.parent / "agora.py"
        if not agora_script.exists():
            print(f"  ! Agora脚本未找到: {agora_script}")
            return False

        cmd = ["python", str(agora_script), "--port", "8900"]
        self.agora_process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=self.base_path.parent
        )

        time.sleep(3)

        if self.agora_process.poll() is None:
            print("  ✓ Agora服务已启动 (http://localhost:8900)")
            self.room_id = self._create_room()
            return True
        else:
            print("  ! Agora服务启动失败")
            return False

    def _create_room(self) -> Optional[str]:
        import requests

        url = "http://localhost:8900/api/rooms"
        data = {
            "name": f"debate_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
            "mode": "round_robin",
            "visibility": "full",
            "max_rounds": 50,
            "agent_order": ["affirmative", "negative", "judge"],
            "speak_timeout": 180
        }

        try:
            response = requests.post(url, json=data, timeout=10)
            if response.status_code == 200:
                result = response.json()
                room_id = result.get("room_id")
                print(f"  ✓ 房间已创建: {room_id}")
                return room_id
            else:
                print(f"  ! 创建房间失败: {response.status_code}")
                return None
        except Exception as e:
            print(f"  ! 创建房间异常: {e}")
            return None

    def register_agents(self):
        print("[管理器] 注册Agent...")

        import requests

        agents = [
            ("affirmative", "speaker"),
            ("negative", "speaker"),
            ("judge", "speaker")
        ]

        for agent_name, agent_type in agents:
            url = f"http://localhost:8900/api/rooms/{self.room_id}/agents"
            data = {
                "name": agent_name,
                "agent_type": agent_type,
                "role": agent_name
            }

            try:
                response = requests.post(url, json=data, timeout=10)
                if response.status_code in [200, 409]:
                    print(f"  ✓ Agent注册: {agent_name}")
                else:
                    print(f"  ! Agent注册失败: {agent_name} - {response.status_code}")
            except Exception as e:
                print(f"  ! Agent注册异常: {agent_name} - {e}")

        print()

    def update_phase(self, phase: Phase):
        self.current_phase = phase
        phase_file = self.base_path / "config" / "current_phase.txt"
        with open(phase_file, "w", encoding="utf-8") as f:
            f.write(f"{phase.value}\n")
        print(f"[阶段切换] {phase.value}")

    def write_announcement(self, filename: str, content: str):
        filepath = self.base_path / "shared" / "announcements" / filename
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)
        self.announcements.append(filename)
        print(f"  公告: {filename}")

    def wait_for_speech(self, expected_speaker: str, timeout: int = 180) -> Optional[dict]:
        import requests

        url = f"http://localhost:8900/api/rooms/{self.room_id}/notify/{expected_speaker}"

        try:
            response = requests.get(url, params={"timeout": timeout}, timeout=timeout + 10)
            if response.status_code == 200:
                return response.json()
            else:
                return None
        except requests.exceptions.Timeout:
            print(f"  ! {expected_speaker} 发言超时")
            return {"event": "timeout"}
        except Exception as e:
            print(f"  ! 等待发言异常: {e}")
            return None

    def get_messages(self) -> list:
        import requests

        url = f"http://localhost:8900/api/rooms/{self.room_id}/messages"
        try:
            response = requests.get(url, timeout=10)
            if response.status_code == 200:
                return response.json().get("messages", [])
        except Exception as e:
            print(f"  ! 获取消息异常: {e}")
        return []

    def advance_turn(self):
        import requests

        url = f"http://localhost:8900/api/rooms/{self.room_id}/rounds/next"
        try:
            requests.post(url, timeout=10)
        except Exception as e:
            print(f"  ! 推进轮次异常: {e}")

    def run_preparation_phase(self):
        print("\n" + "=" * 60)
        print("阶段: 准备阶段")
        print("=" * 60)

        self.update_phase(Phase.PREPARATION)

        announcement = """# [准备阶段] 开始

**裁判**: @all

各位辩手，准备阶段现在开始！

## 任务
1. 读取辩题: `config/topic.txt`
2. 搜索支持你立场的论据
3. 将论点写入 `preparation/arguments.md`
4. 将证据写入 `preparation/evidence.md`
5. 准备开场陈述草稿

## 时间
准备阶段持续 10 分钟。请尽快完成准备工作。

---
时间: {timestamp}
阶段: preparation
状态: started
""".format(timestamp=datetime.now().isoformat())

        self.write_announcement("01_preparation_start.md", announcement)

        print("  等待辩手准备...")
        time.sleep(60)

        announcement = """# [准备阶段] 提醒

**裁判**: @all

准备阶段还剩 5 分钟。请确保完成:
- [ ] 至少3个核心论点
- [ ] 每个论点配有证据
- [ ] 开场陈述草稿

---
时间: {timestamp}
阶段: preparation
状态: warning
""".format(timestamp=datetime.now().isoformat())

        self.write_announcement("01_preparation_warning.md", announcement)

        time.sleep(300)

        announcement = """# [准备阶段] 结束

**裁判**: @all

准备阶段结束。请停止准备工作。

即将进入开场陈述阶段。

---
时间: {timestamp}
阶段: preparation
状态: ended
""".format(timestamp=datetime.now().isoformat())

        self.write_announcement("01_preparation_end.md", announcement)
        print("  准备阶段结束\n")

    def run_opening_phase(self):
        print("\n" + "=" * 60)
        print("阶段: 开场陈述")
        print("=" * 60)

        self.update_phase(Phase.OPENING)

        max_rounds = self.config.settings.get("max_opening_rounds", 2)

        announcement = """# [开场陈述] 开始

**裁判**: @all

现在开始开场陈述阶段。

## 规则
- 正方先发言,反方后发言
- 每方每轮最多1500字符
- 共 {rounds} 轮

---
时间: {timestamp}
阶段: opening
状态: started
""".format(rounds=max_rounds, timestamp=datetime.now().isoformat())

        self.write_announcement("02_opening_start.md", announcement)

        for round_num in range(1, max_rounds + 1):
            print(f"  第 {round_num} 轮开场陈述")

            announcement = """# [开场陈述] 第{round}轮 - 正方

**裁判**: @affirmative

轮到你进行开场陈述。

要求:
- 明确你的立场
- 提出2-3个核心论点
- 每个论点附简要论据
- 限制: 1500字符

---
时间: {timestamp}
阶段: opening
轮次: {round}
下一位: affirmative
""".format(round=round_num, timestamp=datetime.now().isoformat())

            self.write_announcement(f"02_affirmative_opening_{round_num}.md", announcement)

            print(f"    等待正方发言...")
            self.wait_for_speech("affirmative")

            announcement = """# [开场陈述] 第{round}轮 - 反方

**裁判**: @negative

轮到你进行开场陈述。

要求:
- 明确你的立场
- 提出2-3个核心论点
- 每个论点附简要论据
- 限制: 1500字符

---
时间: {timestamp}
阶段: opening
轮次: {round}
下一位: negative
""".format(round=round_num, timestamp=datetime.now().isoformat())

            self.write_announcement(f"02_negative_opening_{round_num}.md", announcement)

            print(f"    等待反方发言...")
            self.wait_for_speech("negative")

        announcement = """# [开场陈述] 结束

**裁判**: @all

开场陈述阶段结束。

即将进入驳论阶段。

---
时间: {timestamp}
阶段: opening
状态: ended
""".format(timestamp=datetime.now().isoformat())

        self.write_announcement("02_opening_end.md", announcement)
        print("  开场陈述结束\n")

    def run_rebuttal_phase(self):
        print("\n" + "=" * 60)
        print("阶段: 驳论阶段")
        print("=" * 60)

        self.update_phase(Phase.REBUTTAL)

        max_rounds = self.config.settings.get("max_rebuttal_rounds", 3)

        announcement = """# [驳论阶段] 开始

**裁判**: @all

现在开始驳论阶段。

## 规则
- 正方先驳论,反方后回应
- 必须针对对方刚才的发言进行反驳
- 可以引用对方原文
- 每轮限制: 1200字符
- 共 {rounds} 轮

---
时间: {timestamp}
阶段: rebuttal
状态: started
""".format(rounds=max_rounds, timestamp=datetime.now().isoformat())

        self.write_announcement("03_rebuttal_start.md", announcement)

        for round_num in range(1, max_rounds + 1):
            print(f"  第 {round_num} 轮驳论")

            announcement = """# [驳论阶段] 第{round}轮 - 正方

**裁判**: @affirmative

轮到你进行驳论。

要求:
- 针对反方的开场陈述进行反驳
- 引用反方原文(如有)
- 提出具体的反驳点
- 限制: 1200字符

---
时间: {timestamp}
阶段: rebuttal
轮次: {round}
下一位: affirmative
""".format(round=round_num, timestamp=datetime.now().isoformat())

            self.write_announcement(f"03_affirmative_rebuttal_{round_num}.md", announcement)

            print(f"    等待正方驳论...")
            self.wait_for_speech("affirmative")

            announcement = """# [驳论阶段] 第{round}轮 - 反方

**裁判**: @negative

轮到你进行驳论。

要求:
- 针对正方的开场陈述进行反驳
- 引用正方原文(如有)
- 提出具体的反驳点
- 限制: 1200字符

---
时间: {timestamp}
阶段: rebuttal
轮次: {round}
下一位: negative
""".format(round=round_num, timestamp=datetime.now().isoformat())

            self.write_announcement(f"03_negative_rebuttal_{round_num}.md", announcement)

            print(f"    等待反方驳论...")
            self.wait_for_speech("negative")

        announcement = """# [驳论阶段] 结束

**裁判**: @all

驳论阶段结束。

即将进入自由辩论阶段。

---
时间: {timestamp}
阶段: rebuttal
状态: ended
""".format(timestamp=datetime.now().isoformat())

        self.write_announcement("03_rebuttal_end.md", announcement)
        print("  驳论阶段结束\n")

    def run_free_debate_phase(self):
        print("\n" + "=" * 60)
        print("阶段: 自由辩论")
        print("=" * 60)

        self.update_phase(Phase.FREE_DEBATE)

        max_messages = self.config.settings.get("max_free_debate_messages", 10)

        announcement = """# [自由辩论] 开始

**裁判**: @all

现在开始自由辩论阶段。

## 规则
- 正方先发言
- 任何一方可主动发起
- 另一方必须回应
- 可以提出新论点或继续驳论
- 每条限制: 800字符
- 最多 {max} 条消息

---
时间: {timestamp}
阶段: free_debate
状态: started
""".format(max=max_messages, timestamp=datetime.now().isoformat())

        self.write_announcement("04_free_debate_start.md", announcement)

        speakers = ["affirmative", "negative"]
        message_count = 0

        for i in range(max_messages):
            speaker = speakers[i % 2]
            print(f"  第 {i + 1} 条消息 - {speaker}")

            announcement = """# [自由辩论] 第{num}条

**裁判**: @{speaker}

轮到你发言。

要求:
- 可以提出新论点
- 可以继续反驳对方
- 可以回应对方对你的反驳
- 限制: 800字符

---
时间: {timestamp}
阶段: free_debate
消息编号: {num}
下一位: {speaker}
""".format(num=i + 1, speaker=speaker, timestamp=datetime.now().isoformat())

            self.write_announcement(f"04_free_debate_{i + 1}_{speaker}.md", announcement)

            print(f"    等待 {speaker} 发言...")
            result = self.wait_for_speech(speaker)

            if result and result.get("event") == "timeout":
                announcement = """# [自由辩论] 超时

**裁判**: @all

{speaker} 发言超时,跳过。

---
时间: {timestamp}
阶段: free_debate
消息编号: {num}
状态: skipped
""".format(speaker=speaker, timestamp=datetime.now().isoformat(), num=i + 1)
                self.write_announcement(f"04_free_debate_{i + 1}_timeout.md", announcement)

            message_count = i + 1

        announcement = """# [自由辩论] 结束

**裁判**: @all

自由辩论阶段结束。

共进行了 {count} 条发言。

即将进入总结陈词阶段。

---
时间: {timestamp}
阶段: free_debate
状态: ended
消息总数: {count}
""".format(count=message_count, timestamp=datetime.now().isoformat())

        self.write_announcement("04_free_debate_end.md", announcement)
        print("  自由辩论结束\n")

    def run_closing_phase(self):
        print("\n" + "=" * 60)
        print("阶段: 总结陈词")
        print("=" * 60)

        self.update_phase(Phase.CLOSING)

        announcement = """# [总结陈词] 开始

**裁判**: @all

现在开始总结陈词阶段。

## 规则
- 反方先总结,正方后总结
- 限制: 2000字符

---
时间: {timestamp}
阶段: closing
状态: started
下一位: negative
""".format(timestamp=datetime.now().isoformat())

        self.write_announcement("05_closing_start.md", announcement)

        announcement = """# [总结陈词] 反方

**裁判**: @negative

轮到你进行总结陈词。

要求:
- 总结你的核心论点
- 回应正方的主要反驳
- 强调你的立场优势
- 限制: 2000字符

---
时间: {timestamp}
阶段: closing
发言者: negative
下一位: affirmative
""".format(timestamp=datetime.now().isoformat())

        self.write_announcement("05_negative_closing.md", announcement)

        print("  等待反方总结...")
        self.wait_for_speech("negative")

        announcement = """# [总结陈词] 正方

**裁判**: @affirmative

轮到你进行总结陈词。

要求:
- 总结你的核心论点
- 回应反方的主要反驳
- 强调你的立场优势
- 限制: 2000字符

---
时间: {timestamp}
阶段: closing
发言者: affirmative
下一位: none
""".format(timestamp=datetime.now().isoformat())

        self.write_announcement("05_affirmative_closing.md", announcement)

        print("  等待正方总结...")
        self.wait_for_speech("affirmative")

        announcement = """# [总结陈词] 结束

**裁判**: @all

总结陈词阶段结束。

辩论赛主体部分已完成！

---
时间: {timestamp}
阶段: closing
状态: ended
""".format(timestamp=datetime.now().isoformat())

        self.write_announcement("05_closing_end.md", announcement)
        print("  总结陈词结束\n")

    def run_end_phase(self):
        print("\n" + "=" * 60)
        print("阶段: 结束")
        print("=" * 60)

        self.update_phase(Phase.END)

        announcement = """# [辩论结束]

**裁判**: @all

辩论赛正式结束！

感谢双方的精彩辩论。

裁判将生成最终报告。

---
时间: {timestamp}
阶段: end
状态: completed
""".format(timestamp=datetime.now().isoformat())

        self.write_announcement("06_debate_end.md", announcement)

        self._generate_final_report()
        self._export_debate()
        self._close_room()

        print("\n" + "=" * 60)
        print("辩论赛完成!")
        print("=" * 60)

    def _generate_final_report(self):
        report = f"""# AI辩论赛 - 最终报告

## 基本信息
- **辩题**: {self.config.topic}
- **正方**: {self.config.affirmative.get('name', '正方辩手')}
- **反方**: {self.config.negative.get('name', '反方辩手')}
- **裁判**: {self.config.judge.get('name', '裁判')}
- **开始时间**: {datetime.now().isoformat()}
- **结束时间**: {datetime.now().isoformat()}

## 阶段完成情况

| 阶段 | 状态 | 轮次 |
|------|------|------|
| 准备阶段 | ✓ 完成 | - |
| 开场陈述 | ✓ 完成 | {self.config.settings.get('max_opening_rounds', 2)} 轮 |
| 驳论阶段 | ✓ 完成 | {self.config.settings.get('max_rebuttal_rounds', 3)} 轮 |
| 自由辩论 | ✓ 完成 | {self.config.settings.get('max_free_debate_messages', 10)} 条 |
| 总结陈词 | ✓ 完成 | 2 轮 |

## 发言统计

| 角色 | 发言次数 |
|------|----------|
| 正方 | {self._count_speeches('affirmative')} |
| 反方 | {self._count_speeches('negative')} |
| 裁判 | {self._count_speeches('judge')} |

## 裁判评语

(裁判在此添加评语)

---
生成时间: {datetime.now().isoformat()}
"""

        report_path = self.base_path / "shared" / "judge_reports" / "final_report.md"
        with open(report_path, "w", encoding="utf-8") as f:
            f.write(report)

        print(f"  最终报告已生成: {report_path}")

    def _count_speeches(self, speaker: str) -> int:
        count = 0
        transcripts_dir = self.base_path / "shared" / "transcripts"
        if transcripts_dir.exists():
            for f in transcripts_dir.glob(f"{speaker}_*.md"):
                count += 1
        return count

    def _export_debate(self):
        print("  导出辩论记录...")

        export_data = {
            "topic": self.config.topic,
            "date": datetime.now().isoformat(),
            "phases": {
                "preparation": {"status": "completed"},
                "opening": {"status": "completed", "rounds": self.config.settings.get("max_opening_rounds", 2)},
                "rebuttal": {"status": "completed", "rounds": self.config.settings.get("max_rebuttal_rounds", 3)},
                "free_debate": {"status": "completed", "messages": self.config.settings.get("max_free_debate_messages", 10)},
                "closing": {"status": "completed"},
            },
            "announcements": self.announcements,
        }

        export_path = self.base_path / "logs" / "debate_export.json"
        with open(export_path, "w", encoding="utf-8") as f:
            json.dump(export_data, f, indent=2, ensure_ascii=False)

        print(f"  导出完成: {export_path}")

    def _close_room(self):
        import requests

        if not self.room_id:
            return

        url = f"http://localhost:8900/api/rooms/{self.room_id}/close"
        try:
            response = requests.post(url, json={}, timeout=10)
            if response.status_code == 200:
                print("  Agora房间已关闭")
        except Exception as e:
            print(f"  关闭房间异常: {e}")

    def run(self):
        print("\n" + "=" * 60)
        print("AI 辩论赛管理系统")
        print("=" * 60)
        print(f"辩题: {self.config.topic}")
        print()

        print("[阶段 0] 初始化")
        self.setup_directories()

        if not self.start_agora_room():
            print("Agora启动失败,退出")
            return

        self.register_agents()

        self.run_preparation_phase()
        self.run_opening_phase()
        self.run_rebuttal_phase()
        self.run_free_debate_phase()
        self.run_closing_phase()
        self.run_end_phase()


def main():
    parser = argparse.ArgumentParser(description="AI辩论赛管理器")
    parser.add_argument("--config", default="debate.yaml", help="配置文件路径")
    args = parser.parse_args()

    manager = DebateManager(args.config)
    manager.run()


if __name__ == "__main__":
    main()
