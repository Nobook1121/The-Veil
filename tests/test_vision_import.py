"""图片识图接入剧本导入：视觉请求的降级、材料接线、开关与报告计数。

全部用桩：不发真实请求、不读真实平台配置、不写 ``data/config``。三块分别验证：

- :func:`trpg_server.agents.vision_provider.describe_image` 在 200 / 400 / 超时 / 无平台
  四种情况下的返回，尤其是「失败只降级、绝不抛异常、绝不反复重试」；
- :func:`trpg_server.scenario_supplements.prepare_supplements` 把描述写进正文的格式，
  以及失败时正文不变、只补一条可读 warning；
- ``vision=off`` 时一次都不调用视觉模型，报告里的 ``images_described`` /
  ``images_vision_failed`` 计数正确。
"""
from __future__ import annotations

import io as _io
import json

import pytest
from flask import Flask

from trpg_server import ai_platform_resolver
from trpg_server.agents import vision_provider
from trpg_server.routes.scenario_imports import bp as scenario_imports_bp
from trpg_server.scenario_import_pipeline import vision_callback_for, vision_enabled
from trpg_server.scenario_supplements import (
    build_supplement_report_fields,
    collect_supplement_uploads,
    prepare_supplements,
    stage_supplement_sources,
    supplement_triggers,
    supplement_vision_warnings,
    supplement_warnings,
)

PNG = b"\x89PNG\r\n\x1a\n-map-bytes"


# ---------------------------------------------------------------------------
# 夹具与桩
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fresh_platform_health():
    """平台健康缓存是模块级状态：每个用例前后都清空，避免用例之间互相影响。"""
    ai_platform_resolver.reset_health()
    yield
    ai_platform_resolver.reset_health()


class _Response:
    """minimal ``requests.Response`` 替身：只要 ``status_code`` / ``text`` / ``json()``。"""

    def __init__(self, status_code: int, payload=None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._payload


def _target(platform: str = "vision-platform", model: str = "vision-model") -> dict:
    return {
        "platform": platform,
        "model": model,
        "endpoint": f"https://{platform}.test/v1/chat/completions",
        "headers": {},
        "api_key": "test-key",
        "timeout": 30,
        "capabilities": ["chat", "vision"],
    }


def _patch_targets(monkeypatch, *, vision=(), chat=()):
    """按用途返回候选平台；空元组表示该用途没有可用平台。"""
    table = {"vision": list(vision), "chat": list(chat)}
    monkeypatch.setattr(
        vision_provider,
        "resolve_platform_targets",
        lambda config_dir, purpose, **kwargs: list(table.get(purpose, ())),
    )
    return table


def _patch_post(monkeypatch, handler):
    """把 ``post_with_retry`` 换成桩，并记录每次调用（用于断言重试次数）。"""
    calls: list[dict] = []

    def fake_post(url, *, headers, payload, timeout, max_retries, **kwargs):
        calls.append(
            {"url": url, "headers": headers, "payload": payload, "timeout": timeout, "max_retries": max_retries}
        )
        return handler(url, payload)

    monkeypatch.setattr(vision_provider, "post_with_retry", fake_post)
    return calls


class _UploadFile:
    """最小化的 werkzeug FileStorage 替身，只提供 ``filename`` 与 ``read()``。"""

    def __init__(self, filename: str, payload: bytes) -> None:
        self.filename = filename
        self._payload = payload

    def read(self) -> bytes:
        return self._payload


class _Ocr:
    """OCR 桩：``extract(raw) -> [{"text": ...}]``。"""

    def __init__(self, *texts: str) -> None:
        self._rows = [{"text": text} for text in texts]

    def extract(self, raw):  # noqa: ARG002 - 只关心返回的行
        return list(self._rows)


def _stage(tmp_path, files, roles=None):
    uploads = collect_supplement_uploads([_UploadFile(name, data) for name, data in files], roles)
    return stage_supplement_sources(tmp_path, uploads), uploads


def _vision_ok(text: str = "一张俯视的海图，礁石上立着灯塔。", calls: list | None = None):
    """识图成功桩；给了 ``calls`` 就把每次 (raw, mime) 记下来。"""

    def describe(raw, mime=""):
        if calls is not None:
            calls.append((raw, mime))
        return {"ok": True, "text": text, "model": "vision-model", "reason": ""}

    return describe


def _vision_fail(reason: str = "平台拒绝了这个请求（HTTP 400），该模型可能不支持图片输入"):
    def describe(raw, mime=""):
        return {"ok": False, "text": "", "model": "", "reason": reason}

    return describe


# ---------------------------------------------------------------------------
# describe_image：成功 / 400 / 超时 / 无平台 / 探测只试一次
# ---------------------------------------------------------------------------


def test_describe_image_returns_text_on_200(monkeypatch, tmp_path):
    _patch_targets(monkeypatch, vision=[_target()])
    calls = _patch_post(
        monkeypatch,
        lambda url, payload: _Response(200, {"choices": [{"message": {"content": "  灯塔立在礁石上。  "}}]}),
    )

    result = vision_provider.describe_image(PNG, "image/png", config_dir=tmp_path)

    assert result["ok"] is True
    assert result["text"] == "灯塔立在礁石上。"
    assert result["model"] == "vision-model"
    assert result["reason"] == ""
    # 图片以 image_url 的 data URI 送进 user 消息，且刻意不重试。
    assert calls[0]["max_retries"] == 0
    content = calls[0]["payload"]["messages"][0]["content"]
    assert content[0]["type"] == "text"
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_describe_image_reports_readable_reason_on_400(monkeypatch, tmp_path):
    _patch_targets(monkeypatch, vision=[_target()])
    calls = _patch_post(
        monkeypatch,
        lambda url, payload: _Response(400, None, text='{"error": {"message": "model does not support image input"}}'),
    )

    result = vision_provider.describe_image(PNG, "image/png", config_dir=tmp_path)

    assert result["ok"] is False
    assert result["text"] == ""
    # 原因要能给人看：既说清状态码含义，也带上平台原文。
    assert "HTTP 400" in result["reason"]
    assert "model does not support image input" in result["reason"]
    assert len(calls) == 1


def test_describe_image_timeout_degrades_without_raising(monkeypatch, tmp_path):
    _patch_targets(monkeypatch, vision=[_target()])

    def boom(url, payload):
        raise TimeoutError("request timed out after 30s")

    _patch_post(monkeypatch, boom)

    result = vision_provider.describe_image(PNG, "image/png", config_dir=tmp_path)

    assert result["ok"] is False
    assert "timed out" in result["reason"]
    assert result["model"] == ""


def test_describe_image_without_any_platform_never_requests(monkeypatch, tmp_path):
    _patch_targets(monkeypatch)
    monkeypatch.setattr(
        vision_provider,
        "post_with_retry",
        lambda *args, **kwargs: pytest.fail("没有平台时不该发请求"),
    )

    result = vision_provider.describe_image(PNG, "image/png", config_dir=tmp_path)

    assert result["ok"] is False
    assert "没有可用的 AI 平台" in result["reason"]


def test_undeclared_platform_is_probed_once_then_skipped(monkeypatch, tmp_path):
    """没有任何平台声明视觉时，用普通对话平台保守探测一次；失败后不再重复试。"""
    _patch_targets(monkeypatch, chat=[_target(platform="chat-only")])
    calls = _patch_post(
        monkeypatch,
        lambda url, payload: _Response(400, None, text="model does not support image input"),
    )

    first = vision_provider.describe_image(PNG, "image/png", config_dir=tmp_path)
    second = vision_provider.describe_image(PNG, "image/png", config_dir=tmp_path)

    assert first["ok"] is False and second["ok"] is False
    # 第二张图直接被健康缓存挡住：导入十几张图时不会每张都撞一次同样的 400。
    assert len(calls) == 1
    assert "chat-only" in second["reason"]


def test_declared_vision_platform_wins_over_probe(monkeypatch, tmp_path):
    _patch_targets(monkeypatch, vision=[_target(platform="declared")], chat=[_target(platform="chat-only")])
    calls = _patch_post(
        monkeypatch,
        lambda url, payload: _Response(200, {"choices": [{"message": {"content": "地图。"}}]}),
    )

    result = vision_provider.describe_image(PNG, "image/png", config_dir=tmp_path)

    assert result["ok"] is True
    assert calls[0]["url"].startswith("https://declared.test/")


# ---------------------------------------------------------------------------
# prepare_supplements：描述写进正文 / 失败保留现状
# ---------------------------------------------------------------------------


def test_kp_image_content_gets_description_before_ocr_text(tmp_path):
    entries, _uploads = _stage(tmp_path, [("KP地图-灯塔.png", PNG)], ['["kp"]'])
    calls: list = []

    results = prepare_supplements(
        tmp_path,
        {"supplements": entries},
        ocr_provider=_Ocr("灯塔", "北纬 42°"),
        vision=_vision_ok("一张俯视的海图，礁石上立着灯塔。", calls),
    )

    assert len(results) == 1
    result = results[0]
    # 回调拿到的是原始字节与按扩展名推断的 MIME。
    assert calls == [(PNG, "image/png")]
    # 描述在前、OCR 文本在后。
    assert result.content.startswith("（图片内容：一张俯视的海图，礁石上立着灯塔。）")
    assert result.content.rstrip().endswith("北纬 42°")
    assert "灯塔" in result.content
    assert result.vision_described is True
    assert result.vision_failed is False


def test_vision_failure_keeps_content_and_adds_warning(tmp_path):
    entries, _uploads = _stage(tmp_path, [("玩家线索-剪报.png", PNG)], ['["player"]'])

    results = prepare_supplements(
        tmp_path,
        {"supplements": entries},
        ocr_provider=_Ocr("灯塔维护基金：43 美元"),
        vision=_vision_fail("平台拒绝了这个请求（HTTP 400）"),
    )

    assert len(results) == 1
    result = results[0]
    # 失败不改正文：OCR 结果原样保留，也不会多出「图片内容」段落。
    assert result.content == "灯塔维护基金：43 美元"
    assert "图片内容" not in result.content
    assert result.vision_failed is True
    assert result.vision_described is False
    assert any("未能识图" in message and "HTTP 400" in message for message in result.warnings)
    # 聚合 warning：导入报告里一眼看到「这次有图没看懂」。
    aggregated = supplement_vision_warnings(results)
    assert len(aggregated) == 1 and "1 张图片未能识图" in aggregated[0]


def test_vision_callback_exception_is_swallowed(tmp_path):
    entries, _uploads = _stage(tmp_path, [("KP地图.png", PNG)], ['["kp"]'])

    def explode(raw, mime=""):
        raise RuntimeError("视觉服务炸了")

    results = prepare_supplements(tmp_path, {"supplements": entries}, vision=explode)

    assert results[0].content == ""
    assert results[0].vision_failed is True
    assert any("视觉服务炸了" in message for message in supplement_warnings(results))


def test_both_kp_and_player_images_are_described_but_only_player_triggers(tmp_path):
    entries, _uploads = _stage(
        tmp_path,
        [("KP地图-灯塔.png", PNG), ("玩家线索-剪报.png", PNG)],
        ['["kp","player"]'],
    )
    seen: list[str] = []

    def describe(raw, mime=""):
        seen.append(mime)
        return {"ok": True, "text": "同一张海图。", "model": "vision-model", "reason": ""}

    results = prepare_supplements(tmp_path, {"supplements": entries}, vision=describe)

    # 两类图片都要描述：描述进剧本是为了让 KP 知道图里画的是什么。
    assert len(seen) == 2
    assert all("（图片内容：同一张海图。）" in item.content for item in results)
    # 触发器规则不变：只有玩家 side 出触发器，KP side 一张都不出。
    triggers = supplement_triggers(results)
    assert len(triggers) == 1
    assert triggers[0]["audience"] == "player"


# ---------------------------------------------------------------------------
# vision=off：一次都不调用视觉模型
# ---------------------------------------------------------------------------


def test_vision_off_never_calls_the_model(tmp_path):
    entries, _uploads = _stage(tmp_path, [("KP地图-灯塔.png", PNG)], ['["kp"]'])
    counter = {"calls": 0}

    def describe(raw, mime=""):
        counter["calls"] += 1
        return {"ok": True, "text": "不该被调用", "model": "vision-model", "reason": ""}

    callback = vision_callback_for({"VISION_DESCRIBER": describe}, {"vision": "off"})
    assert callback is None

    results = prepare_supplements(tmp_path, {"supplements": entries}, vision=callback)

    assert counter["calls"] == 0
    assert "图片内容" not in results[0].content
    # 没启用识图不算失败：报告里两个识图计数都是 0。
    fields = build_supplement_report_fields(results)
    assert fields["images_described"] == 0
    assert fields["images_vision_failed"] == 0


def test_vision_defaults_to_on():
    assert vision_enabled({}) is True
    assert vision_enabled({"vision": "on"}) is True
    assert vision_enabled({"vision": "off"}) is False
    assert vision_enabled({"vision": "OFF"}) is False
    assert vision_enabled(None) is True

    def describe(raw, mime=""):
        return {"ok": True, "text": "描述", "model": "vision-model", "reason": ""}

    # 默认开：没勾「不启用识图」时，注入的识图桩就是本次导入用的回调。
    assert vision_callback_for({"VISION_DESCRIBER": describe}, {}) is describe


def test_vision_on_describes_and_counts(tmp_path):
    entries, _uploads = _stage(tmp_path, [("KP地图-灯塔.png", PNG)], ['["kp"]'])
    counter = {"calls": 0}

    def describe(raw, mime=""):
        counter["calls"] += 1
        return {"ok": True, "text": "海图。", "model": "vision-model", "reason": ""}

    callback = vision_callback_for({"VISION_DESCRIBER": describe}, {"vision": "on"})
    results = prepare_supplements(tmp_path, {"supplements": entries}, vision=callback)

    assert counter["calls"] == 1
    assert build_supplement_report_fields(results)["images_described"] == 1


# ---------------------------------------------------------------------------
# 导入报告计数
# ---------------------------------------------------------------------------


def test_report_counts_described_and_failed_images(tmp_path):
    entries, _uploads = _stage(
        tmp_path,
        [("KP地图-灯塔.png", PNG), ("玩家线索-剪报.png", PNG), ("KP真相笔记.md", "真相：看守人是凶手。".encode("utf-8"))],
        ['["kp","player","kp"]'],
    )
    outcomes = [
        {"ok": True, "text": "海图。", "model": "vision-model", "reason": ""},
        {"ok": False, "text": "", "model": "", "reason": "平台不接受图片（HTTP 400）"},
    ]

    def describe(raw, mime=""):
        return outcomes.pop(0)

    results = prepare_supplements(tmp_path, {"supplements": entries}, vision=describe)
    fields = build_supplement_report_fields(results)

    assert fields["images_described"] == 1
    assert fields["images_vision_failed"] == 1
    # 文本材料不参与识图计数。
    assert fields["kp_modules"] == 2 and fields["player_handouts"] == 1
    warnings = supplement_vision_warnings(results)
    assert len(warnings) == 1 and "1 张图片未能识图" in warnings[0]


def test_vision_off_report_has_zero_vision_counts(tmp_path):
    entries, _uploads = _stage(tmp_path, [("KP地图-灯塔.png", PNG)], ['["kp"]'])
    results = prepare_supplements(tmp_path, {"supplements": entries}, vision=None)

    fields = build_supplement_report_fields(results)
    assert fields["images_described"] == 0
    assert fields["images_vision_failed"] == 0
    assert supplement_vision_warnings(results) == []


# ---------------------------------------------------------------------------
# 路由：开关落地到任务 metadata
# ---------------------------------------------------------------------------


class _Store:
    root = ""

    def __init__(self, root) -> None:
        self.root = str(root)
        self.captured: dict = {}

    def active_for_owner(self, owner_id):
        return None

    def create(self, owner_id=None, filename=None, metadata=None):
        # 路由在 create 之后继续往同一个 metadata 对象里补字段，这里必须存引用。
        self.captured["metadata"] = metadata if metadata is not None else {}
        return {"id": "job-vision", "script_id": 9, "owner_id": owner_id}

    def update(self, job_id, **kwargs):
        return {"id": job_id, **kwargs}

    def get(self, job_id):
        return {"id": job_id, "stage_meta": {}}


@pytest.mark.parametrize(
    ("form_value", "expected"),
    [(None, "on"), ("off", "off"), ("on", "on"), ("weird", "on")],
)
def test_import_route_records_vision_switch(monkeypatch, tmp_path, form_value, expected):
    store = _Store(tmp_path)
    app = Flask(__name__)
    app.secret_key = "test"
    app.config["SCENARIO_IMPORT_MAX_BYTES"] = 10 * 1024 * 1024
    app.extensions["scenario_import_store"] = store
    app.register_blueprint(scenario_imports_bp)
    monkeypatch.setattr("trpg_server.routes.scenario_imports.submit_import_job", lambda _app, job_id: None)

    data = {"file": (_io.BytesIO("第一章 灯塔".encode("utf-8")), "剧本.txt"), "mode": "direct"}
    if form_value is not None:
        data["vision"] = form_value

    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "tester"
            sess["role"] = "OWNER"
        response = client.post("/api/scripts/import", data=data, content_type="multipart/form-data")

    assert response.status_code in {200, 202}, response.get_data(as_text=True)
    # 默认开：没传字段也是 on；只有明确 off 才关。
    assert store.captured["metadata"]["vision"] == expected


def test_import_route_records_supplements_alongside_vision(monkeypatch, tmp_path):
    store = _Store(tmp_path)
    app = Flask(__name__)
    app.secret_key = "test"
    app.config["SCENARIO_IMPORT_MAX_BYTES"] = 10 * 1024 * 1024
    app.extensions["scenario_import_store"] = store
    app.register_blueprint(scenario_imports_bp)
    monkeypatch.setattr("trpg_server.routes.scenario_imports.submit_import_job", lambda _app, job_id: None)

    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "tester"
            sess["role"] = "OWNER"
        response = client.post(
            "/api/scripts/import",
            data={
                "file": (_io.BytesIO("第一章 灯塔".encode("utf-8")), "剧本.txt"),
                "mode": "direct",
                "supplements": [(_io.BytesIO(PNG), "KP地图-灯塔.png")],
                "supplement_roles": json.dumps(["kp"]),
                "vision": "off",
            },
            content_type="multipart/form-data",
        )

    assert response.status_code in {200, 202}, response.get_data(as_text=True)
    metadata = store.captured["metadata"]
    assert metadata["vision"] == "off"
    assert isinstance(metadata.get("supplements"), list) and len(metadata["supplements"]) == 1
