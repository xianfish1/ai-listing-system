"""店铺模板「固定产品图（可选）」——2026-12-04 定。

规则（操作员拍板）：
  1. 顺序：商品自己的产品图 → 模板固定图 → 尺码表（末位尺码表规则不变）；
  2. 商品图优先，固定图只补空位；商品图满 9 张时一张固定图都不加；
  3. 固定图只能来自模板里的本地上传（asset_id → 服务端解析磁盘路径）；
  4. 全部刊登模式（site / cnsc_global / cnsc_3pf）都生效。

覆盖：归一化（丢未知资产 / 去重 / 上限）、模板存盘与局部更新、副本快照与模板同步、
`_build_browser_inputs` 的补位与尺码表末位、掉线文件跳过、UI 静态契约。

2026-12-08 加「自动补全到 9 张」（模板开关，默认关）：商品图 + 固定图仍不足 9 张时，
从主图开始把商品图按顺序再补一轮（最多重复一次），还不够就保持现状；尺码表末位逻辑不变。
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from services.api import settings, storage
from services.api.size_chart_uploads import save_image_upload

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# 1x1 PNG（真正能被上传校验接受的 PNG 签名）。
_PNG_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture(autouse=True)
def isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "STORAGE_DIR", tmp_path / "storage")
    monkeypatch.setattr(settings, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(settings, "STORE_FILE", tmp_path / "store.json")


def _transaction_defaults() -> dict:
    return {
        "stock": 100,
        "weight_kg": 0.3,
        "package_length_cm": 30,
        "package_width_cm": 20,
        "package_height_cm": 5,
    }


def _upload_fixed_image(name: str) -> dict:
    return save_image_upload(
        {"file_name": name, "content_type": "image/png", "content_base64": _PNG_BASE64},
        storage_dir=settings.STORAGE_DIR,
        kind="template_product_image",
    )


def _fixed_ref(upload: dict, file_name: str = "") -> dict:
    return {
        "asset_id": upload["id"],
        "file_name": file_name or upload["file_name"],
        "preview_url": upload["preview_url"],
    }


def _make_copy(
    tmp_path: Path,
    *,
    image_count: int,
    fixed_count: int = 0,
    template_overrides: dict | None = None,
    folder_name: str = "AL1001 Fixed",
) -> tuple[dict, dict, dict]:
    folder = tmp_path / folder_name
    folder.mkdir()
    names = [f"model{index}.jpg" for index in range(1, image_count + 1)]
    for name in names:
        (folder / name).write_bytes(b"image")
    chart = tmp_path / f"{folder_name}-size-chart.png"
    chart.write_bytes(b"chart")

    base = storage.create_base_product_from_folder({"root_path": str(folder), "category": "POD 男装T恤"})
    storage.update_base_product(
        base["id"],
        {"product_images": names, "main_image": names[0] if names else ""},
    )
    fixed_images = [_fixed_ref(_upload_fixed_image(f"固定图{index}.png"), f"固定图{index}.png") for index in range(1, fixed_count + 1)]
    template = storage.create_store_template(
        {
            "store_name": "POD 菲律宾",
            "platform": "shopee",
            "country": "PH",
            "currency": "PHP",
            "template_name": "Fixed Images Tee",
            "product_line": "POD 男装T恤",
            "marketplace_category_path": "Men Clothes > Tops > T-shirts",
            "mabang_store_id": "store-123",
            # 不填 mabang_category_id：2026-11-26 起「选了类目但没采规则」的模板不允许建副本，
            # 这几条测的是产品图补位，与类目方案无关。
            "mabang_discount_id": "discount-789",
            "normal_price": 89,
            "sale_price": 69,
            "sizes": ["S", "M"],
            "default_size_chart_path": str(chart),
            "description": "Size chart description.",
            "fixed_product_images": fixed_images,
            **_transaction_defaults(),
            **(template_overrides or {}),
        }
    )
    storage.update_base_product(base["id"], {"price_tiers": [{"id": "uniform", "sizes": [], "colors": [], "cost_price": 12.5}]})
    result = storage.copy_base_product_to_store_templates(base["id"], [template["id"]])
    copy = storage.get_item("store_listing_copies", result["created"][0]["id"])
    return template, copy, base


def _browser_inputs(copy: dict) -> dict:
    skus = storage.list_listing_skus(copy["id"])
    prices = storage.list_listing_prices(copy["id"])
    assets = storage.assets_for_group(copy.get("group_id") or "")
    return storage._build_browser_inputs(copy, skus, prices, assets)


def _names(paths: list[str]) -> list[str]:
    return [Path(item).name for item in paths]


def test_normalize_only_keeps_uploaded_assets_deduped_and_capped() -> None:
    first = _upload_fixed_image("固定图1.png")
    second = _upload_fixed_image("固定图2.png")
    normalized = storage._normalize_fixed_product_images(
        [
            _fixed_ref(first, "固定图1.png"),
            {"asset_id": "not-a-real-asset", "file_name": "坏图.png"},
            _fixed_ref(first, "固定图1.png"),  # 同一个资产重复
            _fixed_ref(second, "固定图2.png"),
            "junk",
        ]
    )
    assert [item["asset_id"] for item in normalized] == [first["id"], second["id"]]
    assert Path(normalized[0]["file_path"]).is_file()
    assert normalized[0]["file_name"] == "固定图1.png"
    assert normalized[0]["preview_url"].startswith("/api/uploads/template-product-image/")

    over_cap = storage._normalize_fixed_product_images(
        [_fixed_ref(_upload_fixed_image(f"图{index}.png")) for index in range(12)]
    )
    assert len(over_cap) == storage.PRODUCT_IMAGE_LIMIT


def test_missing_payload_reduces_to_empty_list() -> None:
    assert storage._normalize_fixed_product_images(None) == []
    assert storage._normalize_fixed_product_images({}) == []
    assert storage._normalize_fixed_product_images("nope") == []


def test_template_persists_field_and_partial_update_keeps_it() -> None:
    upload = _upload_fixed_image("固定图1.png")
    template = storage.create_store_template(
        {
            "store_name": "POD 菲律宾",
            "platform": "shopee",
            "country": "PH",
            "currency": "PHP",
            "template_name": "Fixed",
            "fixed_product_images": [_fixed_ref(upload, "固定图1.png")],
            **_transaction_defaults(),
        }
    )
    assert [item["asset_id"] for item in template["fixed_product_images"]] == [upload["id"]]

    saved = storage.update_store_template(template["id"], {"template_name": "Fixed Renamed"})
    assert [item["asset_id"] for item in saved["fixed_product_images"]] == [upload["id"]]


def test_save_as_and_duplicate_carry_fixed_images() -> None:
    upload = _upload_fixed_image("固定图1.png")
    template = storage.create_store_template(
        {
            "store_name": "POD 菲律宾",
            "platform": "shopee",
            "country": "PH",
            "currency": "PHP",
            "template_name": "Fixed",
            "mabang_store_id": "store-123",
            "fixed_product_images": [_fixed_ref(upload, "固定图1.png")],
            **_transaction_defaults(),
        }
    )
    duplicated = storage.duplicate_store_template(template["id"], {"template_name": "Fixed Copy"})
    assert [item["asset_id"] for item in duplicated["fixed_product_images"]] == [upload["id"]]

    # 「另存到别的店铺」走 reusable_fields 白名单：字段必须在里面，否则换店就丢图。
    source = (PROJECT_ROOT / "services" / "api" / "storage.py").read_text(encoding="utf-8")
    reusable_block = source.split("reusable_fields = (", 1)[1].split("\n    )", 1)[0]
    assert '"fixed_product_images"' in reusable_block



def test_copy_snapshot_and_template_update_sync(tmp_path: Path) -> None:
    template, copy, _base = _make_copy(tmp_path, image_count=2, fixed_count=2)
    assert [item["file_name"] for item in copy["fixed_product_images"]] == ["固定图1.png", "固定图2.png"]

    fresh = _upload_fixed_image("换图.png")
    storage.update_store_template(template["id"], {"fixed_product_images": [_fixed_ref(fresh, "换图.png")]})
    synced = storage.get_item("store_listing_copies", copy["id"])
    assert [item["asset_id"] for item in synced["fixed_product_images"]] == [fresh["id"]]


def test_browser_inputs_append_fixed_images_after_product_images(tmp_path: Path) -> None:
    template, copy, _base = _make_copy(tmp_path, image_count=3, fixed_count=2)
    inputs = _browser_inputs(copy)
    fixed_names = [Path(item["file_path"]).name for item in copy["fixed_product_images"]]

    assert _names(inputs["product_image_form_paths"]) == [
        "model1.jpg",
        "model2.jpg",
        "model3.jpg",
        *fixed_names,
        # 尺码表仍固定最后一张。
        Path(template["default_size_chart_path"]).name,
    ]
    # 真实产品图列表不动：描述插图仍按商品自己的图插。
    assert _names(inputs["product_image_paths"]) == ["model1.jpg", "model2.jpg", "model3.jpg"]
    assert inputs["fixed_product_images_applied"] == 2
    assert inputs["fixed_product_images_skipped"] == []


def test_full_product_images_leave_no_slot_for_fixed_images(tmp_path: Path) -> None:
    _template, copy, _base = _make_copy(
        tmp_path,
        image_count=9,
        fixed_count=2,
        folder_name="AL1002 Full",
        template_overrides={"size_chart_as_last_product_image": False},
    )
    inputs = _browser_inputs(copy)

    assert len(inputs["product_image_form_paths"]) == storage.PRODUCT_IMAGE_LIMIT
    assert _names(inputs["product_image_form_paths"]) == [f"model{index}.jpg" for index in range(1, 10)]
    assert inputs["fixed_product_images_applied"] == 0
    assert [item["reason"] for item in inputs["fixed_product_images_skipped"]] == ["no_slot", "no_slot"]


def test_size_chart_keeps_the_last_slot(tmp_path: Path) -> None:
    template, copy, _base = _make_copy(
        tmp_path,
        image_count=8,
        fixed_count=2,
        folder_name="AL1003 Chart",
    )
    inputs = _browser_inputs(copy)

    # 8 张商品图先占满（尺码表要占末位，所以固定图没有空位），末位仍是尺码表。
    assert inputs["size_chart_last_product_image"] is True
    assert _names(inputs["product_image_form_paths"]) == [
        *[f"model{index}.jpg" for index in range(1, 9)],
        Path(template["default_size_chart_path"]).name,
    ]
    assert inputs["fixed_product_images_applied"] == 0


def test_fixed_image_fills_the_room_before_the_size_chart(tmp_path: Path) -> None:
    template, copy, _base = _make_copy(
        tmp_path,
        image_count=4,
        fixed_count=3,
        folder_name="AL1004 Room",
    )
    inputs = _browser_inputs(copy)
    fixed_names = [Path(item["file_path"]).name for item in copy["fixed_product_images"]]

    assert _names(inputs["product_image_form_paths"]) == [
        "model1.jpg",
        "model2.jpg",
        "model3.jpg",
        "model4.jpg",
        *fixed_names,
        Path(template["default_size_chart_path"]).name,
    ]
    assert inputs["fixed_product_images_applied"] == 3


def test_missing_fixed_image_file_is_skipped(tmp_path: Path) -> None:
    template, copy, _base = _make_copy(tmp_path, image_count=2, fixed_count=1)
    stored = copy["fixed_product_images"][0]["file_path"]
    Path(stored).unlink()

    inputs = _browser_inputs(copy)
    assert _names(inputs["product_image_form_paths"]) == [
        "model1.jpg",
        "model2.jpg",
        Path(template["default_size_chart_path"]).name,
    ]
    assert inputs["fixed_product_images_applied"] == 0
    assert [item["reason"] for item in inputs["fixed_product_images_skipped"]] == ["file_missing"]


def test_duplicate_fixed_image_is_skipped(tmp_path: Path) -> None:
    product = tmp_path / "same.png"
    product.write_bytes(b"image")
    assets = [{"file_name": product.name, "file_path": str(product)}]
    copy = {
        "listing_mode": "site",
        "product_images": [product.name],
        "main_image": product.name,
        # 同一个磁盘文件既是商品图又是模板固定图：只上传一次。
        "fixed_product_images": [{"asset_id": "dup", "file_name": product.name, "file_path": str(product)}],
    }
    inputs = storage._build_browser_inputs(copy, [], [], assets)

    assert [item["reason"] for item in inputs["fixed_product_images_skipped"]] == ["duplicate"]
    assert inputs["fixed_product_images_applied"] == 0
    assert _names(inputs["product_image_form_paths"]) == ["same.png"]


def test_autofill_repeats_product_images_once_then_stops(tmp_path: Path) -> None:
    _template, copy, _base = _make_copy(
        tmp_path,
        image_count=3,
        fixed_count=0,
        folder_name="AL1101 Auto",
        template_overrides={
            "product_images_autofill_to_nine": True,
            "size_chart_as_last_product_image": False,
        },
    )
    inputs = _browser_inputs(copy)

    # 3 张商品图补一轮还是只有 6 张：最多重复一次，不会无限凑。
    assert _names(inputs["product_image_form_paths"]) == [
        "model1.jpg",
        "model2.jpg",
        "model3.jpg",
        "model1.jpg",
        "model2.jpg",
        "model3.jpg",
    ]
    assert inputs["auto_filled_product_images"] == 3
    # 真实产品图列表不动。
    assert _names(inputs["product_image_paths"]) == ["model1.jpg", "model2.jpg", "model3.jpg"]


def test_autofill_fills_to_nine_after_fixed_images(tmp_path: Path) -> None:
    _template, copy, _base = _make_copy(
        tmp_path,
        image_count=5,
        fixed_count=2,
        folder_name="AL1102 Auto",
        template_overrides={
            "product_images_autofill_to_nine": True,
            "size_chart_as_last_product_image": False,
        },
    )
    inputs = _browser_inputs(copy)
    fixed_names = [Path(item["file_path"]).name for item in copy["fixed_product_images"]]

    # 5 商品 + 2 固定 = 7，还缺 2 张：从主图开始补 model1、model2。
    assert _names(inputs["product_image_form_paths"]) == [
        "model1.jpg",
        "model2.jpg",
        "model3.jpg",
        "model4.jpg",
        "model5.jpg",
        *fixed_names,
        "model1.jpg",
        "model2.jpg",
    ]
    assert len(inputs["product_image_form_paths"]) == storage.PRODUCT_IMAGE_LIMIT
    assert inputs["auto_filled_product_images"] == 2
    assert inputs["fixed_product_images_applied"] == 2
    assert inputs["fixed_product_images_skipped"] == []


def test_autofill_repeats_product_images_only_never_fixed_images(tmp_path: Path) -> None:
    _template, copy, _base = _make_copy(
        tmp_path,
        image_count=3,
        fixed_count=3,
        folder_name="AL1102B Auto Only Product",
        template_overrides={
            "product_images_autofill_to_nine": True,
            "size_chart_as_last_product_image": False,
        },
    )
    inputs = _browser_inputs(copy)
    names = _names(inputs["product_image_form_paths"])
    fixed_names = [Path(item["file_path"]).name for item in copy["fixed_product_images"]]

    # 3 商品 + 3 固定 = 6，补的一轮只能是商品图（各再来一次），固定图各只出现一次。
    assert names == [
        "model1.jpg",
        "model2.jpg",
        "model3.jpg",
        *fixed_names,
        "model1.jpg",
        "model2.jpg",
        "model3.jpg",
    ]
    for fixed_name in fixed_names:
        assert names.count(fixed_name) == 1, f"固定图不该被重复：{fixed_name}"
    assert inputs["auto_filled_product_images"] == 3
    assert inputs["fixed_product_images_applied"] == 3


def test_autofill_keeps_the_size_chart_in_the_last_slot(tmp_path: Path) -> None:
    template, copy, _base = _make_copy(
        tmp_path,
        image_count=4,
        fixed_count=0,
        folder_name="AL1103 Auto Chart",
        template_overrides={"product_images_autofill_to_nine": True},
    )
    inputs = _browser_inputs(copy)

    # 4 张商品图补一轮 = 8 张，尺码表照旧追加到最后一张（不预留空位）。
    assert _names(inputs["product_image_form_paths"]) == [
        "model1.jpg",
        "model2.jpg",
        "model3.jpg",
        "model4.jpg",
        "model1.jpg",
        "model2.jpg",
        "model3.jpg",
        "model4.jpg",
        Path(template["default_size_chart_path"]).name,
    ]
    assert inputs["auto_filled_product_images"] == 4
    assert inputs["size_chart_last_product_image"] is True


def test_autofill_does_not_duplicate_when_the_size_chart_takes_the_ninth(tmp_path: Path) -> None:
    template, copy, _base = _make_copy(
        tmp_path,
        image_count=8,
        fixed_count=0,
        folder_name="AL1103B Auto Chart Eight",
        template_overrides={"product_images_autofill_to_nine": True},
    )
    inputs = _browser_inputs(copy)

    # 8 张商品图已经占满「尺码表之前的 8 个位置」：不补重复图，末位仍是尺码表。
    assert _names(inputs["product_image_form_paths"]) == [
        *[f"model{index}.jpg" for index in range(1, 9)],
        Path(template["default_size_chart_path"]).name,
    ]
    assert inputs["auto_filled_product_images"] == 0
    assert inputs["size_chart_last_product_image"] is True


def test_autofill_leaves_no_room_when_fixed_images_fill_the_last_slot(tmp_path: Path) -> None:
    _template, copy, _base = _make_copy(
        tmp_path,
        image_count=8,
        fixed_count=2,
        folder_name="AL1104 Auto Full",
        template_overrides={
            "product_images_autofill_to_nine": True,
            "size_chart_as_last_product_image": False,
        },
    )
    inputs = _browser_inputs(copy)
    fixed_names = [Path(item["file_path"]).name for item in copy["fixed_product_images"]]

    # 8 商品 + 1 固定 = 9，第二张固定图没空位；自动补全不需要出手。
    assert _names(inputs["product_image_form_paths"]) == [f"model{index}.jpg" for index in range(1, 9)] + [fixed_names[0]]
    assert inputs["auto_filled_product_images"] == 0
    assert inputs["fixed_product_images_applied"] == 1
    assert [item["reason"] for item in inputs["fixed_product_images_skipped"]] == ["no_slot"]


def test_autofill_does_nothing_when_product_images_already_reach_nine(tmp_path: Path) -> None:
    _template, copy, _base = _make_copy(
        tmp_path,
        image_count=9,
        fixed_count=0,
        folder_name="AL1105 Auto Nine",
        template_overrides={
            "product_images_autofill_to_nine": True,
            "size_chart_as_last_product_image": False,
        },
    )
    inputs = _browser_inputs(copy)

    assert _names(inputs["product_image_form_paths"]) == [f"model{index}.jpg" for index in range(1, 10)]
    assert inputs["auto_filled_product_images"] == 0


def test_autofill_is_off_by_default(tmp_path: Path) -> None:
    _template, copy, _base = _make_copy(
        tmp_path,
        image_count=3,
        fixed_count=0,
        folder_name="AL1106 Auto Off",
        template_overrides={"size_chart_as_last_product_image": False},
    )
    inputs = _browser_inputs(copy)

    assert _names(inputs["product_image_form_paths"]) == ["model1.jpg", "model2.jpg", "model3.jpg"]
    assert inputs["auto_filled_product_images"] == 0


def test_autofill_flag_persists_snapshots_and_syncs(tmp_path: Path) -> None:
    # 新建模板保存开关；只改模板名的局部更新不丢。
    template = storage.create_store_template(
        {
            "store_name": "POD 菲律宾",
            "platform": "shopee",
            "country": "PH",
            "currency": "PHP",
            "template_name": "Autofill",
            "product_images_autofill_to_nine": True,
            **_transaction_defaults(),
        }
    )
    assert template["product_images_autofill_to_nine"] is True
    saved = storage.update_store_template(template["id"], {"template_name": "Autofill Renamed"})
    assert saved["product_images_autofill_to_nine"] is True

    # 副本快照带开关；模板改动会同步到已有副本。
    template2, copy, _base = _make_copy(
        tmp_path,
        image_count=3,
        fixed_count=0,
        folder_name="AL1107 Auto Sync",
        template_overrides={"product_images_autofill_to_nine": True},
    )
    assert copy["product_images_autofill_to_nine"] is True
    storage.update_store_template(template2["id"], {"product_images_autofill_to_nine": False})
    synced = storage.get_item("store_listing_copies", copy["id"])
    assert synced["product_images_autofill_to_nine"] is False

    # 「另存到别的店铺」走 reusable_fields 白名单：字段必须在里面，否则换店就丢开关。
    source = (PROJECT_ROOT / "services" / "api" / "storage.py").read_text(encoding="utf-8")
    reusable_block = source.split("reusable_fields = (", 1)[1].split("\n    )", 1)[0]
    assert '"product_images_autofill_to_nine"' in reusable_block


def test_ui_exposes_the_fixed_product_images_control() -> None:
    html = (PROJECT_ROOT / "apps" / "web" / "index.html").read_text(encoding="utf-8")
    script = (PROJECT_ROOT / "apps" / "web" / "app.js").read_text(encoding="utf-8")

    for control_id in (
        'id="store-template-fixed-product-images-list"',
        'id="store-template-fixed-product-images-picker-btn"',
        'id="store-template-fixed-product-images-upload"',
        # 「自动补全到 9 张」开关（默认关）。
        'id="store-template-product-images-autofill"',
    ):
        assert control_id in html
    assert "固定产品图（可选）" in html
    assert "自动补全到 9 张" in html
    assert "feature=store-template-fixed-product-images-v1" in html
    assert "feature=product-images-autofill-v1" in html

    assert "fixed_product_images: state.fixedProductImages.map" in script
    assert "state.fixedProductImages = (Array.isArray(template.fixed_product_images)" in script
    assert "state.fixedProductImages = [];" in script
    assert '"/api/uploads/template-product-image"' in script
    # 开关：保存 payload、回显、新建模板重置。
    assert 'product_images_autofill_to_nine: Boolean($("store-template-product-images-autofill")?.checked)' in script
    assert "template.product_images_autofill_to_nine === true" in script
    assert '$("store-template-product-images-autofill").checked = false' in script

    # 副本编辑器：商品图下面只读提示「模板固定产品图 N 张会补在后面」。
    assert 'id="listing-copy-fixed-product-images-hint"' in html
    assert 'state.editingListingCopy?.fixed_product_images' in script
