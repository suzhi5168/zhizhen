"""智诊内置技能公共配置加载器（无外部项目路径依赖）。"""

import os
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

import yaml

# zhizhen/skills/_common/config_loader.py -> zhizhen/
ZHIZHEN_ROOT = Path(__file__).resolve().parents[2]


class ConfigError(RuntimeError):
    """配置文件缺失或格式异常。"""


def get_project_root() -> Path:
    override = os.getenv("ZHIZHEN_ROOT", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return ZHIZHEN_ROOT


def get_config_dir() -> Path:
    override = os.getenv("ZHIZHEN_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return get_project_root() / "config"


def get_data_dir() -> Path:
    override = os.getenv("ZHIZHEN_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return get_project_root() / "data"


def resolve_path(raw: str, base: Optional[Path] = None) -> Path:
    path = Path(str(raw)).expanduser()
    if path.is_absolute():
        return path.resolve()
    return ((base or get_project_root()) / path).resolve()


def _read_yaml(path: Path, required: bool = False) -> Dict[str, Any]:
    if not path.exists():
        if required:
            raise ConfigError("缺少配置文件: %s" % path)
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError("YAML 格式错误 (%s): %s" % (path.name, exc))
    except OSError as exc:
        raise ConfigError("无法读取配置文件 (%s): %s" % (path.name, exc))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError("配置文件顶层必须是对象映射: %s" % path.name)
    return data


def load_datasources(config_path: Optional[Path] = None) -> Dict[str, Any]:
    path = config_path or (get_config_dir() / "datasources.yaml")
    return _read_yaml(path, required=True)


def load_secrets(secrets_path: Optional[Path] = None) -> Dict[str, Any]:
    path = secrets_path or (get_config_dir() / "secrets.yaml")
    return _read_yaml(path, required=False)


def is_filled(value: Any) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    return bool(text) and text not in ("待填", "REPLACE_ME", "YOUR_TOKEN", "YOUR_PASSWORD")


def mask_secrets(text: str, secret_values: Iterable[Any]) -> str:
    """在日志或报错信息返回前遮蔽所有敏感凭证字符串。"""
    result = str(text or "")
    for secret in secret_values:
        token = str(secret or "").strip()
        if len(token) >= 4:
            result = result.replace(token, "***")
    return result
