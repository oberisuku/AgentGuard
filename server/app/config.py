"""配置模块：从环境变量读取，带默认值。

为什么用环境变量而不是写死在代码里：
1. 部署到华为云 ECS 时，配置随环境变（数据库路径、端口、密钥），不应改代码。
2. 敏感信息（如认证 token）不应进代码仓库。
本地开发时可在 server/ 下建一个 .env 文件，或直接设系统环境变量。
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    # 服务监听地址。0.0.0.0 表示接受所有网卡，部署到 ECS 上需要这样。
    host: str = os.getenv("AGENTGUARD_HOST", "0.0.0.0")
    # 端口。8080 是华为云常见默认。
    port: int = int(os.getenv("AGENTGUARD_PORT", "8080"))
    # SQLite 数据库路径。demo 用 SQLite，单文件、零运维。
    db_path: str = os.getenv("AGENTGUARD_DB", "data/agentguard.db")
    # 规则文件目录。
    rules_dir: str = os.getenv("AGENTGUARD_RULES_DIR", "../extension/rules")
    # 服务端 URL（回传给 Hook 用，Hook 需要知道往哪发事件）。
    public_url: str = os.getenv("AGENTGUARD_PUBLIC_URL", "http://127.0.0.1:8080")
    # 认证 token：Hook 发事件时带上这个，服务端校验，防止别人乱发。
    # 生产环境务必改成强随机值并从环境变量注入。
    auth_token: str = os.getenv("AGENTGUARD_TOKEN", "dev-token-change-me")


settings = Settings()