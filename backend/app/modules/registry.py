"""能力模块注册中心与工作室素材清单接口。

当前阶段暂不强制账号登录拦截，默认启用全部模块（dev 视角）；
后期接入账号权限时，只需按用户角色调用 resolve_enabled_modules(role) 即可同时约束接口、对话意图与前端工作室图标槽位。
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter

from ..config import settings

MODULE_COMPANION = "companion"
MODULE_AUTO_PATROL = "auto_patrol"
MODULE_ONLINE_QA = "online_qa"

MODULES: Dict[str, Dict[str, Any]] = {
    MODULE_COMPANION: {
        "id": MODULE_COMPANION,
        "name": "生活陪伴",
        "desc": "朋友闲聊、投喂、哄睡、个人待办与值班手账",
        "roles": ["dev", "biz"],
    },
    MODULE_AUTO_PATROL: {
        "id": MODULE_AUTO_PATROL,
        "name": "线上自动排查",
        "desc": "定时巡检、告警队列、Kibana 日志、GitLab 线上代码与技术根因排查",
        "roles": ["dev"],
    },
    MODULE_ONLINE_QA: {
        "id": MODULE_ONLINE_QA,
        "name": "线上业务问答",
        "desc": "老板电器小程序、ROKI 食神 H5、积分订单工单等线上业务咨询与只读核查",
        "roles": ["dev", "biz"],
    },
}

ROLE_MODULE_PRESETS: Dict[str, List[str]] = {
    "dev": [MODULE_COMPANION, MODULE_AUTO_PATROL, MODULE_ONLINE_QA],
    "biz": [MODULE_COMPANION, MODULE_ONLINE_QA],
}

router = APIRouter(tags=["modules"])

_IMG_EXTS = (".png", ".webp", ".jpg", ".jpeg", ".svg")
_VIDEO_EXTS = (".mp4", ".webm")


def resolve_enabled_modules(role: Optional[str] = None) -> List[str]:
    """按角色解析已启用能力模块；未指定角色时默认返回 dev 完整模块集。"""
    key = (role or "dev").strip().lower()
    if key in ROLE_MODULE_PRESETS:
        return list(ROLE_MODULE_PRESETS[key])
    return list(ROLE_MODULE_PRESETS["dev"])


def has_module(enabled_modules: List[str], module_id: str) -> bool:
    return module_id in (enabled_modules or [])


def _discover_studio_manifest(role: Optional[str] = None) -> Dict[str, Any]:
    """扫描 backend/web/pet/studio/ 下的自定义房间底图、固定机位循环视频与 ROBAM 拟物小图标。"""
    studio_dir = settings.web_dir / "pet" / "studio"
    enabled = resolve_enabled_modules(role)

    # 1. 背景底图优先级：用户自放的 jpg/png/webp 优先于内置 svg 兜底图
    room_image = ""
    for ext in (".jpg", ".jpeg", ".png", ".webp", ".svg"):
        candidate = studio_dir / ("room-base" + ext)
        if candidate.is_file():
            room_image = "/static/pet/studio/" + candidate.name
            break

    # 2. 固定机位循环短片（如 coding.mp4 / eating.mp4 / sleeping.mp4 / greet.mp4 / tablet.mp4）
    scenes: Dict[str, Dict[str, str]] = {}
    scenes_dir = studio_dir / "scenes"
    if scenes_dir.is_dir():
        for item in sorted(scenes_dir.iterdir()):
            if not item.is_file():
                continue
            ext = item.suffix.lower()
            stem = item.stem.lower()
            if ext in _VIDEO_EXTS:
                scenes[stem] = {"type": "video", "url": "/static/pet/studio/scenes/" + item.name}
            elif ext in _IMG_EXTS and stem not in scenes:
                scenes[stem] = {"type": "image", "url": "/static/pet/studio/scenes/" + item.name}

    # 3. 用户自定义 ROBAM 拟物小图标（props/<id>.png|webp|svg）
    custom_icons: Dict[str, str] = {}
    props_dir = studio_dir / "props"
    if props_dir.is_dir():
        for item in sorted(props_dir.iterdir()):
            if not item.is_file():
                continue
            if item.suffix.lower() in _IMG_EXTS:
                stem = item.stem.lower()
                if stem not in custom_icons or item.suffix.lower() in (".png", ".webp"):
                    custom_icons[stem] = "/static/pet/studio/props/" + item.name

    # 4. 读取 studio-props.json 槽位定义并自动挂载已放入的自定义图标
    props: List[Dict[str, Any]] = []
    props_cfg = studio_dir / "studio-props.json"
    if props_cfg.is_file():
        try:
            raw_list = json.loads(props_cfg.read_text(encoding="utf-8"))
            if isinstance(raw_list, list):
                for entry in raw_list:
                    if not isinstance(entry, dict):
                        continue
                    prop = dict(entry)
                    pid = str(prop.get("id") or "").strip().lower()
                    if pid and pid in custom_icons:
                        prop["icon_url"] = custom_icons[pid]
                    elif prop.get("icon"):
                        icon_path = props_dir / str(prop["icon"])
                        if icon_path.is_file():
                            prop["icon_url"] = "/static/pet/studio/props/" + icon_path.name
                    props.append(prop)
        except Exception:  # noqa: BLE001
            props = []

    return {
        "ok": True,
        "role": (role or "dev").strip().lower(),
        "enabled_modules": enabled,
        "room_image": room_image,
        "scenes": scenes,
        "props": props,
        "custom_icon_count": len(custom_icons),
        "custom_scene_count": len(scenes),
    }


@router.get("/api/modules")
async def get_modules(role: str = "dev"):
    enabled = resolve_enabled_modules(role)
    return {
        "ok": True,
        "role": (role or "dev").strip().lower(),
        "enabled_modules": enabled,
        "modules": [
            dict(MODULES[m], enabled=(m in enabled))
            for m in (MODULE_COMPANION, MODULE_AUTO_PATROL, MODULE_ONLINE_QA)
        ],
    }


@router.get("/api/studio/manifest")
async def get_studio_manifest(role: str = "dev"):
    return _discover_studio_manifest(role=role)


@router.get("/api/studio/health")
async def get_studio_health(role: str = "dev"):
    """返回工作室 ROBAM 服务健康映射；未启用 auto_patrol 时返回空映射，避免泄露服务端状态。"""
    enabled = resolve_enabled_modules(role)
    if not has_module(enabled, MODULE_AUTO_PATROL):
        return {"ok": True, "role": (role or "dev").strip().lower(), "services": {}, "urgent_total": 0}
    from .auto_patrol import get_service_health_snapshot

    services = get_service_health_snapshot()
    urgent_total = sum(int(item.get("urgent") or 0) for item in services.values())
    return {
        "ok": True,
        "role": (role or "dev").strip().lower(),
        "services": services,
        "urgent_total": urgent_total,
    }
