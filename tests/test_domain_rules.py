"""六个领域规则的回归测试，对应题目中的六类线上故障。"""

import pytest

from mobile import exiforient as m

TAG = m.ORIENTATION_TAG  # 274


def make_image(width, height, orientation=None, **extra):
    """构造标准图像记录；orientation=None 表示无 EXIF 方向。"""
    exif = {}
    if orientation is not None:
        exif[TAG] = orientation
    record = {"width": width, "height": height, "exif": exif}
    record.update(extra)
    return record


# --- 规则一：方向按统一读取 ---------------------------------------------------

def test_unified_read_same_entry_for_thumb_and_full():
    record = make_image(4000, 3000, 6)
    # 缩略图、大图、编辑页走同一个入口，结果必须一致
    assert m.exo_read_unified(record) == 6
    assert m.exo_read_unified(record["exif"]) == 6
    assert m.exo_read_unified(6) == 6


@pytest.mark.parametrize("dirty", [None, "Canon EOS 5D", 0, 9, -1, True, False, 3.0])
def test_unified_read_rejects_dirty_values(dirty):
    # 相机型号字符串等脏数据不得被当成方向，一律回落默认方向
    assert m.exo_read_unified(dirty) == 1
    assert m.exo_read_unified({"Model": "Canon EOS 5D"}) == 1


def test_unified_read_accepts_string_key():
    assert m.exo_read_unified({"Orientation": 8}) == 8


# --- 规则二：画布按旋转交换 ---------------------------------------------------

@pytest.mark.parametrize("orientation", [5, 6, 7, 8])
def test_canvas_swaps_for_90_270_orientations(orientation):
    # 竖拍宽图旋转后必须交换宽高，否则两边会被裁掉
    assert m.exo_canvas_swap(4000, 3000, orientation) == (3000, 4000)


@pytest.mark.parametrize("orientation", [1, 2, 3, 4])
def test_canvas_kept_for_0_180_orientations(orientation):
    assert m.exo_canvas_swap(4000, 3000, orientation) == (4000, 3000)


def test_canvas_swap_reads_orientation_from_record():
    record = make_image(4000, 3000, 6)
    assert m.exo_canvas_swap(record) == (3000, 4000)


def test_canvas_swap_invalid_orientation_defaults_no_swap():
    assert m.exo_canvas_swap(4000, 3000, 99) == (4000, 3000)


# --- 规则三：保存按清除标记 ---------------------------------------------------

def test_save_clears_orientation_tag_both_keys():
    exif = {TAG: 6, "Orientation": 6, "Model": "Canon EOS 5D"}
    cleared = m.exo_clear_tag(exif)
    assert TAG not in cleared
    assert "Orientation" not in cleared
    assert cleared["Model"] == "Canon EOS 5D"  # 其它 EXIF 字段保留


def test_clear_tag_does_not_mutate_input():
    record = make_image(100, 200, 6)
    m.exo_clear_tag(record)
    assert record["exif"][TAG] == 6


def test_render_is_idempotent_no_double_rotation():
    # 用户旋转保存后再次打开不得二次旋转
    rendered = m.render_exiforient(make_image(4000, 3000, 6))
    assert rendered["width"] == 3000 and rendered["height"] == 4000
    assert TAG not in rendered["exif"]
    assert m.render_exiforient(rendered) == rendered


# --- 规则四：服务端按结果对齐 -------------------------------------------------

def test_server_align_re_attaches_stripped_orientation():
    local = make_image(4000, 3000, 6)
    server = {"width": 4000, "height": 3000, "exif": {}}  # 服务端剥掉了 EXIF
    aligned = m.exo_server_align(local, server)
    assert aligned["exif"][TAG] == 6
    assert (aligned["width"], aligned["height"]) == (4000, 3000)
    # 服务端原始对象不被修改
    assert TAG not in server["exif"]


def test_server_align_without_server_record_derives_from_local():
    aligned = m.exo_server_align(make_image(100, 200, 8))
    assert aligned["exif"][TAG] == 8


def test_server_align_normal_orientation_has_no_tag():
    aligned = m.exo_server_align(make_image(100, 200, 1), {"width": 1, "height": 1, "exif": {}})
    assert TAG not in aligned["exif"]


def test_audit_flags_server_stripped_exif():
    item = make_image(4000, 3000, None, server_uploaded=True,
                      local=make_image(4000, 3000, 6))
    codes = {f["code"] for f in m.audit_exiforient([item])}
    assert "server-stripped" in codes


# --- 规则五：缺失按默认方向 ---------------------------------------------------

def test_missing_orientation_defaults_to_one():
    assert m.exo_missing_default(None) == 1
    assert m.exo_missing_default({}) == 1
    # 聊天保存的图片只有相机型号字符串，没有方向字段
    assert m.exo_missing_default({"Make": "Apple", "Model": "iPhone"}) == 1
    assert m.exo_missing_default(make_image(10, 20)) == 1


def test_missing_default_never_raises_on_garbage():
    for garbage in ["x", 0, 99, [1], object()]:
        assert m.exo_missing_default(garbage) == 1


# --- 规则六：缩略图按同源处理 -------------------------------------------------

def test_thumbnail_shares_orientation_with_full_image():
    full = make_image(4000, 3000, 6)
    thumb = m.exo_thumb_same(full)
    # 同源：缩略图方向标记与大图完全一致
    assert thumb["exif"][TAG] == m.exo_read_unified(full) == 6
    # 等比缩小后最长边不超过阈值
    assert max(thumb["width"], thumb["height"]) <= m.THUMB_MAX_EDGE
    # 同源画布规则：缩略图显示尺寸同样要交换
    plan = m.build_exiforient(thumb)
    assert plan["swap"] is True
    assert (plan["width"], plan["height"]) == (thumb["height"], thumb["width"])


def test_audit_flags_thumbnail_mismatch():
    item = make_image(100, 200, 6, thumbnail=make_image(10, 20, 1))
    codes = {f["code"] for f in m.audit_exiforient([item])}
    assert "thumb-mismatch" in codes


# --- 管线辅助函数 -------------------------------------------------------------

def test_determinism_and_idempotency():
    result = m.determinism_exiforient(make_image(4000, 3000, 6))
    assert result["stable"] is True
    assert m.exo_read_unified(result["record"]) == 1
    assert (result["record"]["width"], result["record"]["height"]) == (3000, 4000)


def test_replay_rotate_save_upload():
    out = m.replay_exiforient([
        {"op": "load", "image": make_image(100, 200, 1)},
        {"op": "rotate"},              # 1 -> 6
        {"op": "save"},                # 烘焙 + 清标记，画布交换
        {"op": "load", "image": make_image(100, 200, 6)},
        {"op": "upload"},              # 服务端剥离后按结果对齐
    ])
    trace_orientations = [t["orientation"] for t in out["trace"]]
    assert trace_orientations == [1, 6, 1, 6, 6]
    saved = out["trace"][2]
    assert (saved["width"], saved["height"]) == (200, 100)
    assert out["final"]["exif"].get(TAG) == 6  # 上传后方向被重新挂回


def test_validate_reports_missing_invalid_and_unswrapped():
    assert m.validate_exiforient(make_image(10, 10)) == ["orientation-missing"]
    bad = {"width": 10, "height": 20, "exif": {TAG: "nope"}}
    assert m.validate_exiforient(bad) == ["orientation-invalid"]
    unswapped = dict(make_image(10, 20, 6), render_width=10, render_height=20)
    assert "canvas-not-swapped" in m.validate_exiforient(unswapped)
    good = dict(make_image(10, 20, 6), render_width=20, render_height=10)
    assert "canvas-not-swapped" not in m.validate_exiforient(good)


def test_metrics_counts():
    images = [
        make_image(10, 10, 1),
        make_image(10, 10, 6),
        make_image(10, 10, 8),
        make_image(10, 10),                       # missing
        {"width": 1, "height": 1, "exif": {TAG: "x"}},  # invalid
    ]
    metrics = m.metrics_exiforient(images)
    assert metrics["total"] == 5
    assert metrics["missing"] == 1
    assert metrics["invalid"] == 1
    assert metrics["swapped"] == 2
    assert metrics["by_orientation"][6] == 1


def test_fallback_always_usable():
    for garbage in [None, "x", 99, []]:
        rec = m.fallback_exiforient(garbage)
        assert rec["width"] >= 1 and rec["height"] >= 1
        assert isinstance(rec["exif"], dict)
        assert m.exo_read_unified(rec) == 1


def test_audit_flags_stale_tag_after_save():
    item = make_image(10, 20, 6, saved=True)
    codes = {f["code"] for f in m.audit_exiforient([item])}
    assert "stale-tag-after-save" in codes
