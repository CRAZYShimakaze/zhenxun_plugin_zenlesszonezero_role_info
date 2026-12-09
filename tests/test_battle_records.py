from __future__ import annotations

import ast
import asyncio
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


records = _module("zzz_records_test", "battle_records.py")
render = _module("zzz_render_test", "battle_render.py")


@pytest.mark.parametrize("command, expected", [
    ("式舆", ("shiyu", 1)), ("式舆防卫战上期", ("shiyu", 2)),
    ("查询绝区零上期式舆", ("shiyu", 2)), ("上期危局", ("assault", 2)),
    ("危局强袭战本期", ("assault", 1)), ("查绝区零危局", ("assault", 1)),
])
def test_commands(command, expected):
    assert records.parse_battle_command(command) == expected


@pytest.mark.parametrize("command", ["式舆配队", "危局攻略", "#式舆", "上期式舆本期", "深渊"])
def test_commands_do_not_capture_other_messages(command):
    assert records.parse_battle_command(command) is None


def test_shiyu_v1_keeps_both_teams_and_ratings():
    avatar = {"id": 1011, "level": 60, "rank": 2, "role_square_url": "https://fastcdn.mihoyo.com/a.png"}
    payload = {"hadal_ver": "v1", "hadal_info_v1": {
        "has_data": True, "max_layer": 7, "fast_layer_time": 95,
        "rating_list": [{"rating": "S", "times": 6}, {"rating": "A", "times": 1}],
        "all_floor_detail": [{"zone_name": "第七层", "rating": "S",
            "node_1": {"avatars": [avatar], "battle_time": 35},
            "node_2": {"avatars": [avatar], "battle_time": 60}}],
    }}
    report = records.build_battle_report("shiyu", payload, uid="1", nickname="用户", schedule_type=2)
    assert report["period"] == "上期"
    assert [row["label"] for row in report["rows"]] == ["第七层 · 上半", "第七层 · 下半"]
    assert report["rows"][0]["avatars"][0]["name"] == "安比"
    assert report["rows"][1]["value"] == "评级 S  ·  01:00"
    assert report["metrics"][1]["value"] == "01:35"


def test_shiyu_v2_frontiers_and_empty_period():
    avatar = {"id": 1011, "level": 60, "rank": 0}
    layer = {"rating": "S", "score": 100, "max_score": 120, "battle_time": 75, "avatar_list": [avatar]}
    payload = {"hadal_ver": "v2", "hadal_info_v2": {
        "begin_time": "2026-12-01 10:00:00", "end_time": "2026-12-15 10:00:00",
        "brief": {"rating": "S+", "score": 500, "battle_time": 180, "rank_percent": 1234},
        "fourth_layer_detail": {"rating": "S", "layer_challenge_info_list": [layer]},
        "fitfh_layer_detail": {"layer_challenge_info_list": [layer, layer]},
    }}
    report = records.build_battle_report("shiyu", payload, uid="1", nickname="用户", schedule_type=1)
    assert report["date_range"] == "2026.12.01 — 2026.12.15"
    assert [row["label"] for row in report["rows"]] == ["第四战线 · 第 1 场", "第五战线 · 第 1 场", "第五战线 · 第 2 场"]
    assert report["rows"][1]["value"] == "评级 S  ·  100/120 分  ·  01:15"
    assert report["metrics"][-1]["value"] == "12.34%"
    assert not report["empty_message"]
    empty = records.build_battle_report("shiyu", {"hadal_ver": "v2", "hadal_info_v2": {"brief": None, "fitfh_layer_detail": None, "fourth_layer_detail": None}}, uid="1", nickname="用户", schedule_type=2)
    assert empty["empty_message"] == "上期暂无式舆防卫战记录"
    with pytest.raises(ValueError):
        records.build_battle_report("shiyu", {"hadal_ver": "v3"}, uid="1", nickname="用户", schedule_type=1)


def test_assault_normal_and_hard_and_empty():
    challenge = {"score": 23000, "star": 3, "total_star": 3, "boss": [{"name": "测试首领"}], "avatar_list": [{"id": 1011, "rank": 0}], "buddy": {"id": 1, "level": 50}}
    report = records.build_battle_report("assault", {"has_data": True, "total_score": 23000, "total_star": 3, "rank_percent": 254, "has_hard": True, "hard_rank_percent": 145, "list": [challenge], "hard_list": [challenge]}, uid="1", nickname="用户", schedule_type=1)
    assert [row["label"] for row in report["rows"]] == ["常规 · 测试首领", "逆境 · 测试首领"]
    assert report["rows"][0]["value"] == "23000 分  ·  3/3 星"
    assert [a["name"] for a in report["rows"][0]["avatars"]] == ["安比", "邦布"]
    assert report["metrics"][-1]["value"] == "1.45%"
    empty = records.build_battle_report("assault", {"has_data": False, "list": [], "hard_list": []}, uid="1", nickname="用户", schedule_type=2)
    assert empty["empty_message"] == "上期暂无危局强袭战记录"


def test_html_escapes_values_and_blocks_untrusted_icons():
    report = {"english": "TEST", "title": "<script>", "period": "本期", "date_range": "", "nickname": "<用户>", "uid": "1", "metrics": [], "rows": [{"label": "记录", "value": "S", "note": "", "icon": "https://example.com/x.png", "avatars": []}]}
    html = render.render_battle_html(report)
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert "https://example.com/x.png" not in html
    assert render._trusted_url("https://fastcdn.mihoyo.com/a.png")
    assert not render._trusted_url("https://mihoyo.com.example.com/a.png")


def _handler(monkeypatch, user, api_result):
    package = "zzzbattletest.plugins.zzz"
    for name in ("zzzbattletest", "zzzbattletest.plugins", package, "zzzbattletest.plugins.mys_sign"):
        module = ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    state = SimpleNamespace(calls=[], sent=[], closed=0)
    data_store = ModuleType("zzzbattletest.plugins.mys_sign.data_store")
    data_store.load_user = lambda user_id: user
    api_module = ModuleType("zzzbattletest.plugins.mys_sign.mys_api")
    class API:
        async def get_zzz_battle_records(self, received_user, **kwargs):
            state.calls.append((received_user, kwargs))
            await kwargs["captcha_notifier"]("https://captcha.invalid")
            if isinstance(api_result, Exception):
                raise api_result
            return api_result
        async def close(self):
            state.closed += 1
    api_module.MysAPI = API
    sync = ModuleType(package + ".mys_sync")
    sync.get_uid_binding = lambda user_id: "123"
    sync.select_zzz_role = lambda user, uid: {"game_uid": uid, "region": "prod_gf_cn", "nickname": "玩家"}
    renderer = ModuleType(package + ".battle_render")
    async def render_image(report):
        state.report = report
        return b"png"
    renderer.render_battle_report = render_image
    for mod in (data_store, api_module, sync, renderer):
        monkeypatch.setitem(sys.modules, mod.__name__, mod)
    source = ast.parse((ROOT / "mys_commands.py").read_text(encoding="utf-8"))
    node = next(node for node in source.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "_query_battle_record")
    class Segment:
        @staticmethod
        def reply(message_id): return "回复 "
        @staticmethod
        def image(data): return ("image", data)
    class Matcher:
        async def send(self, message): state.sent.append(message)
    namespace = {"__package__": package, "MessageEvent": object, "MessageSegment": Segment,
        "parse_battle_command": records.parse_battle_command, "build_battle_report": records.build_battle_report,
        "_battle_record_users": set(), "battle_record": Matcher(), "logger": SimpleNamespace(warning=lambda msg: None)}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / "mys_commands.py"), "exec"), namespace)
    return namespace["_query_battle_record"], namespace, state


def test_handler_uses_selected_account_and_period_and_closes_api(monkeypatch):
    handler, namespace, state = _handler(monkeypatch, {"token": "fixture"}, {"has_data": False})
    event = SimpleNamespace(user_id=42, message_id=1, get_plaintext=lambda: "上期危局")
    assert asyncio.run(handler(event)) == ("image", b"png")
    assert state.calls[0][1]["kind"] == "assault"
    assert state.calls[0][1]["schedule_type"] == 2
    assert state.calls[0][1]["uid"] == "123"
    assert state.report["empty_message"] == "上期暂无危局强袭战记录"
    assert "验证码" in state.sent[0]
    assert state.closed == 1 and not namespace["_battle_record_users"]


def test_handler_closes_api_after_failure_and_checks_login(monkeypatch):
    event = SimpleNamespace(user_id=42, message_id=1, get_plaintext=lambda: "式舆")
    handler, namespace, state = _handler(monkeypatch, {"token": "fixture"}, RuntimeError("验证超时"))
    assert "验证超时" in asyncio.run(handler(event))
    assert state.closed == 1 and not namespace["_battle_record_users"]
    handler, _, state = _handler(monkeypatch, None, {})
    assert "扫码登录" in asyncio.run(handler(event))
    assert not state.calls
