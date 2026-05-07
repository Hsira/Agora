#!/usr/bin/env python3
"""
AI辩论赛 - 一键启动脚本
自动完成整个辩论赛流程

使用方式:
  python start_debate.py
"""

import os
import sys
import time
import subprocess
import signal
from pathlib import Path

AGORA_PATH = Path("/workspace/agora.py")
DEBATE_DIR = Path("/workspace/debate-arena")


def print_banner():
    print("""
╔═══════════════════════════════════════════════════════════╗
║                                                           ║
║              🤖 AI 辩论赛系统 🤖                          ║
║                                                           ║
║         让TRAE Agent自动进行辩论比赛                       ║
║                                                           ║
╚═══════════════════════════════════════════════════════════╝
    """)


def check_dependencies():
    print("[检查] 验证依赖...")

    try:
        import fastapi
        import uvicorn
        import pydantic
        import requests
        import yaml
        print("  ✓ 所有Python依赖已安装")
        return True
    except ImportError as e:
        print(f"  ✗ 缺少依赖: {e}")
        print("\n请运行以下命令安装依赖:")
        print("  pip install fastapi uvicorn pydantic requests pyyaml")
        return False


def start_agora():
    print("\n[启动] Agora议事中间件...")

    if AGORA_PATH.exists():
        cmd = ["python", str(AGORA_PATH), "--port", "8900"]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(AGORA_PATH.parent)
        )
        print(f"  ✓ Agora已启动 (PID: {proc.pid})")
        print(f"  ✓ Web界面: http://localhost:8900")
        return proc
    else:
        print(f"  ✗ Agora脚本未找到: {AGORA_PATH}")
        return None


def create_room():
    print("\n[创建] 辩论房间...")

    try:
        import requests

        url = "http://localhost:8900/api/rooms"
        data = {
            "name": "ai_debate",
            "mode": "round_robin",
            "visibility": "full",
            "max_rounds": 50,
            "agent_order": ["affirmative", "negative", "judge"],
            "speak_timeout": 180
        }

        response = requests.post(url, json=data, timeout=10)
        if response.status_code == 200:
            result = response.json()
            room_id = result.get("room_id")
            print(f"  ✓ 房间已创建: {room_id}")
            return room_id
        else:
            print(f"  ✗ 创建房间失败: {response.status_code}")
            return None
    except Exception as e:
        print(f"  ✗ 创建房间异常: {e}")
        return None


def register_agents(room_id):
    print("\n[注册] Agent角色...")

    agents = [
        ("affirmative", "正方辩手"),
        ("negative", "反方辩手"),
        ("judge", "裁判")
    ]

    try:
        import requests

        for agent_name, agent_desc in agents:
            url = f"http://localhost:8900/api/rooms/{room_id}/agents"
            data = {
                "name": agent_name,
                "agent_type": "speaker",
                "role": agent_desc
            }

            response = requests.post(url, json=data, timeout=10)
            if response.status_code in [200, 409]:
                print(f"  ✓ {agent_desc} ({agent_name})")
            else:
                print(f"  ✗ {agent_desc} 注册失败")

    except Exception as e:
        print(f"  ✗ 注册Agent异常: {e}")


def print_instructions(room_id):
    print(f"""
╔═══════════════════════════════════════════════════════════╗
║                      使用说明                             ║
╠═══════════════════════════════════════════════════════════╣
║                                                           ║
║  房间ID: {room_id}                              ║
║                                                           ║
║  现在请在三个独立的TRAE实例中，分别运行以下命令:            ║
║                                                           ║
║  ┌─────────────────────────────────────────────────────┐  ║
║  │ TRAE 1 (正方辩手):                                  │  ║
║  │ cd /workspace/debate-arena                          │  ║
║  │ python trae_bridge.py --role affirmative --room-id {room_id}  │  ║
║  └─────────────────────────────────────────────────────┘  ║
║                                                           ║
║  ┌─────────────────────────────────────────────────────┐  ║
║  │ TRAE 2 (反方辩手):                                  │  ║
║  │ cd /workspace/debate-arena                          │  ║
║  │ python trae_bridge.py --role negative --room-id {room_id}    │  ║
║  └─────────────────────────────────────────────────────┘  ║
║                                                           ║
║  ┌─────────────────────────────────────────────────────┐  ║
║  │ TRAE 3 (裁判):                                       │  ║
║  │ cd /workspace/debate-arena                          │  ║
║  │ python trae_bridge.py --role judge --room-id {room_id}      │  ║
║  └─────────────────────────────────────────────────────┘  ║
║                                                           ║
║  启动后，辩论将自动进行！                                  ║
║                                                           ║
╚═══════════════════════════════════════════════════════════╝
    """)


def main():
    print_banner()

    if not check_dependencies():
        sys.exit(1)

    agora_proc = start_agora()
    if not agora_proc:
        sys.exit(1)

    time.sleep(3)

    room_id = create_room()
    if not room_id:
        agora_proc.terminate()
        sys.exit(1)

    register_agents(room_id)

    print_instructions(room_id)

    print("\n按 Ctrl+C 停止所有服务...")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n\n[停止] 关闭Agora服务...")
        agora_proc.terminate()
        agora_proc.wait()
        print("[完成] 所有服务已停止")


if __name__ == "__main__":
    main()
