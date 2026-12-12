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
    # SQLite 写锁等待（毫秒）。并发写时避免立刻 database is locked。
    tx_busy_timeout_ms: int = int(os.getenv("AGENTGUARD_TX_BUSY_TIMEOUT_MS", "5000"))
    # 完整性严格模式：篡改后拒绝续接；0 仅用于回滚演练，不作为验收配置。
    integrity_strict: bool = os.getenv("AGENTGUARD_INTEGRITY_STRICT", "1") != "0"
    # 凭证模式（F-003 / D-3）：single=旧单 token 兼容；split=执行/管理分离。
    # 默认 single 不改变现有部署；split 必须显式配置两个 token 才生效。
    auth_mode: str = os.getenv("AGENTGUARD_AUTH_MODE", "single")
    exec_token: str = os.getenv("AGENTGUARD_EXEC_TOKEN", "")
    admin_token: str = os.getenv("AGENTGUARD_ADMIN_TOKEN", "")
    # 读取端点默认脱敏 payload；设为 0 仅用于回滚展示（有泄露正文风险）。
    redact_payload: bool = os.getenv("AGENTGUARD_REDACT_PAYLOAD", "1") != "0"
    # 每会话写锁等待（毫秒）。超时返回 E_STORE_BUSY，绝不放行。
    session_lock_timeout_ms: int = int(
        os.getenv("AGENTGUARD_SESSION_LOCK_TIMEOUT_MS", "5000"))
    # 未绑定会话策略（D-8 已决）：deny | observe | allow。
    # 仅由调用点（L5 / WS）注入；PermissionService.check 默认仍 legacy allow。
    unbound_policy: str = os.getenv("AGENTGUARD_UNBOUND_POLICY", "deny")
    # 指令 ACK 超时（毫秒）：超时惰性判定 + 启动清扫；不回执就是失败。
    control_ack_timeout_ms: int = int(
        os.getenv("AGENTGUARD_CONTROL_ACK_TIMEOUT_MS", "30000"))
    # 指令状态机开关（回滚用；不影响真实发送）。
    control_state: bool = os.getenv("AGENTGUARD_CONTROL_STATE", "1") != "0"
    maas_endpoint: str = os.getenv("AGENTGUARD_MAAS_ENDPOINT", "")
    maas_model: str = os.getenv("AGENTGUARD_MAAS_MODEL", "")
    maas_api_key: str = os.getenv("AGENTGUARD_MAAS_API_KEY", "")
    verifier_endpoint: str = os.getenv('AGENTGUARD_VERIFIER_ENDPOINT', '')
    verifier_model: str = os.getenv('AGENTGUARD_VERIFIER_MODEL', '')
    verifier_api_key: str = os.getenv('AGENTGUARD_VERIFIER_API_KEY', '')
    semantic_alerts_enabled: bool = os.getenv("AGENTGUARD_SEMANTIC_ALERTS", "1") != "0"


settings = Settings()
