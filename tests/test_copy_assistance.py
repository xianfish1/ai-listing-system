"""复制到店铺模板的 AI 辅助：追加颜色图片识别 + 泰国站标题翻译。"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace
from urllib import error, request

import pytest
from cryptography.fernet import Fernet

from services.api import copy_assistance, settings, storage
from tests.test_api_boundaries import _start_api

TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000d49444154789c63f80fff00000101010045fdf6d40000000049454e"
    "44ae426082"
)
THAI_TITLE = "เสื้อยืดผ้าฝ้ายคอตตอนสำหรับเด็ก"


@pytest.fixture(autouse=True)
def isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "STORAGE_DIR", tmp_path / "storage")
    monkeypatch.setattr(settings, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(settings, "STORE_FILE", tmp_path / "store.json")
    monkeypatch.setattr(settings, "AI_CREDENTIALS_MASTER_KEY", Fernet.generate_key().decode("ascii"))


class _FakeGateway:
    def __init__(
        self,
        *,
        color_matches: list[dict] | None = None,
        thai_title: str = THAI_TITLE,
        translation_replies: list[str] | None = None,
        fail_colors: bool = False,
        empty_translation_attempts: int = 0,
        empty_color_attempts: int = 0,
    ) -> None:
        self.color_matches = color_matches or []
        self.thai_title = thai_title
        self.translation_replies = list(translation_replies or [])
        self.fail_colors = fail_colors
        self.empty_translation_attempts = empty_translation_attempts
        self.empty_color_attempts = empty_color_attempts
        self.requests: list = []
        self.translation_calls = 0

    def generate(self, connection, request_obj):
        self.requests.append(request_obj)
        if "product color auditor" in request_obj.system:
            if self.empty_color_attempts > 0:
                self.empty_color_attempts -= 1
                raise RuntimeError("AI 服务没有返回文本内容")
            if self.fail_colors:
                raise RuntimeError("color boom")
            return SimpleNamespace(
                text=json.dumps({"matches": self.color_matches}, ensure_ascii=False),
                model_id="fake",
            )
        if "Shopee Thailand listing editor" in request_obj.system:
            self.translation_calls += 1
            if self.empty_translation_attempts > 0:
                self.empty_translation_attempts -= 1
                raise RuntimeError("AI 服务没有返回文本内容")
            reply = self.translation_replies.pop(0) if self.translation_replies else self.thai_title
            return SimpleNamespace(text=json.dumps({"title": reply}, ensure_ascii=False), model_id="fake")
        raise AssertionError(f"unexpected prompt: {request_obj.system[:80]}")


def _use_ai(monkeypatch: pytest.MonkeyPatch, gateway: _FakeGateway | None, *, connection: bool = True) -> None:
    if connection:
        monkeypatch.setattr(
            storage,
            "get_default_ai_model_connection_private",
            lambda: {"id": "conn-fake", "protocol": "anthropic_messages", "model_id": "fake"},
        )
    else:
        monkeypatch.setattr(storage, "get_default_ai_model_connection_private", lambda: None)
    monkeypatch.setattr(copy_assistance, "build_default_gateway", lambda: gateway)


def _make_base(tmp_path: Path) -> dict:
    folder = tmp_path / "AL1001"
    folder.mkdir()
    (folder / "main.png").write_bytes(TINY_PNG)
    (folder / "White.png").write_bytes(TINY_PNG)
    base = storage.create_base_product_from_folder(
        {"root_path": str(folder), "category": "POD Mens T-Shirt"}
    )
    return storage.update_base_product(
        base["id"],
        {
            "listing_title": "Kids Cotton T-Shirt",
            "recognized_colors": ["White"],
            "variant_image_map": {"White": "White.png"},
        },
    )


def _upload_extra(base_id: str, file_name: str = "IMG_yellow.png") -> dict:
    return storage.add_base_product_product_image(
        base_id,
        {
            "file_name": file_name,
            "content_type": "image/png",
            "content_base64": base64.b64encode(TINY_PNG).decode("ascii"),
        },
    )


def _make_template(**overrides) -> dict:
    payload = {
        "store_name": "PH A",
        "template_name": "Tee",
        "platform": "shopee",
        "country": "PH",
        "product_line": "POD Mens T-Shirt",
        "normal_price": 100,
        "sale_price": 60,
        "sizes": ["S"],
        "stock": 20,
        "weight_kg": 0.3,
        "package_length_cm": 25,
        "package_width_cm": 20,
        "package_height_cm": 2,
        "listing_mode": "site",
    }
    payload.update(overrides)
    return storage.create_store_template(payload)


def _call(method: str, url: str, payload: dict | None = None):
    raw = None if payload is None else json.dumps(payload).encode()
    req = request.Request(url, data=raw, method=method, headers={"Content-Type": "application/json"})
    try:
        with request.urlopen(req, timeout=15) as response:
            return response.status, json.loads(response.read().decode())
    except error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def test_uploaded_product_image_is_ai_recognized_as_append_color_at_copy_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _make_base(tmp_path)
    uploaded = _upload_extra(base["id"])
    asset = uploaded["asset"]
    template = _make_template(append_colors=["Yellow"])
    gateway = _FakeGateway(color_matches=[{"index": 1, "color": "Yellow", "confidence": "high"}])
    _use_ai(monkeypatch, gateway)

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    entry = prepared[(base["id"], template["id"])]
    assert entry["append_color_images"]["Yellow"] == {
        "file_name": asset["file_name"],
        "path": asset["file_path"],
    }
    result = storage.copy_base_product_to_store_templates(
        base["id"], [template["id"]], prepared=prepared
    )
    copy = result["created"][0]
    assert copy["recognized_colors"] == ["White", "Yellow"]
    assert copy["variant_image_map"]["Yellow"] == asset["file_name"]
    assert copy["variant_image_paths"]["Yellow"] == asset["file_path"]
    assert copy["append_color_missing_images"] == []
    assert copy["append_color_recognition_error"] == ""

    # 基础商品记录不被改写。
    base_after = storage.get_item("base_products", base["id"])
    assert base_after["recognized_colors"] == ["White"]
    assert "Yellow" not in base_after["variant_image_map"]

    skus = storage.list_listing_skus(copy["id"])
    yellow_sku = next(row for row in skus if row["color_code"] == "Yellow")
    assert yellow_sku["variant_image"] == asset["file_name"]
    prices = storage.list_listing_prices(copy["id"])
    assets = storage.assets_for_base_product(base_after)
    inputs = storage._build_browser_inputs(copy, skus, prices, assets)
    assert inputs["variant_image_paths"]["Yellow"] == asset["file_path"]

    color_requests = [req for req in gateway.requests if "product color auditor" in req.system]
    assert len(color_requests) == 1
    # 只发未绑定原色的追加候选图（主图与已绑定 White 图不发）。
    assert len(color_requests[0].images) == 1


def test_append_color_without_ai_connection_creates_copy_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _make_base(tmp_path)
    template = _make_template(append_colors=["Yellow"])
    _use_ai(monkeypatch, _FakeGateway(), connection=False)

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    entry = prepared[(base["id"], template["id"])]
    assert entry["append_color_recognition_error"] == "没有默认 AI 模型连接"
    result = storage.copy_base_product_to_store_templates(
        base["id"], [template["id"]], prepared=prepared
    )
    copy = result["created"][0]
    assert copy["recognized_colors"] == ["White", "Yellow"]
    assert copy["append_color_missing_images"] == ["Yellow"]
    assert "没有默认 AI 模型连接" in copy["append_color_recognition_error"]


def test_append_color_ai_failure_does_not_block_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _make_base(tmp_path)
    _upload_extra(base["id"])
    template = _make_template(append_colors=["Yellow"])
    _use_ai(monkeypatch, _FakeGateway(fail_colors=True))

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    result = storage.copy_base_product_to_store_templates(
        base["id"], [template["id"]], prepared=prepared
    )
    copy = result["created"][0]
    assert copy["append_color_missing_images"] == ["Yellow"]
    assert copy["append_color_recognition_error"] == "color boom"
    assert copy["listing_title"] == "Kids Cotton T-Shirt"


def test_append_color_already_on_base_skips_ai(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = _make_base(tmp_path)
    template = _make_template(append_colors=["White"])
    gateway = _FakeGateway()
    _use_ai(monkeypatch, gateway)

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    assert prepared == {}
    result = storage.copy_base_product_to_store_templates(
        base["id"], [template["id"]], prepared=prepared
    )
    copy = result["created"][0]
    assert copy["recognized_colors"] == ["White"]
    assert copy["variant_image_map"] == {"White": "White.png"}
    assert copy["append_color_missing_images"] == []
    assert gateway.requests == []


def test_excluded_append_color_is_not_recognized_or_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _make_base(tmp_path)
    _upload_extra(base["id"])
    template = _make_template(append_colors=["Yellow"], exclude_colors=["Yellow"])
    gateway = _FakeGateway()
    _use_ai(monkeypatch, gateway)

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    assert prepared == {}
    result = storage.copy_base_product_to_store_templates(
        base["id"], [template["id"]], prepared=prepared
    )
    copy = result["created"][0]
    assert copy["recognized_colors"] == ["White"]
    assert copy["append_colors"] == ["Yellow"]
    assert copy["exclude_colors"] == ["Yellow"]
    assert copy["append_color_missing_images"] == []
    assert gateway.requests == []


def test_thai_template_translates_title_synchronously(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = _make_base(tmp_path)
    template = _make_template(country="TH")
    gateway = _FakeGateway(thai_title=THAI_TITLE)
    _use_ai(monkeypatch, gateway)

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    entry = prepared[(base["id"], template["id"])]
    assert entry["title_language"] == "th"
    assert entry["title_translation_status"] == "translated"
    result = storage.copy_base_product_to_store_templates(
        base["id"], [template["id"]], prepared=prepared
    )
    copy = result["created"][0]
    assert copy["listing_title"] == THAI_TITLE
    assert copy["original_title"] == "Kids Cotton T-Shirt"
    assert copy["title_language"] == "th"
    assert copy["title_translation_status"] == "translated"
    assert copy["title_translation_error"] == ""
    assert gateway.translation_calls == 1


def test_translation_uses_reasoning_safe_tokens_and_retries_empty_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _make_base(tmp_path)
    template = _make_template(country="TH")
    gateway = _FakeGateway(thai_title=THAI_TITLE, empty_translation_attempts=1)
    _use_ai(monkeypatch, gateway)

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    entry = prepared[(base["id"], template["id"])]
    assert entry["title_translation_status"] == "translated"
    assert entry["translated_title"] == THAI_TITLE
    translation_requests = [
        req for req in gateway.requests if "Shopee Thailand listing editor" in req.system
    ]
    assert len(translation_requests) == 2
    assert all(req.max_tokens >= 4096 for req in translation_requests)
    assert "上一次没有返回文本内容" in translation_requests[1].user


def test_color_recognition_uses_reasoning_safe_tokens_and_retries_empty_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _make_base(tmp_path)
    _upload_extra(base["id"])
    template = _make_template(append_colors=["Yellow"])
    gateway = _FakeGateway(
        color_matches=[{"index": 1, "color": "Yellow", "confidence": "high"}],
        empty_color_attempts=1,
    )
    _use_ai(monkeypatch, gateway)

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    entry = prepared[(base["id"], template["id"])]
    assert entry["append_color_images"]["Yellow"]["file_name"] == "IMG_yellow.png"
    assert entry["append_color_recognition_error"] == ""
    color_requests = [req for req in gateway.requests if "product color auditor" in req.system]
    assert len(color_requests) == 2
    assert all(req.max_tokens >= 8192 for req in color_requests)


def test_non_thai_template_does_not_call_ai(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = _make_base(tmp_path)
    template = _make_template(country="PH")
    gateway = _FakeGateway()
    _use_ai(monkeypatch, gateway)

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    assert prepared == {}
    result = storage.copy_base_product_to_store_templates(
        base["id"], [template["id"]], prepared=prepared
    )
    copy = result["created"][0]
    assert copy["listing_title"] == "Kids Cotton T-Shirt"
    assert copy["title_translation_status"] == ""
    assert gateway.requests == []


def test_already_thai_title_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = _make_base(tmp_path)
    storage.update_base_product(base["id"], {"listing_title": "เสื้อยืดผ้าฝ้ายเดิม"})
    template = _make_template(country="TH")
    gateway = _FakeGateway()
    _use_ai(monkeypatch, gateway)

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    entry = prepared[(base["id"], template["id"])]
    assert entry["title_translation_status"] == "skipped_already_thai"
    result = storage.copy_base_product_to_store_templates(
        base["id"], [template["id"]], prepared=prepared
    )
    copy = result["created"][0]
    assert copy["listing_title"] == "เสื้อยืดผ้าฝ้ายเดิม"
    assert copy["title_translation_status"] == "skipped_already_thai"
    assert gateway.requests == []


def test_title_translation_retries_when_ai_title_too_long(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _make_base(tmp_path)
    template = _make_template(country="TH")
    gateway = _FakeGateway(translation_replies=["ก" * 125, THAI_TITLE])
    _use_ai(monkeypatch, gateway)

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    entry = prepared[(base["id"], template["id"])]
    assert entry["translated_title"] == THAI_TITLE
    assert entry["title_translation_status"] == "translated"
    translation_requests = [req for req in gateway.requests if "Shopee Thailand listing editor" in req.system]
    assert len(translation_requests) == 2
    assert "Previous attempt was invalid" in translation_requests[1].user


def test_title_translation_failure_keeps_original_and_manual_edit_clears_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _make_base(tmp_path)
    template = _make_template(country="TH")
    _use_ai(monkeypatch, _FakeGateway(), connection=False)

    prepared = copy_assistance.prepare_copy_assistance([base["id"]], [template["id"]])
    result = storage.copy_base_product_to_store_templates(
        base["id"], [template["id"]], prepared=prepared
    )
    copy = result["created"][0]
    assert copy["listing_title"] == "Kids Cotton T-Shirt"
    assert copy["title_translation_status"] == "failed"
    assert copy["title_translation_error"] == "没有默认 AI 模型连接"

    updated = storage.update_store_listing_copy(copy["id"], {"title": "เสื้อยืดใหม่"})
    assert updated["listing_title"] == "เสื้อยืดใหม่"
    assert updated["title_translation_status"] == ""
    assert updated["title_translation_error"] == ""


def test_from_base_http_route_returns_ai_assistance_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _make_base(tmp_path)
    _upload_extra(base["id"])
    template = _make_template(country="TH", append_colors=["Yellow"])
    gateway = _FakeGateway(
        color_matches=[{"index": 1, "color": "Yellow", "confidence": "high"}],
        thai_title=THAI_TITLE,
    )
    _use_ai(monkeypatch, gateway)
    server, base_url = _start_api()
    try:
        status, data = _call(
            "POST",
            f"{base_url}/api/store-listing-copies/from-base",
            {"base_product_id": base["id"], "template_ids": [template["id"]]},
        )
    finally:
        server.shutdown()
        server.server_close()
    assert status == 201
    copy = data["created"][0]
    assert copy["listing_title"] == THAI_TITLE
    assert copy["title_translation_status"] == "translated"
    assert copy["variant_image_map"]["Yellow"] == "IMG_yellow.png"
    assert copy["append_color_missing_images"] == []
