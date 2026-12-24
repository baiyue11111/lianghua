"""集中式外部数据源 API 密钥管理（本地 data/credentials.json + 环境变量回退，零外部依赖）。

设计原则：
  - 所有需要 API Key / Token 的数据源统一在 PROVIDERS 中声明，杜绝密钥分散在各模块。
  - 持久化至 data/credentials.json（已被 .gitignore 忽略，仅属主可读写 0600），
    接口对外永远只返回脱敏掩码（不回传明文）。
  - 内存按文件 mtime 缓存，热读取 < 0.01 ms，零重复磁盘 I/O。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from threading import Lock

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_LOCK = Lock()
_CACHE: dict[Path, tuple[float | None, dict[str, dict]]] = {}

PROVIDERS: tuple[dict[str, str], ...] = (
    {
        "id": "fred",
        "name": "FRED（美联储经济数据）",
        "env_var": "FRED_API_KEY",
        "description": "官方免费 JSON API，用于纳斯达克基准、美元兑人民币汇率、全球美元流动性与信用压力雷达（替代易被 403 拦截的网页 CSV 导出）。",
        "docs_url": "https://fredaccount.stlouisfed.org/apikeys",
        "placeholder": "32 位小写字母与数字（例如 abcdef0123456789...）",
    },
    {
        "id": "tushare",
        "name": "Tushare Pro",
        "env_var": "TUSHARE_TOKEN",
        "description": "用于中证 1000 等 A 股指数历史成分股与扩展金融数据导入。",
        "docs_url": "https://tushare.pro/user/token",
        "placeholder": "粘贴 Tushare Pro Token",
    },
    {
        "id": "feishu_app_id",
        "name": "飞书应用 App ID",
        "env_var": "FEISHU_APP_ID",
        "description": "飞书企业自建应用 App ID（cli_xxx），用于官方 WebSocket 长连接实时推送、卡片按钮与远程 AI 修复。",
        "docs_url": "https://open.feishu.cn/app",
        "placeholder": "例如 cli_a1b2c3d4e5f6...",
    },
    {
        "id": "feishu_app_secret",
        "name": "飞书应用 App Secret",
        "env_var": "FEISHU_APP_SECRET",
        "description": "飞书企业自建应用密钥，配合 App ID 建立长连接并发送交互卡片。",
        "docs_url": "https://open.feishu.cn/app",
        "placeholder": "粘贴飞书 App Secret",
    },
    {
        "id": "feishu_target_id",
        "name": "飞书通知接收 ID（群/个人）",
        "env_var": "FEISHU_TARGET_ID",
        "description": "接收成交、告警与新策略卡片的飞书群 chat_id（oc_xxx）或个人 open_id（ou_xxx）；首次给机器人发 /id 可自动获取。",
        "docs_url": "https://open.feishu.cn/app",
        "placeholder": "oc_xxx（群）或 ou_xxx（私聊）",
    },
    {
        "id": "feishu_allowed_open_id",
        "name": "飞书允许操作者 Open ID（安全白名单）",
        "env_var": "FEISHU_ALLOWED_OPEN_ID",
        "description": "允许点击卡片按钮或提交本机 AI 修复指令的飞书用户 open_id（多个用逗号分隔），防止他人误触发。",
        "docs_url": "https://open.feishu.cn/app",
        "placeholder": "ou_xxx（首次私聊机器人发 /id 可查看）",
    },
)
_PROVIDER_BY_ID: dict[str, dict[str, str]] = {p["id"]: p for p in PROVIDERS}


def _store_path(root: Path | str | None = None) -> Path:
    base = Path(root) if root is not None else _PROJECT_ROOT
    return base / "data" / "credentials.json"


def _load_file(path: Path) -> dict[str, dict]:
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        _CACHE[path] = (None, {})
        return {}
    cached = _CACHE.get(path)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        entries = raw.get("providers") if isinstance(raw, dict) else {}
        data = entries if isinstance(entries, dict) else {}
    except Exception:
        data = {}
    _CACHE[path] = (mtime, data)
    return data


def mask_secret(value: str | None) -> str:
    """Return a safe masked preview without exposing the full key."""
    text = (value or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "•" * len(text)
    return f"{text[:4]}••••{text[-4:]}"


def get_key(provider_id: str, *, root: Path | str | None = None) -> str | None:
    """Resolve an API key: local credentials.json first, then environment variable."""
    spec = _PROVIDER_BY_ID.get(provider_id)
    if spec is None:
        raise KeyError(f"unknown credential provider: {provider_id}")
    path = _store_path(root)
    with _LOCK:
        saved = _load_file(path).get(provider_id)
        if isinstance(saved, dict):
            val = str(saved.get("value") or "").strip()
            if val:
                return val
    env_val = os.environ.get(spec["env_var"], "").strip()
    return env_val or None


def list_providers(*, root: Path | str | None = None) -> list[dict]:
    """Return all registered API providers with masked status (never plaintext)."""
    path = _store_path(root)
    with _LOCK:
        stored = _load_file(path)
    items = []
    for spec in PROVIDERS:
        pid = spec["id"]
        entry = stored.get(pid) if isinstance(stored.get(pid), dict) else None
        file_val = str(entry.get("value") or "").strip() if entry else ""
        env_val = os.environ.get(spec["env_var"], "").strip()
        if file_val:
            source, effective, updated_at = "file", file_val, entry.get("updated_at")
        elif env_val:
            source, effective, updated_at = "env", env_val, None
        else:
            source, effective, updated_at = "none", "", None
        items.append({
            "id": pid,
            "name": spec["name"],
            "env_var": spec["env_var"],
            "description": spec["description"],
            "docs_url": spec["docs_url"],
            "placeholder": spec["placeholder"],
            "configured": bool(effective),
            "source": source,
            "masked": mask_secret(effective),
            "updated_at": updated_at,
        })
    return items


def save_key(provider_id: str, value: str | None, *, root: Path | str | None = None) -> list[dict]:
    """Save or clear a provider's API key atomically (0600 permissions) and return updated provider list."""
    if provider_id not in _PROVIDER_BY_ID:
        raise ValueError(f"未知的 API 提供方：{provider_id}")
    cleaned = (value or "").strip()
    path = _store_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        stored = dict(_load_file(path))
        if cleaned:
            stored[provider_id] = {
                "value": cleaned,
                "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        else:
            stored.pop(provider_id, None)
        payload = json.dumps({"version": 1, "providers": stored}, ensure_ascii=False, indent=2) + "\n"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(payload, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(path)
        _CACHE.pop(path, None)
    return list_providers(root=root)
