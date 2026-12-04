"""图片 EXIF 方向统一处理模块。

围绕六个领域规则组织：

1. 方向按统一读取 —— `exo_read_unified`：缩略图、大图、编辑页只允许走这一个入口，
   缺失/脏数据一律归一化到默认方向 1，杜绝把相机型号字符串当成方向值。
2. 画布按旋转交换 —— `exo_canvas_swap`：方向 5/6/7/8 含 90°/270° 旋转，
   画布宽高必须交换，避免宽图被裁掉两边。
3. 保存按清除标记 —— `exo_clear_tag`：用户旋转编辑后保存，像素已烘焙为正向，
   必须清除 EXIF Orientation 标记，否则下次打开会再转一次。
4. 服务端按结果对齐 —— `exo_server_align`：服务端剥掉 EXIF 后，按本地计算结果
   把方向标记重新挂回服务端记录，保证缩略图与服务端返回一致。
5. 缺失按默认方向 —— `exo_missing_default`：无 EXIF（如聊天保存的图片）时
   稳定回落到方向 1，不抛异常、不猜值。
6. 缩略图按同源处理 —— `exo_thumb_same`：缩略图与大图共用同一条方向管线，
   方向标记同源、画布交换规则同源，不允许各算各的。

图像记录统一使用 dict 表示：``{"width": int, "height": int, "exif": dict}``，
其中 width/height 是存储像素尺寸（旋转前），exif 中 274（或 "Orientation"）
为 EXIF 方向标记。所有函数都不修改入参，返回新对象，保证重放/确定性可复现。
"""

# EXIF Orientation 标签号
ORIENTATION_TAG = 274
ORIENTATION_TAG_ALT = "Orientation"
# EXIF 设备型号字段（历史 bug：代码曾把该字符串误读成方向）
MAKE_TAG = 271
MODEL_TAG = 272

# 合法 EXIF 方向值 1..8
VALID_ORIENTATIONS = frozenset(range(1, 9))
# 无方向信息时的默认值：正向
DEFAULT_ORIENTATION = 1
# 含 90°/270° 旋转、需要交换画布宽高的方向
SWAP_ORIENTATIONS = frozenset({5, 6, 7, 8})
# 方向 -> 显示时需要顺时针旋转的角度
ROTATION_DEGREES = {
    1: 0,    # 正向
    2: 0,    # 水平镜像
    3: 180,  # 旋转 180°
    4: 0,    # 垂直镜像
    5: 90,   # 转置（镜像 + 90°）
    6: 90,   # 顺时针 90°
    7: 270,  # 横转（镜像 + 270°）
    8: 270,  # 顺时针 270°
}
# 用户在编辑器里顺时针旋转 90° 后，方向标记的循环映射
# 普通：1 -> 6 -> 3 -> 8 -> 1；镜像：2 -> 5 -> 4 -> 7 -> 2
ROTATE_90_CW = {
    1: 6, 6: 3, 3: 8, 8: 1,
    2: 5, 5: 4, 4: 7, 7: 2,
}

# 缩略图最长边默认像素
THUMB_MAX_EDGE = 256


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------

def _is_real_int(value):
    """bool 是 int 的子类，方向值里必须显式排除。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _coerce_orientation(value):
    """把任意输入归一化为合法方向值，非法/缺失一律返回默认方向 1。

    这是整个模块唯一的方向值判定逻辑，统一读取与缺失回落都走这里，
    从根上消除“同一字段在不同页面读出不同结果”的问题。
    """
    if not _is_real_int(value):
        return DEFAULT_ORIENTATION
    if value not in VALID_ORIENTATIONS:
        return DEFAULT_ORIENTATION
    return value


def _is_record(obj):
    """图像记录：带 exif 子字典的 dict。"""
    return isinstance(obj, dict) and "exif" in obj and isinstance(obj["exif"], dict)


def _as_exif_dict(source):
    """从记录 / 裸 EXIF dict / 其它输入中取出 EXIF 字典（拷贝）。"""
    if _is_record(source):
        return dict(source["exif"])
    if isinstance(source, dict):
        return dict(source)
    return {}


def _orientation_of(source):
    """统一读取任意来源的方向值。"""
    if _is_real_int(source) and not isinstance(source, bool):
        return _coerce_orientation(source)
    exif = _as_exif_dict(source)
    if ORIENTATION_TAG in exif:
        return _coerce_orientation(exif[ORIENTATION_TAG])
    if ORIENTATION_TAG_ALT in exif:
        return _coerce_orientation(exif[ORIENTATION_TAG_ALT])
    return DEFAULT_ORIENTATION


def _record(source):
    """把任意输入 coerce 成标准图像记录，永不抛异常。

    保留 saved/thumbnail/local/render_width 等审计扩展字段，
    仅规范化 width/height/exif 三个标准键。
    """
    if isinstance(source, dict):
        exif_raw = source.get("exif")
        record = dict(source)
        record.setdefault("width", 0)
        record.setdefault("height", 0)
        record["exif"] = dict(exif_raw) if isinstance(exif_raw, dict) else {}
        return record
    if _is_real_int(source):
        # 单整数视为方向种子，给 1x1 的最小画布
        return {
            "width": 1,
            "height": 1,
            "exif": {ORIENTATION_TAG: _coerce_orientation(source)},
        }
    return {"width": 1, "height": 1, "exif": {}}


def _swapped_dimensions(width, height, orientation):
    """按方向决定显示画布尺寸；5/6/7/8 交换宽高。"""
    if orientation in SWAP_ORIENTATIONS:
        return height, width
    return width, height


# ---------------------------------------------------------------------------
# 六个领域规则入口
# ---------------------------------------------------------------------------

def exo_read_unified(source=None):
    """规则一：方向按统一读取。

    缩略图、大图、编辑页唯一允许使用的方向读取入口。接受图像记录、
    裸 EXIF dict、整数或任意脏数据（None、相机型号字符串、越界值、布尔），
    始终返回 1..8 的合法方向；读不到或不可信时返回默认方向 1。
    """
    return _orientation_of(source)


def exo_canvas_swap(width=0, height=0, orientation=DEFAULT_ORIENTATION):
    """规则二：画布按旋转交换。

    传入存储像素宽高与方向，返回显示画布的 ``(width, height)``。
    方向 5/6/7/8 含 90°/270° 旋转，宽高交换；其余方向原样返回。
    第一个参数也可直接传图像记录，此时方向从其 EXIF 统一读取。
    """
    if isinstance(width, dict):
        record = _record(width)
        orientation = _orientation_of(record)
        width, height = record["width"], record["height"]
    orientation = _coerce_orientation(orientation)
    return _swapped_dimensions(width, height, orientation)


def exo_clear_tag(exif=None, tag=ORIENTATION_TAG):
    """规则三：保存按清除标记。

    旋转编辑保存后像素已烘焙为正向，必须清除方向标记，避免下次打开
    再转一次。接受裸 EXIF dict 或图像记录，返回剔除方向标记后的新对象
    （同时清理整数 274 与字符串 "Orientation" 两种键），不修改入参。
    非字典输入返回空 EXIF dict。
    """
    if _is_record(exif):
        record = _record(exif)
        record["exif"] = exo_clear_tag(record["exif"], tag)
        return record
    if not isinstance(exif, dict):
        return {}
    cleared = {k: v for k, v in exif.items()
               if k not in (ORIENTATION_TAG, ORIENTATION_TAG_ALT, tag)}
    return cleared


def exo_server_align(local=None, server=None):
    """规则四：服务端按结果对齐。

    批量上传时服务端可能剥掉 EXIF，导致返回的缩略图方向与本地不一致。
    以本地统一读取得到的方向为准，把方向标记重新挂回服务端记录，并让
    服务端存储尺寸与本地像素尺寸对齐。服务端记录缺失时由本地记录派生。
    返回对齐后的新图像记录（不修改入参）。
    """
    local_record = _record(local)
    orientation = _orientation_of(local_record)

    if server is None:
        aligned = _record(local_record)
    else:
        aligned = _record(server)
        # 服务端存的是原始像素，像素尺寸以本地记录为准
        aligned["width"] = local_record["width"]
        aligned["height"] = local_record["height"]

    aligned_exif = dict(aligned["exif"])
    aligned_exif.pop(ORIENTATION_TAG_ALT, None)
    if orientation != DEFAULT_ORIENTATION:
        aligned_exif[ORIENTATION_TAG] = orientation
    else:
        aligned_exif.pop(ORIENTATION_TAG, None)
    aligned["exif"] = aligned_exif
    return aligned


def exo_missing_default(source=None):
    """规则五：缺失按默认方向。

    针对无 EXIF 的图片（聊天保存、截图、服务端剥离等）与脏字段
    （如相机型号字符串）显式回落：始终返回默认方向 1，不猜值、不抛异常。
    """
    orientation = _orientation_of(source)
    return orientation if orientation in VALID_ORIENTATIONS else DEFAULT_ORIENTATION


def exo_thumb_same(source=None, max_edge=THUMB_MAX_EDGE):
    """规则六：缩略图按同源处理。

    缩略图与大图共用同一条方向管线：方向标记原样继承（不重新猜测），
    画布交换规则与大图完全一致。先按最长边等比缩小存储像素，再保留
    同源 EXIF 方向；显示时由统一读取 + 画布交换得到正确方向。
    """
    record = _record(source)
    orientation = _orientation_of(record)
    width, height = record["width"], record["height"]

    scale = 1.0
    longest = max(width, height)
    if _is_real_int(max_edge) and max_edge > 0 and longest > max_edge:
        scale = max_edge / longest
    if scale < 1.0:
        thumb_w = max(1, int(width * scale))
        thumb_h = max(1, int(height * scale))
    else:
        thumb_w, thumb_h = width, height

    thumb = {
        "width": thumb_w,
        "height": thumb_h,
        "exif": dict(record["exif"]),
    }
    # 同源保证：缩略图方向必须与大图完全一致
    thumb["exif"][ORIENTATION_TAG] = orientation
    return thumb


# ---------------------------------------------------------------------------
# 管线辅助函数
# ---------------------------------------------------------------------------

def load_exiforient(source=None):
    """把外部载荷加载为标准图像记录。

    接受 dict 载荷、裸 EXIF dict、整数方向种子或 None；输出保证含
    width/height/exif 三个键，方向值经统一读取归一化，不修改入参。
    """
    record = _record(source)
    orientation = _orientation_of(record)
    exif = dict(record["exif"])
    exif.pop(ORIENTATION_TAG_ALT, None)
    if orientation != DEFAULT_ORIENTATION:
        exif[ORIENTATION_TAG] = orientation
    else:
        exif.pop(ORIENTATION_TAG, None)
    record["exif"] = exif
    return record


def build_exiforient(source=None):
    """构建方向处理计划：方向、旋转角度、是否交换宽高、显示画布尺寸。"""
    record = load_exiforient(source)
    orientation = _orientation_of(record)
    display_w, display_h = _swapped_dimensions(
        record["width"], record["height"], orientation
    )
    return {
        "orientation": orientation,
        "rotation": ROTATION_DEGREES[orientation],
        "swap": orientation in SWAP_ORIENTATIONS,
        "width": display_w,
        "height": display_h,
        "pixel_width": record["width"],
        "pixel_height": record["height"],
        "exif": dict(record["exif"]),
    }


def render_exiforient(source=None):
    """渲染为正向图像：烘焙旋转后的像素尺寸，并清除方向标记。

    渲染结果方向恒为 1，对其再次渲染是恒等操作（不会二次旋转）。
    """
    plan = build_exiforient(source)
    return {
        "width": plan["width"],
        "height": plan["height"],
        "exif": exo_clear_tag(plan["exif"]),
    }


def validate_exiforient(source=None):
    """校验图像记录，返回问题代码列表；空列表表示通过。"""
    problems = []
    record = _record(source)

    if not _is_real_int(record["width"]) or record["width"] < 0:
        problems.append("width-invalid")
    if not _is_real_int(record["height"]) or record["height"] < 0:
        problems.append("height-invalid")

    exif = record["exif"]
    raw = exif.get(ORIENTATION_TAG, exif.get(ORIENTATION_TAG_ALT))
    if raw is None:
        problems.append("orientation-missing")
    elif not _is_real_int(raw) or raw not in VALID_ORIENTATIONS:
        problems.append("orientation-invalid")

    orientation = _orientation_of(record)
    display_w, display_h = _swapped_dimensions(
        record["width"], record["height"], orientation
    )
    # 记录若自带渲染尺寸，必须与画布交换规则一致
    if "render_width" in record and record["render_width"] != display_w:
        problems.append("canvas-not-swapped")
    if "render_height" in record and record["render_height"] != display_h:
        problems.append("canvas-not-swapped")
    return problems


def metrics_exiforient(images=None):
    """汇总一批图像的方向指标。"""
    if images is None:
        images = []
    if not isinstance(images, (list, tuple)):
        images = [images]

    by_orientation = {}
    missing = 0
    invalid = 0
    swapped = 0
    for item in images:
        record = _record(item)
        exif = record["exif"]
        raw = exif.get(ORIENTATION_TAG, exif.get(ORIENTATION_TAG_ALT))
        if raw is None:
            missing += 1
        elif not _is_real_int(raw) or raw not in VALID_ORIENTATIONS:
            invalid += 1
        orientation = _orientation_of(record)
        by_orientation[orientation] = by_orientation.get(orientation, 0) + 1
        if orientation in SWAP_ORIENTATIONS:
            swapped += 1

    return {
        "total": len(images),
        "missing": missing,
        "invalid": invalid,
        "swapped": swapped,
        "by_orientation": by_orientation,
    }


def audit_exiforient(images=None):
    """审计批量图像中的方向类缺陷，返回发现项列表，空列表表示无缺陷。"""
    if images is None:
        images = []
    if not isinstance(images, (list, tuple)):
        images = [images]

    findings = []
    for index, item in enumerate(images):
        record = _record(item)
        exif = record["exif"]
        raw = exif.get(ORIENTATION_TAG, exif.get(ORIENTATION_TAG_ALT))

        if raw is None:
            findings.append({"index": index, "code": "orientation-missing",
                             "detail": "EXIF 无方向标记，已回落默认方向 1"})
        elif not _is_real_int(raw) or raw not in VALID_ORIENTATIONS:
            findings.append({"index": index, "code": "orientation-invalid",
                             "detail": "方向字段不可信: %r" % (raw,)})

        # 已保存却仍带方向标记：下次打开会再转一次
        if record.get("saved") and raw is not None:
            findings.append({"index": index, "code": "stale-tag-after-save",
                             "detail": "保存后未清除方向标记"})

        # 已上传但服务端记录丢了方向：缩略图会与服务端返回不一致
        if record.get("server_uploaded") and raw is None and \
                _orientation_of(record.get("local", record)) != DEFAULT_ORIENTATION:
            findings.append({"index": index, "code": "server-stripped",
                             "detail": "服务端剥离了 EXIF 方向标记"})

        # 缩略图与大图不同源
        thumb = record.get("thumbnail")
        if isinstance(thumb, dict) and \
                _orientation_of(thumb) != _orientation_of(record):
            findings.append({"index": index, "code": "thumb-mismatch",
                             "detail": "缩略图方向与大图不一致"})

        for problem in validate_exiforient(record):
            if problem == "canvas-not-swapped":
                findings.append({"index": index, "code": "canvas-not-swapped",
                                 "detail": "旋转后画布宽高未交换"})
    return findings


def fallback_exiforient(source=None):
    """不可信输入的安全兜底：永远返回正向、可用的图像记录，不抛异常。"""
    try:
        record = _record(source)
    except Exception:  # pragma: no cover - _record 本身已不抛，这里做双保险
        return {"width": 1, "height": 1, "exif": {}}

    width = record["width"] if _is_real_int(record["width"]) and record["width"] > 0 else 1
    height = record["height"] if _is_real_int(record["height"]) and record["height"] > 0 else 1
    return {"width": width, "height": height, "exif": {}}


def determinism_exiforient(source=None, runs=3):
    """确定性验证：同一条渲染管线重复执行多次，结果必须逐字节相等。

    同时验证幂等性：对渲染结果再渲染一次保持不变（不会二次旋转）。
    返回稳定的渲染记录。
    """
    first = render_exiforient(source)
    for _ in range(max(1, runs) - 1):
        repeated = render_exiforient(source)
        if repeated != first:
            raise AssertionError("方向管线不确定：重复渲染结果不一致")
    if render_exiforient(first) != first:
        raise AssertionError("渲染不幂等：正向图像被再次旋转")
    return {"record": first, "runs": max(1, runs), "stable": True}


def replay_exiforient(events=None):
    """重放一串编辑/保存/上传事件，返回最终记录与轨迹。

    支持的事件：
      {"op": "load", "image": ...}   加载为标准记录
      {"op": "rotate", "times": n}   顺时针旋转 90°（可重复 n 次）
      {"op": "save"}                 保存：烘焙像素并清除方向标记
      {"op": "upload", "server": ...} 上传：模拟服务端剥离后按结果对齐
      {"op": "thumbnail"}            生成同源缩略图
    整数输入会被视为方向种子，自动包一条 load 事件。
    """
    if events is None:
        events = []
    if not isinstance(events, (list, tuple)):
        events = [{"op": "load", "image": events}]

    record = fallback_exiforient(None)
    trace = []
    for event in events:
        if not isinstance(event, dict):
            event = {"op": "load", "image": event}
        op = event.get("op", "load")

        if op == "load":
            record = load_exiforient(event.get("image", record))
        elif op == "rotate":
            orientation = _orientation_of(record)
            for _ in range(max(1, int(event.get("times", 1)))):
                orientation = ROTATE_90_CW[orientation]
            exif = dict(record["exif"])
            exif.pop(ORIENTATION_TAG_ALT, None)
            exif[ORIENTATION_TAG] = orientation
            record = {"width": record["width"], "height": record["height"],
                      "exif": exif}
        elif op == "save":
            record = render_exiforient(record)
        elif op == "upload":
            stripped = _record(record)
            stripped["exif"] = {}  # 模拟服务端剥离 EXIF
            record = exo_server_align(record, stripped)
        elif op == "thumbnail":
            record = exo_thumb_same(record)
        else:
            continue

        trace.append({
            "op": op,
            "orientation": _orientation_of(record),
            "width": record["width"],
            "height": record["height"],
        })

    return {"final": record, "trace": trace, "events": len(events)}
