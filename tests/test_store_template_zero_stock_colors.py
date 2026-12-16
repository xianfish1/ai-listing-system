from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from services.api import settings, storage


@pytest.fixture(autouse=True)
def isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "STORAGE_DIR", tmp_path / "storage")
    monkeypatch.setattr(settings, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(settings, "STORE_FILE", tmp_path / "store.json")
    monkeypatch.setattr(settings, "AI_CREDENTIALS_MASTER_KEY", Fernet.generate_key().decode("ascii"))


def _base() -> dict:
    return {
        "id": "base-1",
        "group_id": "AL0477",
        "main_sku": "AL0477",
        "base_name": "Tee",
        "recognized_colors": ["Apricot", "Brown", "Purple"],
        "selected_sizes": ["S"],
        "product_images": [],
        "main_image": "",
    }


def _template(listing_mode: str) -> dict:
    return {
        "id": "template-1",
        "store_name": "PH A",
        "platform": "shopee",
        "country": "PH",
        "currency": "PHP",
        "template_name": "Source",
        "mabang_store_id": "store-a",
        "mabang_category_id": "category-1",
        "marketplace_category_path": "Men > Tops",
        "category_profile_id": "profile-1",
        "category_profile_version_id": "version-1",
        "attribute_values": {},
        "normal_price": 100,
        "sale_price": 60,
        "sizes": ["S"],
        "stock": 300,
        "weight_kg": 0.35,
        "package_length_cm": 25,
        "package_width_cm": 20,
        "package_height_cm": 2,
        "listing_mode": listing_mode,
        "warehouse_stock_defaults": {"TH": 300, "CN_GZ": 0, "PH": 0},
        "price_tiers": [],
        "zero_stock_colors": ["Brown", "Purple"],
    }


def _copy(listing_mode: str) -> dict:
    return {
        "id": "copy-1",
        "listing_mode": listing_mode,
        "price_tiers": [],
        "target_site_stores": [],
        "default_site_discount_percent": 40,
        "global_price_cny": 19.2,
    }


def test_normalize_zero_stock_colors_accepts_text_and_list() -> None:
    assert storage._normalize_zero_stock_colors("brown, 紫色 ,Brown") == ["Brown", "Purple"]
    assert storage._normalize_zero_stock_colors(["purple", "Purple", " Light Purple "]) == ["Purple", "LightPurple"]
    assert storage._normalize_zero_stock_colors("") == []
    assert storage._normalize_zero_stock_colors(None) == []


def test_template_payload_normalizes_zero_stock_colors() -> None:
    template = _template("site")
    # 空库里没有已发布类目方案版本，先清空绑定，只验证清零颜色归一化。
    template["category_profile_version_id"] = ""
    template["zero_stock_colors"] = "brown,紫色,Brown"
    normalized = storage._normalize_store_template_payload(template, now="2026-01-01T00:00:00Z")
    assert normalized["zero_stock_colors"] == ["Brown", "Purple"]


def test_store_listing_copy_keeps_zero_stock_colors_snapshot() -> None:
    copy = storage._build_store_listing_copy(_base(), _template("site"), "2026-01-01T00:00:00Z", {})
    assert copy["zero_stock_colors"] == ["Brown", "Purple"]


@pytest.mark.parametrize("listing_mode", ["site", "cnsc_global", "cnsc_3pf"])
def test_generated_skus_zero_the_selected_colors_every_size(listing_mode: str) -> None:
    template = _template(listing_mode)
    rows = storage._generate_listing_skus(_base(), template, _copy(listing_mode))
    by_color: dict[str, list[dict]] = {}
    for row in rows:
        by_color.setdefault(row["color_code"], []).append(row)
    assert set(by_color) == {"Apricot", "Brown", "Purple"}
    for color in ("Brown", "Purple"):
        for row in by_color[color]:
            assert row["stock"] == 0
            assert row["warehouse_stocks"] == {"TH": 0, "CN_GZ": 0, "PH": 0}
    for row in by_color["Apricot"]:
        assert row["stock"] == 300
        assert row["warehouse_stocks"] == {"TH": 300, "CN_GZ": 0, "PH": 0}


def test_generated_skus_ignore_unknown_zero_stock_colors() -> None:
    template = _template("cnsc_global")
    template["zero_stock_colors"] = ["Green"]
    rows = storage._generate_listing_skus(_base(), template, _copy("cnsc_global"))
    assert all(row["stock"] == 300 for row in rows)
    assert all(row["warehouse_stocks"]["TH"] == 300 for row in rows)
