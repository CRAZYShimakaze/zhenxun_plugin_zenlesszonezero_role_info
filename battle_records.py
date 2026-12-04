"""绝区零战绩命令和米游社返回数据的整理。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any, NamedTuple


BATTLE_COMMAND_PATTERN = (
    r"^\s*(?:查询|查)?(?:绝区零)?\s*(本期|上期)?\s*"
    r"(式舆防卫战|式舆|危局强袭战|危局)\s*(本期|上期)?\s*$"
)
_AVATAR_DIR = Path(__file__).parent / "res" / "json_data" / "Avatars"
_CHINA_TIME = timezone(timedelta(hours=8))


class BattleQuery(NamedTuple):
    kind: str
    schedule_type: int


def parse_battle_command(text: str) -> BattleQuery | None:
    match = re.fullmatch(BATTLE_COMMAND_PATTERN, text)
    if not match:
        return None
    before, name, after = match.groups()
    if before and after and before != after:
        return None
    return BattleQuery(
        "shiyu" if name in {"式舆", "式舆防卫战"} else "assault",
        2 if (before or after) == "上期" else 1,
    )


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value: Any, default: str = "—") -> str:
    if value is None or value == "":
        return default
    return str(value)


def _duration(value: Any) -> str:
    if isinstance(value, dict):
        try:
            seconds = sum(int(value.get(key) or 0) * scale for key, scale in (
                ("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)
            ))
        except (TypeError, ValueError):
            return "—"
    else:
        try:
            seconds = int(value)
        except (TypeError, ValueError):
            return "—"
    if seconds < 0:
        return "—"
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes:02d}:{seconds:02d}"


def _date(value: Any) -> str:
    try:
        if isinstance(value, dict):
            return f"{int(value['year']):04d}.{int(value['month']):02d}.{int(value['day']):02d}"
        if str(value).isdigit() and int(value) > 0:
            return datetime.fromtimestamp(int(value), _CHINA_TIME).strftime("%Y.%m.%d")
        if isinstance(value, str):
            return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%Y.%m.%d")
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        pass
    return ""


def _date_range(start: Any, end: Any) -> str:
    dates = (_date(start), _date(end))
    return " — ".join(dates) if all(dates) else ""


def _percent(value: Any) -> str:
    try:
        return f"{int(value) / 100:g}%"
    except (ValueError, TypeError, OverflowError):
        return "—"


@lru_cache(maxsize=512)
def _avatar_name(role_id: str) -> str:
    if not role_id.isdigit():
        return ""
    try:
        data = json.loads((_AVATAR_DIR / f"{role_id}.json").read_text(encoding="utf-8"))
        return str(data.get("Name") or "")
    except (OSError, ValueError, TypeError):
        return ""


def _avatar(data: dict, *, bangboo: bool = False) -> dict:
    role_id = str(data.get("id") or "")
    return {
        "name": str(data.get("name") or ("邦布" if bangboo else _avatar_name(role_id)) or "未知角色"),
        "icon": str(data.get("role_square_url") or data.get("bangboo_rectangle_url") or data.get("icon") or ""),
        "level": _text(data.get("level"), ""),
        "rank": _text(data.get("rank"), "") if not bangboo else "",
        "rarity": _text(data.get("rarity"), ""),
        "bangboo": bangboo,
    }


def _team(data: dict, avatars_key: str = "avatar_list") -> list[dict]:
    avatars = [_avatar(avatar) for avatar in _list(data.get(avatars_key))]
    buddy = _dict(data.get("buddy"))
    if buddy and buddy.get("id"):
        avatars.append(_avatar(buddy, bangboo=True))
    return avatars


def _row(label: str, value: str, avatars: list[dict], *, note: str = "", icon: str = "") -> dict:
    return {"label": label, "value": value, "avatars": avatars, "note": note, "icon": icon}


def _shiyu_v1(data: dict) -> tuple[list[dict], list[dict]]:
    metrics = [
        {"label": "最高通关", "value": _text(data.get("max_layer"))},
        {"label": "最快通关", "value": _duration(data.get("fast_layer_time"))},
    ]
    ratings = {str(r.get("rating")): _text(r.get("times"), "0") for r in _list(data.get("rating_list"))}
    if ratings:
        metrics.append({"label": "通关评级", "value": "  ".join(f"{rank} × {ratings[rank]}" for rank in ("S", "A", "B") if rank in ratings)})
    rows = []
    for floor in _list(data.get("all_floor_detail")):
        label = str(floor.get("zone_name") or f"第 {_text(floor.get('layer_index'))} 层")
        rating = _text(floor.get("rating"))
        for key, side in (("node_1", "上半"), ("node_2", "下半")):
            node = _dict(floor.get(key))
            if not node:
                continue
            enemies = _list(_dict(node.get("monster_info")).get("list"))
            enemy_names = " / ".join(str(e["name"]) for e in enemies if e.get("name"))
            rows.append(_row(f"{label} · {side}", f"评级 {rating}  ·  {_duration(node.get('battle_time'))}", _team(node, "avatars"), note=enemy_names))
    return metrics, rows


def _shiyu_v2(data: dict) -> tuple[list[dict], list[dict]]:
    brief = _dict(data.get("brief"))
    metrics = [
        {"label": "最终评级", "value": _text(brief.get("rating"))},
        {"label": "总得分", "value": _text(brief.get("score"))},
        {"label": "总用时", "value": _duration(brief.get("battle_time"))},
    ]
    if brief.get("rank_percent") is not None:
        metrics.append({"label": "排名百分比", "value": _percent(brief.get("rank_percent"))})
    rows = []
    for key, title in (("fourth_layer_detail", "第四战线"), ("fitfh_layer_detail", "第五战线")):
        detail = _dict(data.get(key))
        for index, layer in enumerate(_list(detail.get("layer_challenge_info_list")), 1):
            parts = []
            rating = layer.get("rating") or detail.get("rating")
            if rating:
                parts.append(f"评级 {rating}")
            if layer.get("score") is not None:
                score = _text(layer.get("score"))
                max_score = layer.get("max_score")
                parts.append(f"{score}/{max_score} 分" if max_score else f"{score} 分")
            if layer.get("battle_time") is not None:
                parts.append(_duration(layer.get("battle_time")))
            rows.append(_row(f"{title} · 第 {index} 场", "  ·  ".join(parts) or "—", _team(layer), icon=str(layer.get("monster_pic") or "")))
    return metrics, rows


def _assault(data: dict) -> tuple[list[dict], list[dict]]:
    metrics = [
        {"label": "总得分", "value": _text(data.get("total_score"))},
        {"label": "总星数", "value": _text(data.get("total_star"))},
    ]
    if data.get("rank_percent") is not None:
        metrics.append({"label": "排名百分比", "value": _percent(data.get("rank_percent"))})
    if data.get("hard_rank_percent") is not None and data.get("has_hard"):
        metrics.append({"label": "逆境排名", "value": _percent(data.get("hard_rank_percent"))})
    rows = []
    for key, section in (("list", "常规"), ("hard_list", "逆境")):
        for index, item in enumerate(_list(data.get(key)), 1):
            boss_data = item.get("boss")
            boss = _list(boss_data)[0] if _list(boss_data) else _dict(boss_data)
            name = str(boss.get("name") or f"挑战 {index}")
            parts = []
            if item.get("score") is not None:
                parts.append(f"{item['score']} 分")
            if item.get("star") is not None:
                max_star = item.get("total_star")
                parts.append(f"{item['star']}/{max_star} 星" if max_star else f"{item['star']} 星")
            rows.append(_row(f"{section} · {name}", "  ·  ".join(parts) or "—", _team(item), icon=str(boss.get("icon") or "")))
    return metrics, rows


def build_battle_report(kind: str, data: dict, *, uid: str, nickname: str, schedule_type: int) -> dict:
    if kind not in {"shiyu", "assault"} or schedule_type not in {1, 2} or not isinstance(data, dict):
        raise ValueError("不支持的绝区零战绩数据")
    title, english = ("式舆防卫战", "SHIYU DEFENSE") if kind == "shiyu" else ("危局强袭战", "DEADLY ASSAULT")
    if kind == "shiyu":
        version = data.get("hadal_ver")
        if version not in {"v1", "v2"} or not isinstance(data.get(f"hadal_info_{version}"), dict):
            raise ValueError("米游社返回了无法识别的式舆战绩格式")
        payload = data[f"hadal_info_{version}"]
        metrics, rows = (_shiyu_v1(payload) if version == "v1" else _shiyu_v2(payload))
        start = payload.get("hadal_begin_time") or payload.get("begin_time")
        end = payload.get("hadal_end_time") or payload.get("end_time")
        has_data = bool(payload.get("has_data", bool(rows or payload.get("brief"))))
    else:
        metrics, rows = _assault(data)
        start, end = data.get("start_time"), data.get("end_time")
        has_data = bool(data.get("has_data", bool(rows)))
    period = "本期" if schedule_type == 1 else "上期"
    return {
        "kind": kind, "title": title, "english": english, "period": period,
        "date_range": _date_range(start, end), "uid": uid, "nickname": nickname or "绳匠",
        "metrics": metrics if has_data else [], "rows": rows if has_data else [],
        "empty_message": "" if rows and has_data else ("暂无详细挑战记录" if has_data else f"{period}暂无{title}记录"),
    }
