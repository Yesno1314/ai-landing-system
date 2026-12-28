"""全局配置：路径、密钥、默认参数。生产环境通过环境变量覆盖。"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]          # .../ai-landing-system/backend
PROJECT_DIR = BASE_DIR.parent                            # .../ai-landing-system
DATA_DIR = Path(os.getenv("APP_DATA_DIR", BASE_DIR / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
EXPORT_DIR = DATA_DIR / "exports"
DB_PATH = DATA_DIR / "app.db"
FRONTEND_DIR = PROJECT_DIR / "frontend"

SECRET = os.getenv("APP_SECRET", "ai-landing-dev-secret-please-change")
TOKEN_TTL_HOURS = int(os.getenv("APP_TOKEN_TTL_HOURS", "12"))

# AI 网关默认值（可在「系统设置-AI 能力」中在线修改，写入 settings 表）
DEFAULT_SETTINGS = {
    "ai.provider": "auto",          # auto | local | openai
    "ai.base_url": "",              # 例如 https://api.openai.com/v1
    "ai.api_key": "",
    "ai.model_text": "gpt-4o-mini",
    "ai.model_vision": "gpt-4o-mini",
    "ai.timeout": "30",
    "alert.contract_days": "30,15,7",
    "alert.receivable_days": "90",
    "org.name": "企服财税（示例）",
    # 外发通道（V1.3）：none 时一切外发保持「待发送」，绝不写「已发送」
    "notify.channel": "none",          # none | smtp | webhook
    "notify.smtp_host": "",
    "notify.smtp_port": "465",
    "notify.smtp_user": "",
    "notify.smtp_password": "",
    "notify.smtp_from": "",
    "notify.smtp_tls": "1",
    "notify.webhook_url": "",
    "notify.webhook_kind": "wecom",    # wecom | generic
    # ---- WeKnora 外部知识源（V1.4）----
    "kb.weknora_url": "",              # 例如 http://10.0.0.21:8080（不带 /api/v1）
    "kb.weknora_api_key": "",          # 空间级 API Key，需 retrieve 权限
    "kb.weknora_tenant_id": "",        # 平台级 Key 才需要
    "kb.weknora_kb_ids": "",           # 逗号分隔的知识库 ID（可点「拉取列表」后填）
    "kb.weknora_mode": "off",          # off | fallback | merge
    "kb.weknora_topk": "5",
}

for d in (DATA_DIR, UPLOAD_DIR, EXPORT_DIR):
    d.mkdir(parents=True, exist_ok=True)
