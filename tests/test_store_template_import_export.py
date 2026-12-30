"""店铺模板导入/导出：JSON 备份、跨数据目录迁移、本地上传图片与重复名保护。"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib import error, request

import pytest

from services.api import settings, storage
from services.api.size_chart_uploads import store_image_upload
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


def _upload(kind: str, file_name: str) -> tuple[dict, Path]:
    return store_image_upload(
        {
            "file_name": file_name,
            "content_type": "image/png",
            "content_base64": base64.b64encode(TINY_PNG).decode("ascii"),
        },
        storage_dir=settings.STORAGE_DIR,
        kind=kind,
    )


def _create_source_template() -> tuple[dict, dict]:
    fixed_info, _fixed_path = _upload("template_product_image", "fixed.png")
    chart_info, chart_path = _upload("size_chart", "chart.png")
    sku_info, sku_path = _upload("default_sku", "purewhite.png")
    template = storage.create_store_template(
        {
            "store_name": "PH A",
            "mabang_store_id": "store-import-1",
            "template_name": "Mens Tee",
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
            "keep_colors": ["White"],
            "append_colors": ["Yellow"],
            "exclude_colors": ["Black"],
            "zero_stock_colors": ["Brown"],
            "fixed_product_images": [{"asset_id": fixed_info["id"], "file_name": "fixed.png"}],
            "size_chart_asset_id": chart_info["id"],
            "size_chart_preview_url": chart_info["preview_url"],
            "default_size_chart_path": str(chart_path),
            "default_sku": {
                "enabled": True,
                "color_name": "PureWhite",
                "sku": "AL9999-PureWhite",
                "image_asset_id": sku_info["id"],
                "image_file_name": "purewhite.png",
                "image_preview_url": sku_info["preview_url"],
                "image_path": str(sku_path),
                "normal_price": 100,
                "sale_price": 60,
            },
        }
    )
    return template, {
        "fixed": fixed_info,
        "chart": chart_info,
        "sku": sku_info,
    }


def _switch_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    target = tmp_path / name
    monkeypatch.setattr(settings, "DATA_DIR", target)
    monkeypatch.setattr(settings, "STORAGE_DIR", target / "storage")
    monkeypatch.setattr(settings, "EXPORT_DIR", target / "exports")
    monkeypatch.setattr(settings, "STORE_FILE", target / "store.json")


def test_export_contains_template_config_and_uploaded_files() -> None:
    source, infos = _create_source_template()
    exported = storage.export_store_templates()
    assert exported["format"] == "ai-listing-store-templates"
    assert exported["format_version"] == 1
    assert exported["template_count"] == 1
    entry = exported["templates"][0]
    assert entry["source_template_id"] == source["id"]
    assert "id" not in entry["template"]
    assert entry["template"]["keep_colors"] == ["White"]
    assert entry["template"]["append_colors"] == ["Yellow"]
    assert entry["template"]["exclude_colors"] == ["Black"]
    assert entry["template"]["zero_stock_colors"] == ["Brown"]
    uploads = entry["uploads"]
    assert uploads["fixed_product_images"][0]["asset_id"] == infos["fixed"]["id"]
    assert base64.b64decode(uploads["fixed_product_images"][0]["content_base64"]) == TINY_PNG
    assert uploads["size_chart"]["asset_id"] == infos["chart"]["id"]
    assert uploads["default_sku"]["asset_id"] == infos["sku"]["id"]
    assert base64.b64decode(uploads["default_sku"]["content_base64"]) == TINY_PNG


def test_import_restores_template_and_local_uploads_in_new_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, infos = _create_source_template()
    exported = storage.export_store_templates()
    _switch_store(tmp_path, monkeypatch, "target-store")

    result = storage.import_store_templates({"data": exported, "account_id": ""})
    assert result["ok"] is True
    assert result["created_count"] == 1
    assert result["errors"] == []
    templates = storage.list_store_templates()
    assert len(templates) == 1
    imported = templates[0]
    assert imported["id"] != source["id"]
    assert imported["template_name"] == "Mens Tee"
    assert imported["keep_colors"] == ["White"]
    assert imported["append_colors"] == ["Yellow"]
    assert imported["exclude_colors"] == ["Black"]
    assert imported["zero_stock_colors"] == ["Brown"]
    assert len(imported["fixed_product_images"]) == 1
    fixed = imported["fixed_product_images"][0]
    assert fixed["asset_id"] != infos["fixed"]["id"]
    assert Path(fixed["file_path"]).is_file()
    assert str(settings.STORAGE_DIR) in fixed["file_path"]
    assert imported["size_chart_asset_id"] != infos["chart"]["id"]
    assert Path(imported["default_size_chart_path"]).is_file()
    assert Path(imported["default_size_chart_path"]).read_bytes() == TINY_PNG
    sku = imported["default_sku"]
    assert sku["image_asset_id"] != infos["sku"]["id"]
    assert Path(sku["image_path"]).is_file()
    assert Path(sku["image_path"]).read_bytes() == TINY_PNG
    # 目标机没有该店铺站点登记：导入时自动补登记。
    store_options = storage.load_store().get("mabang_store_options", [])
    assert any(
        item.get("mabang_store_id") == "store-import-1" and item.get("country") == "PH"
        for item in store_options
    )


def test_export_can_select_only_specified_templates() -> None:
    first, _infos = _create_source_template()
    second = storage.create_store_template(
        {
            "store_name": "PH B",
            "mabang_store_id": "store-import-2",
            "template_name": "Kids Tee",
            "platform": "shopee",
            "country": "PH",
            "product_line": "POD Kids T-Shirt",
            "normal_price": 90,
            "sale_price": 54,
            "sizes": ["S"],
            "stock": 10,
            "weight_kg": 0.2,
            "package_length_cm": 20,
            "package_width_cm": 15,
            "package_height_cm": 2,
            "listing_mode": "site",
        }
    )
    selected = storage.export_store_templates(template_ids=[second["id"]])
    assert selected["template_count"] == 1
    assert selected["templates"][0]["source_template_id"] == second["id"]
    assert selected["templates"][0]["template"]["template_name"] == "Kids Tee"
    both = storage.export_store_templates(template_ids=[first["id"], second["id"]])
    assert both["template_count"] == 2


def test_import_does_not_overwrite_same_name_template_and_suffixes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_source_template()
    exported = storage.export_store_templates()
    _switch_store(tmp_path, monkeypatch, "target-duplicates")
    first = storage.import_store_templates(exported)
    second = storage.import_store_templates(exported)
    assert first["created_count"] == 1
    assert second["created_count"] == 1
    names = sorted(item["template_name"] for item in storage.list_store_templates())
    assert names == ["Mens Tee", "Mens Tee（导入）"]
    ids = {item["id"] for item in storage.list_store_templates()}
    assert len(ids) == 2


def test_import_clears_stale_category_and_description_profile_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_source_template()
    exported = storage.export_store_templates()
    stale = json.loads(json.dumps(exported))
    template = stale["templates"][0]["template"]
    template["mabang_category_id"] = "100244"
    template["marketplace_category_path"] = "Men > Tops"
    template["category_profile_id"] = "missing-profile"
    template["category_profile_version_id"] = "missing-version"
    template["description_profile_version_id"] = "missing-description-version"
    _switch_store(tmp_path, monkeypatch, "target-stale-refs")
    result = storage.import_store_templates(stale)
    assert result["created_count"] == 1
    imported = storage.list_store_templates()[0]
    assert imported["category_profile_id"] == ""
    assert imported["category_profile_version_id"] == ""
    assert imported["description_profile_version_id"] == ""
    assert imported["status"] == "needs_mabang_import"
    assert imported["mabang_category_id"] == "100244"


def test_import_rejects_invalid_file_shape() -> None:
    with pytest.raises(ValueError, match="没有店铺模板"):
        storage.import_store_templates({"format": "ai-listing-store-templates", "templates": []})
    with pytest.raises(ValueError, match="格式不正确"):
        storage.import_store_templates({"format": "other", "templates": [{}]})


def _call(method: str, url: str, payload: dict | None = None):
    raw = None if payload is None else json.dumps(payload).encode("utf-8")
    req = request.Request(url, data=raw, method=method, headers={"Content-Type": "application/json"})
    try:
        with request.urlopen(req, timeout=10) as response:
            body = response.read()
            content_type = response.headers.get("Content-Type", "")
            disposition = response.headers.get("Content-Disposition", "")
            return response.status, body, content_type, disposition
    except error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers.get("Content-Type", ""), ""


def test_export_import_http_endpoints() -> None:
    _create_source_template()
    server, base_url = _start_api()
    try:
        status, body, content_type, disposition = _call("GET", f"{base_url}/api/store-templates/export")
        assert status == 200
        assert content_type.startswith("application/json")
        assert "attachment" in disposition and "ai-listing-store-templates-" in disposition
        exported = json.loads(body.decode("utf-8"))
        assert exported["template_count"] == 1

        status, body, _ct, _disp = _call(
            "POST",
            f"{base_url}/api/store-templates/import",
            {"data": exported, "account_id": ""},
        )
        assert status == 201
        result = json.loads(body.decode("utf-8"))
        assert result["created_count"] == 1
        assert result["errors"] == []
        names = sorted(item["template_name"] for item in storage.list_store_templates())
        assert names == ["Mens Tee", "Mens Tee（导入）"]

        status, body, _ct, _disp = _call(
            "POST",
            f"{base_url}/api/store-templates/import",
            {"data": {"format": "ai-listing-store-templates", "templates": []}},
        )
        assert status == 422
        assert "没有店铺模板" in json.loads(body.decode("utf-8"))["error"]
    finally:
        server.shutdown()
        server.server_close()


def test_store_template_import_export_ui_contract() -> None:
    root = Path(__file__).resolve().parents[1]
    html = (root / "apps" / "web" / "index.html").read_text(encoding="utf-8")
    script = (root / "apps" / "web" / "app.js").read_text(encoding="utf-8")
    assert 'id="import-store-templates-btn"' in html
    assert 'id="export-store-templates-btn"' in html
    assert 'id="store-template-import-file"' in html
    assert "导入店铺" in html and "导出店铺" in html
    assert 'id="store-template-export-dialog"' in html
    assert 'id="store-template-export-list"' in html
    assert 'id="confirm-store-template-export-btn"' in html
    assert 'id="store-template-import-dialog"' in html
    assert 'id="store-template-import-list"' in html
    assert 'id="confirm-store-template-import-btn"' in html
    assert "exportStoreTemplates" in script
    assert "openStoreTemplateExportDialog" in script
    assert "confirmStoreTemplateExport" in script
    assert "importStoreTemplatesFromFile" in script
    assert "confirmStoreTemplateImport" in script
    assert "data-store-template-export-id" in script
    assert "data-store-template-import-index" in script
    assert "/api/store-templates/export" in script
    assert "/api/store-templates/import" in script
    assert "store-template-import-export-select-v1" in html
