"""检查店铺刊登副本：颜色图编辑/追加（副本级，不改基础商品）。"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib import request

import pytest

from services.api import settings, storage
from services.api.size_chart_uploads import save_image_upload
from tests.test_api_boundaries import _start_api

TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000d49444154789c63f80fff00000101010045fdf6d40000000049454e"
    "44ae426082"
)


@pytest.fixture(autouse=True)
def isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "STORAGE_DIR", tmp_path / "storage")
    monkeypatch.setattr(settings, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(settings, "STORE_FILE", tmp_path / "store.json")


def _setup(tmp_path: Path, template_overrides: dict | None = None) -> tuple[dict, dict, dict]:
    folder = tmp_path / "AL2001"
    folder.mkdir()
    for name in ("main.png", "White.png", "Black.png"):
        (folder / name).write_bytes(TINY_PNG)
    base = storage.create_base_product_from_folder(
        {"root_path": str(folder), "category": "POD Mens T-Shirt"}
    )
    base = storage.update_base_product(
        base["id"],
        {
            "listing_title": "Kids Cotton T-Shirt",
            "recognized_colors": ["White", "Black"],
            "variant_image_map": {"White": "White.png", "Black": "Black.png"},
        },
    )
    payload = {
        "store_name": "PH A",
        "template_name": "Tee",
        "platform": "shopee",
        "country": "PH",
        "product_line": "POD Mens T-Shirt",
        "normal_price": 100,
        "sale_price": 60,
        "sizes": ["S", "M"],
        "stock": 20,
        "weight_kg": 0.3,
        "package_length_cm": 25,
        "package_width_cm": 20,
        "package_height_cm": 2,
        "listing_mode": "site",
    }
    payload.update(template_overrides or {})
    template = storage.create_store_template(payload)
    result = storage.copy_base_product_to_store_templates(base["id"], [template["id"]], prepared={})
    copy = result["created"][0]
    return base, template, copy


def _upload_color_image() -> dict:
    return save_image_upload(
        {
            "file_name": "yellow.png",
            "content_type": "image/png",
            "content_base64": base64.b64encode(TINY_PNG).decode("ascii"),
        },
        storage_dir=settings.STORAGE_DIR,
        kind="copy_color_image",
    )


def _call(method: str, url: str, payload: dict | None = None):
    raw = None if payload is None else json.dumps(payload).encode()
    req = request.Request(url, data=raw, method=method, headers={"Content-Type": "application/json"})
    with request.urlopen(req, timeout=10) as response:
        content = response.read()
        content_type = response.headers.get("Content-Type", "")
        return response.status, content, content_type


def test_edit_existing_color_image_only_changes_copy(tmp_path: Path) -> None:
    base, _template, copy = _setup(tmp_path)
    detail = storage.update_store_listing_copy(
        copy["id"],
        {
            "recognized_colors": ["White", "Black"],
            "variant_image_map": {"White": "Black.png", "Black": "Black.png"},
            "variant_image_uploads": {},
        },
    )
    assert detail["recognized_colors"] == ["White", "Black"]
    assert detail["variant_image_map"] == {"White": "Black.png", "Black": "Black.png"}
    white_skus = [sku for sku in detail["skus"] if sku["color_code"] == "White"]
    assert white_skus and all(sku["variant_image"] == "Black.png" for sku in white_skus)
    # 基础商品不被改写。
    base_after = storage.get_item("base_products", base["id"])
    assert base_after["variant_image_map"]["White"] == "White.png"


def test_append_color_with_uploaded_image_preserves_existing_skus_and_adds_rows(tmp_path: Path) -> None:
    _base, _template, copy = _setup(tmp_path)
    white_sku = next(sku for sku in storage.list_listing_skus(copy["id"]) if sku["color_code"] == "White")
    storage.update_store_listing_copy(
        copy["id"],
        {
            "skus": [{"id": white_sku["id"], "stock": 7}],
            "recognized_colors": ["White", "Black"],
            "variant_image_map": {"White": "White.png", "Black": "Black.png"},
            "variant_image_uploads": {},
        },
    )
    before_skus = storage.list_listing_skus(copy["id"])
    before_prices = storage.list_listing_prices(copy["id"])
    upload = _upload_color_image()
    detail = storage.update_store_listing_copy(
        copy["id"],
        {
            "recognized_colors": ["White", "Black", "Yellow"],
            "variant_image_map": {"White": "White.png", "Black": "Black.png", "Yellow": "yellow.png"},
            "variant_image_uploads": {"Yellow": upload["id"]},
        },
    )
    assert detail["recognized_colors"] == ["White", "Black", "Yellow"]
    assert detail["variant_image_map"]["Yellow"] == "yellow.png"
    assert detail["variant_image_upload_ids"]["Yellow"] == upload["id"]
    assert Path(detail["variant_image_paths"]["Yellow"]).is_file()
    assert "/copy-color-images/" in detail["variant_image_paths"]["Yellow"].replace("\\", "/")

    yellow_skus = [sku for sku in detail["skus"] if sku["color_code"] == "Yellow"]
    assert len(yellow_skus) == 2
    assert {sku["size"] for sku in yellow_skus} == {"S", "M"}
    assert all(sku["variant_image"] == "yellow.png" for sku in yellow_skus)
    assert len(detail["skus"]) == len(before_skus) + 2
    assert len(detail["prices"]) == len(before_prices) + 2
    # 已有 SKU 的手工库存保留。
    white_after = next(sku for sku in detail["skus"] if sku["id"] == white_sku["id"])
    assert white_after["stock"] == 7

    base_after = storage.get_item("base_products", _base["id"])
    inputs = storage._build_browser_inputs(
        detail,
        detail["skus"],
        detail["prices"],
        storage.assets_for_base_product(base_after),
    )
    assert inputs["variant_image_paths"]["Yellow"] == detail["variant_image_paths"]["Yellow"]


def test_append_color_without_image_does_not_create_color_and_existing_removal_rejected(tmp_path: Path) -> None:
    _base, _template, copy = _setup(tmp_path)
    with pytest.raises(ValueError, match="暂不支持删除已有颜色"):
        storage.update_store_listing_copy(
            copy["id"],
            {
                "recognized_colors": ["White"],
                "variant_image_map": {"White": "White.png"},
                "variant_image_uploads": {},
            },
        )


def test_manual_color_image_clears_append_color_missing_warning(tmp_path: Path) -> None:
    _base, _template, copy = _setup(tmp_path, {"append_colors": ["Yellow"]})
    detail = storage.get_store_listing_copy_detail(copy["id"])
    assert detail["append_color_missing_images"] == ["Yellow"]
    upload = _upload_color_image()
    detail = storage.update_store_listing_copy(
        copy["id"],
        {
            "recognized_colors": ["White", "Black", "Yellow"],
            "variant_image_map": {"White": "White.png", "Black": "Black.png", "Yellow": "yellow.png"},
            "variant_image_uploads": {"Yellow": upload["id"]},
        },
    )
    assert detail["append_color_missing_images"] == []
    assert detail["append_color_recognition_error"] == ""


def test_copy_color_image_upload_endpoint_and_preview_route(tmp_path: Path) -> None:
    server, base_url = _start_api()
    try:
        status, raw, _content_type = _call(
            "POST",
            f"{base_url}/api/uploads/copy-color-image",
            {
                "file_name": "yellow.png",
                "content_type": "image/png",
                "content_base64": base64.b64encode(TINY_PNG).decode("ascii"),
            },
        )
        assert status == 201
        info = json.loads(raw.decode("utf-8"))
        assert info["file_name"] == "yellow.png"
        assert info["preview_url"].startswith("/api/uploads/copy-color-image/")
        status, content, content_type = _call("GET", f"{base_url}{info['preview_url']}")
        assert status == 200
        assert content_type.startswith("image/")
        assert content == TINY_PNG
    finally:
        server.shutdown()
        server.server_close()


def test_copy_color_image_ui_contract() -> None:
    root = Path(__file__).resolve().parents[1]
    html = (root / "apps" / "web" / "index.html").read_text(encoding="utf-8")
    script = (root / "apps" / "web" / "app.js").read_text(encoding="utf-8")
    styles = (root / "apps" / "web" / "styles.css").read_text(encoding="utf-8")
    assert 'id="listing-copy-color-images-section"' in html
    assert 'id="listing-copy-color-image-map"' in html
    assert 'id="listing-copy-add-color-input"' in html
    assert 'id="listing-copy-add-color-btn"' in html
    assert "renderListingCopyColorImages" in script
    assert "addListingCopyColor" in script
    assert "uploadListingCopyColorImage" in script
    assert 'api("/api/uploads/copy-color-image"' in script
    assert "recognized_colors: [...(state.editingListingCopyColors" in script
    assert "variant_image_map: { ...(state.editingListingCopyVariantMap" in script
    assert "variant_image_uploads" in script
    assert ".listing-copy-color-row" in styles
    assert "listing-copy-color-images-section" in html
