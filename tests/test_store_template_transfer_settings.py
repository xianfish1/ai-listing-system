"""店铺模板「搬运设置」：保留颜色 / 追加颜色与前端契约。"""
from __future__ import annotations

from pathlib import Path

import pytest

from services.api import settings, storage


@pytest.fixture(autouse=True)
def isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "STORAGE_DIR", tmp_path / "storage")
    monkeypatch.setattr(settings, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(settings, "STORE_FILE", tmp_path / "store.json")


def _base() -> dict:
    return {
        "id": "base-1",
        "group_id": "AL0477",
        "main_sku": "AL0477",
        "base_name": "Tee",
        "listing_title": "Kids Cotton T-Shirt",
        "recognized_colors": ["White", "Black", "Blue"],
        "variant_image_map": {"White": "White.jpg", "Black": "Black.jpg", "Blue": "Blue.jpg"},
        "selected_sizes": ["S"],
        "product_images": ["main.jpg"],
        "main_image": "main.jpg",
        "price_tiers": [],
    }


def _template_payload(**overrides) -> dict:
    payload = {
        "store_name": "TH A",
        "template_name": "Tee",
        "platform": "shopee",
        "country": "TH",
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
    return payload


def _template(**overrides) -> dict:
    payload = _template_payload(**overrides)
    payload.setdefault("id", "template-1")
    payload.setdefault("keep_colors", [])
    payload.setdefault("append_colors", [])
    payload.setdefault("exclude_colors", [])
    payload.setdefault("zero_stock_colors", [])
    payload.setdefault("warehouse_stock_defaults", {"TH": 0, "CN_GZ": 0, "PH": 0})
    return payload


def test_resolve_template_colors_keep_blank_keeps_all_and_filters_when_filled() -> None:
    base = _base()
    assert storage._resolve_template_colors(base, _template()) == ["White", "Black", "Blue"]

    # 保留颜色按基础商品原顺序保留匹配颜色（支持中英文同色）。
    kept = storage._resolve_template_colors(base, _template(keep_colors=["黑色", "white"]))
    assert kept == ["White", "Black"]

    # 保留颜色过滤后再追加重合颜色会被匹配键去重；新颜色按追加顺序排后面。
    final = storage._resolve_template_colors(
        base, _template(keep_colors=["white"], append_colors=["Black", "黄色", "White"])
    )
    assert final == ["White", "Black", "黄色"]

    # 排除颜色最后生效且优先级最高（支持中英文同色、可排除追加颜色）。
    excluded = storage._resolve_template_colors(
        base,
        _template(
            keep_colors=["White", "Black"],
            append_colors=["Yellow", "Blue"],
            exclude_colors=["black", "黄色"],
        ),
    )
    assert excluded == ["White", "Blue"]

    # 保留留空（全部原色）+ 排除 + 追加：排除先/后结果一致（排除优先）。
    excluded_all = storage._resolve_template_colors(
        base, _template(append_colors=["Pink"], exclude_colors=["White"])
    )
    assert excluded_all == ["Black", "Blue", "Pink"]


def test_template_payload_roundtrip_list_update_duplicate_and_save_as() -> None:
    template = storage.create_store_template(
        _template_payload(
            keep_colors="white, Black, WHITE",
            append_colors="黄色，Orange，yellow",
            exclude_colors="Black，黄色，yellow",
        )
    )
    assert template["keep_colors"] == ["White", "Black"]
    assert template["append_colors"] == ["黄色", "Orange"]
    assert template["exclude_colors"] == ["Black", "黄色"]

    listed = next(item for item in storage.list_store_templates() if item["id"] == template["id"])
    assert listed["keep_colors"] == ["White", "Black"]
    assert listed["append_colors"] == ["黄色", "Orange"]
    assert listed["exclude_colors"] == ["Black", "黄色"]

    # 只改追加颜色时保留/排除颜色不能被抹掉。
    updated = storage.update_store_template(template["id"], {"append_colors": ["Yellow", "Blue"]})
    assert updated["keep_colors"] == ["White", "Black"]
    assert updated["append_colors"] == ["Yellow", "Blue"]
    assert updated["exclude_colors"] == ["Black", "黄色"]

    duplicated = storage.duplicate_store_template(template["id"], {"template_name": "Tee copy"})
    assert duplicated["keep_colors"] == ["White", "Black"]
    assert duplicated["append_colors"] == ["Yellow", "Blue"]
    assert duplicated["exclude_colors"] == ["Black", "黄色"]

    saved_as = storage._copy_store_template_payload(
        updated,
        target_store={"mabang_store_id": "store-2", "store_name": "TH B", "country": "TH", "platform": "shopee"},
        template_name="Saved as",
        same_site=True,
        now="2026-12-29T00:00:00Z",
    )
    assert saved_as["keep_colors"] == ["White", "Black"]
    assert saved_as["append_colors"] == ["Yellow", "Blue"]
    assert saved_as["exclude_colors"] == ["Black", "黄色"]


def test_copy_snapshots_transfer_settings_and_filters_color_price_tiers() -> None:
    template = _template(
        keep_colors=["White"],
        append_colors=["Yellow"],
        price_tiers=[
            {"id": "white-tier", "colors": ["White"], "global_price_cny": 12},
            {"id": "black-tier", "colors": ["Black"], "global_price_cny": 12},
            {"id": "uniform-tier", "colors": [], "global_price_cny": 15},
        ],
    )
    copy = storage._build_store_listing_copy(_base(), template, "2026-12-29T00:00:00Z", {})
    assert copy["recognized_colors"] == ["White", "Yellow"]
    assert copy["variant_image_map"] == {"White": "White.jpg"}
    assert copy["keep_colors"] == ["White"]
    assert copy["append_colors"] == ["Yellow"]
    assert copy["exclude_colors"] == []
    assert [tier["id"] for tier in copy["price_tiers"]] == ["white-tier", "uniform-tier"]
    assert copy["append_color_missing_images"] == ["Yellow"]

    rows = storage._generate_listing_skus(_base(), template, copy)
    assert {row["color_code"] for row in rows} == {"White", "Yellow"}


def test_append_chinese_color_reuses_base_english_color_image() -> None:
    template = _template(keep_colors=["White"], append_colors=["黑色"])
    copy = storage._build_store_listing_copy(_base(), template, "2026-12-29T00:00:00Z", {})
    assert copy["recognized_colors"] == ["White", "黑色"]
    assert copy["variant_image_map"] == {"White": "White.jpg", "黑色": "Black.jpg"}
    assert copy["append_color_missing_images"] == []


def test_excluded_or_filtered_colors_are_removed_from_copy_product_images_and_main_image() -> None:
    base = _base()
    base["product_images"] = ["main.jpg", "White.jpg", "Black.jpg", "Blue.jpg"]
    base["main_image"] = "main.jpg"
    template = _template(exclude_colors=["Black"])
    copy = storage._build_store_listing_copy(base, template, "2026-12-29T00:00:00Z", {})
    assert copy["product_images"] == ["main.jpg", "White.jpg", "Blue.jpg"]
    assert copy["main_image"] == "main.jpg"

    # 主图本身就是被排除颜色的颜色图：主图自动换成第一张剩余商品图。
    base_main_is_color = _base()
    base_main_is_color["product_images"] = ["Black.jpg", "White.jpg", "Blue.jpg"]
    base_main_is_color["main_image"] = "Black.jpg"
    copy_main = storage._build_store_listing_copy(
        base_main_is_color, template, "2026-12-29T00:00:00Z", {}
    )
    assert copy_main["product_images"] == ["White.jpg", "Blue.jpg"]
    assert copy_main["main_image"] == "White.jpg"

    # 保留颜色过滤掉的颜色，其颜色图同样不再出现在副本商品图里。
    keep_white = storage._build_store_listing_copy(
        base, _template(keep_colors=["White"]), "2026-12-29T00:00:00Z", {}
    )
    assert keep_white["recognized_colors"] == ["White"]
    assert keep_white["product_images"] == ["main.jpg", "White.jpg"]

    # 排除后被追加颜色重新加回来的颜色图保留。
    re_added = storage._build_store_listing_copy(
        base,
        _template(keep_colors=["White"], append_colors=["黑色"]),
        "2026-12-29T00:00:00Z",
        {},
    )
    assert re_added["recognized_colors"] == ["White", "黑色"]
    assert re_added["product_images"] == ["main.jpg", "White.jpg", "Black.jpg"]


def test_appended_color_images_are_added_to_copy_product_images() -> None:
    base = _base()
    base["product_images"] = ["main.jpg", "White.jpg", "Black.jpg", "Blue.jpg"]
    base["main_image"] = "main.jpg"
    template = _template(append_colors=["Yellow", "Orange", "Gray"])
    assistance = {
        "append_color_images": {
            "Yellow": {"file_name": "yellow.png", "path": "/tmp/yellow.png"},
            "Orange": {"file_name": "orange.png", "path": "/tmp/orange.png"},
            "Gray": {"file_name": "gray.png", "path": "/tmp/gray.png"},
        }
    }
    copy = storage._build_store_listing_copy(
        base, template, "2026-12-30T00:00:00Z", {}, assistance=assistance
    )
    assert copy["recognized_colors"] == ["White", "Black", "Blue", "Yellow", "Orange", "Gray"]
    assert copy["product_images"] == [
        "main.jpg", "White.jpg", "Black.jpg", "Blue.jpg", "yellow.png", "orange.png", "gray.png"
    ]
    assert copy["main_image"] == "main.jpg"

    # 已存在同一张图不重复；被排除的追加颜色不加入商品图。
    base_same = _base()
    base_same["product_images"] = ["main.jpg"]
    base_same["main_image"] = "main.jpg"
    copy_same = storage._build_store_listing_copy(
        base_same,
        _template(append_colors=["Yellow"], exclude_colors=["Yellow"]),
        "2026-12-30T00:00:00Z",
        {},
        assistance=assistance,
    )
    assert copy_same["recognized_colors"] == ["White", "Black", "Blue"]
    assert copy_same["product_images"] == ["main.jpg"]


def test_appended_color_image_added_even_when_product_images_full() -> None:
    base = _base()
    base["product_images"] = ["main.jpg"] + [f"p{i}.jpg" for i in range(1, 9)]
    base["main_image"] = "main.jpg"
    copy = storage._build_store_listing_copy(
        base,
        _template(append_colors=["Yellow"]),
        "2026-12-30T00:00:00Z",
        {},
        assistance={"append_color_images": {"Yellow": {"file_name": "yellow.png", "path": "/tmp/y.png"}}},
    )
    assert copy["product_images"][0] == "main.jpg"
    assert copy["product_images"][-1] == "yellow.png"
    assert len(copy["product_images"]) == 9


def test_rebuild_skus_applies_current_transfer_settings_and_keeps_matched_images() -> None:
    base = _base()
    template = _template(keep_colors=["White"], append_colors=["Yellow"], exclude_colors=["Black"])
    copy = {
        "id": "copy-1",
        "listing_mode": "site",
        "recognized_colors": ["White", "Black"],
        "variant_image_map": {"White": "White.jpg", "Black": "Black.jpg", "Yellow": "matched.png"},
        "variant_image_paths": {"Yellow": "/tmp/matched.png"},
        "price_tiers": [],
        "append_colors": [],
        "append_color_missing_images": [],
        "append_color_recognition_error": "",
    }
    data = {"listing_skus": [], "listing_prices": []}
    rows = storage._replace_listing_skus_and_prices(
        data, base, template, copy, now="2026-12-29T00:00:00Z"
    )
    assert copy["recognized_colors"] == ["White", "Yellow"]
    assert copy["keep_colors"] == ["White"]
    assert copy["append_colors"] == ["Yellow"]
    assert copy["exclude_colors"] == ["Black"]
    assert copy["variant_image_map"] == {"White": "White.jpg", "Yellow": "matched.png"}
    assert copy["variant_image_paths"] == {"Yellow": "/tmp/matched.png"}
    assert copy["append_color_missing_images"] == []
    assert {row["color_code"] for row in rows} == {"White", "Yellow"}


def test_transfer_settings_ui_contract_and_batch_transfer_removed() -> None:
    root = Path(__file__).resolve().parents[1]
    html = (root / "apps" / "web" / "index.html").read_text(encoding="utf-8")
    script = (root / "apps" / "web" / "app.js").read_text(encoding="utf-8")
    styles = (root / "apps" / "web" / "styles.css").read_text(encoding="utf-8")

    assert "搬运设置" in html
    assert 'id="store-template-keep-colors"' in html
    assert 'id="store-template-append-colors"' in html
    assert 'id="store-template-exclude-colors"' in html
    for suffix in ("keep", "append", "exclude"):
        assert f'id="store-template-{suffix}-colors-quick"' in html
        assert f'id="store-template-{suffix}-colors-quick" class="zero-stock-quick transfer-color-quick"' in html
    assert 'keep_colors: storeTemplateColorList("store-template-keep-colors")' in script
    assert 'append_colors: storeTemplateColorList("store-template-append-colors")' in script
    assert 'exclude_colors: storeTemplateColorList("store-template-exclude-colors")' in script
    assert "STORE_TEMPLATE_TRANSFER_COLOR_FIELDS" in script
    assert "renderStoreTemplateTransferColorQuick" in script
    assert "toggleStoreTemplateTransferColor" in script
    assert "data-transfer-color-field=" in script
    assert "APPEND_COLOR_QUICK_OPTIONS" in script
    for color in ("Yellow", "Orange", "Gray"):
        assert f'name: "{color}"' in script
    assert 'inputId: "store-template-append-colors", options: APPEND_COLOR_QUICK_OPTIONS' in script
    assert 'inputId: "store-template-keep-colors", options: BASE_QUICK_COLORS' in script
    assert 'inputId: "store-template-exclude-colors", options: BASE_QUICK_COLORS' in script
    assert ".transfer-color-quick .color-quick-chip.is-selected" in styles
    assert 'id="listing-copy-title-translation-warning"' not in html
    assert "泰国站点模板复制时自动把标题翻译成泰语" not in html
    assert 'id="listing-copy-append-color-warning"' in html

    assert "batch-transfer-btn" not in html
    assert "batch-transfer-dialog" not in html
    assert "batch-transfer" not in script
    assert ".batch-transfer-" not in styles
    assert 'id="store-template-color-mode"' not in html
    assert "supplier_material_subdir" not in script
