"""Offline 1:1 Classic WinCC HMI XML -> High-DPI PNG Visual Renderer & Automated Layout Linter.

Renders any TIA Portal V16 Classic WinCC Comfort/Basic `Hmi.Screen.Screen` XML directly into
pixel-accurate PNG previews (idle, active, or stacked idle+active comparison) using Pillow,
and runs automated layout linting (out-of-bounds, motion overflow, text clipping, interactive
overlap, WCAG contrast, Circle/IOField invariants) BEFORE disconnecting MCP or importing into TIA.

CLI usage:
    python -m tia_core.hmi_preview --xml build/HMI_Screen_xxx.xml --out build/preview_xxx.png
    python -m tia_core.hmi_preview --xml build/HMI_Screen_xxx.xml --mode both --scale 2 --json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

_FONT_CANDIDATES_BOLD = (
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)
_FONT_CANDIDATES_REG = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simsun.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)

_FONT_CACHE: dict[tuple[bool, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def _get_font(pt_size: int, bold: bool = True, scale: float = 1.0) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    # WinCC Comfort uses 96 DPI points: ~1.333 px per pt (slightly trimmed to match GDI SimSun metrics)
    px_size = max(8, int(round(pt_size * 1.25 * scale)))
    key = (bold, px_size)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    candidates = _FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES_REG
    for path in candidates:
        if Path(path).is_file():
            font = ImageFont.truetype(path, px_size)
            _FONT_CACHE[key] = font
            return font
    font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def parse_rgb(text: str | None, default: tuple[int, int, int] = (200, 200, 200)) -> tuple[int, int, int]:
    if not text:
        return default
    nums = [int(x.strip()) for x in text.split(",") if x.strip().lstrip("-").isdigit()]
    if len(nums) >= 3:
        return (max(0, min(255, nums[0])), max(0, min(255, nums[1])), max(0, min(255, nums[2])))
    return default


def _rel_luminance(rgb: tuple[int, int, int]) -> float:
    def _lin(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(rgb[0]) + 0.7152 * _lin(rgb[1]) + 0.0722 * _lin(rgb[2])


def contrast_ratio(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
    l1, l2 = _rel_luminance(c1), _rel_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _extract_ml_text(item: ET.Element, comp_name: str) -> str:
    ml = item.find(f"./ObjectList/MultilingualText[@CompositionName='{comp_name}']")
    if ml is None:
        return ""
    text_el = ml.find("./ObjectList/MultilingualTextItem/AttributeList/Text")
    if text_el is None:
        return ""
    paragraphs = text_el.findall(".//p")
    if paragraphs:
        lines = ["".join(p.itertext()) for p in paragraphs]
        return "\n".join(lines).strip()
    return (text_el.text or "").strip()


def _extract_font_meta(item: ET.Element) -> tuple[int, bool]:
    fi = item.find(
        "./ObjectList/Hmi.Globalization.MultiLingualFont"
        "/ObjectList/Hmi.Globalization.FontItem/AttributeList"
    )
    if fi is None:
        return (10, True)
    size_txt = (fi.findtext("FontSize") or "10").strip()
    style_txt = (fi.findtext("FontStyle") or "Bold").strip().lower()
    size = int(size_txt) if size_txt.isdigit() else 10
    return (size, "bold" in style_txt)


def _sample_io_value(fmt: str) -> str:
    """Turn a WinCC FormatPattern (e.g. '99', '999', '9999.99') into a realistic sample display string."""
    f = fmt.strip() or "99"
    if "." in f:
        left, right = f.split(".", 1)
        left_digits = sum(1 for ch in left if ch == "9")
        right_digits = sum(1 for ch in right if ch == "9")
        prefix = "12" if left_digits >= 2 else "8"
        frac = ("5" + "0" * (right_digits - 1)) if right_digits > 0 else ""
        return f"{prefix}.{frac}" if frac else prefix
    digits = sum(1 for ch in f if ch == "9")
    if digits <= 1:
        return "5"
    if digits == 2:
        return "25"
    if digits == 3:
        return "100"
    return "1234"[:digits]


@dataclass
class WidgetInfo:
    kind: str
    name: str
    left: int
    top: int
    width: int
    height: int
    back_color: tuple[int, int, int]
    fore_color: tuple[int, int, int]
    border_color: tuple[int, int, int]
    border_width: int
    back_fill_style: str
    corner_radius: int
    align_h: str
    align_v: str
    font_size: int
    font_bold: bool
    mode: str
    fmt: str
    field_length: int
    radius: int
    text_main: str
    text_on: str
    bar_orientation: str
    bar_back: tuple[int, int, int]
    vis_tag: str | None
    vis_range: tuple[int, int] | None
    vis_visible: bool
    range_tag: str | None
    range_states: list[tuple[int, int, tuple[int, int, int], tuple[int, int, int]]]
    move_h: tuple[str, int] | None  # (tag, x_delta)
    move_v: tuple[str, int] | None  # (tag, y_delta)
    bound_tags: list[str]
    text_list: str = ""
    caption: str = ""
    thumb_color: tuple[int, int, int] = (49, 52, 74)
    min_val: int = 0
    max_val: int = 100


def _parse_widget(item: ET.Element) -> WidgetInfo:
    al = item.find("AttributeList")
    assert al is not None
    kind = item.tag
    name = (al.findtext("ObjectName") or "").strip()
    left = int(al.findtext("Left") or "0")
    top = int(al.findtext("Top") or "0")
    width = int(al.findtext("Width") or "0")
    height = int(al.findtext("Height") or "0")
    back_color = parse_rgb(al.findtext("BackColor"), (240, 240, 240))
    fore_color = parse_rgb(al.findtext("ForeColor"), (15, 23, 42))
    border_color = parse_rgb(al.findtext("BorderColor"), (100, 116, 139))
    border_width = int(al.findtext("BorderWidth") or "0")
    back_fill_style = (al.findtext("BackFillStyle") or "Solid").strip()
    rc_w = int(al.findtext("RoundCornerWidth") or al.findtext("CornerRadius") or "0")
    align_h = (al.findtext("HorizontalAlignment") or ("Center" if kind == "Hmi.Screen.Button" else "Left")).strip()
    align_v = (al.findtext("VerticalAlignment") or "Middle").strip()
    font_size, font_bold = _extract_font_meta(item)
    mode = (al.findtext("Mode") or "").strip()
    fmt = (al.findtext("FormatPattern") or "").strip()
    field_length = int(al.findtext("FieldLength") or "-1")
    radius = int(al.findtext("Radius") or "-1")
    bar_orientation = (al.findtext("BarOrientation") or "Right").strip()
    bar_back = parse_rgb(al.findtext("BarBackColor"), back_color)
    thumb_color = parse_rgb(al.findtext("ThumbBackColor"), (49, 52, 74))
    min_val = int(al.findtext("MinimumValue") or "0")
    max_val = int(al.findtext("MaximumValue") or "100")
    text_list = (item.findtext("./LinkList/TextList/Name") or "").strip()
    caption = _extract_ml_text(item, "Caption") if kind == "Hmi.Screen.Slider" else ""

    text_main = ""
    text_on = ""
    if kind == "Hmi.Screen.TextField":
        text_main = _extract_ml_text(item, "Text")
    elif kind == "Hmi.Screen.Button":
        text_main = _extract_ml_text(item, "TextOff")
        text_on = _extract_ml_text(item, "TextOn")

    vis_tag: str | None = None
    vis_range: tuple[int, int] | None = None
    vis_visible = True
    vis = item.find("./ObjectList/Hmi.Dynamic.VisibilityAnimation")
    if vis is not None:
        vis_tag = (vis.findtext("./ObjectList/Hmi.Dynamic.TagElementTrigger/LinkList/Tag/Name") or "").strip() or None
        lo = int(vis.findtext("./AttributeList/RangeStart") or "1")
        hi = int(vis.findtext("./AttributeList/RangeEnd") or "1")
        vis_range = (lo, hi)
        vis_visible = (vis.findtext("./AttributeList/Visible") or "true").strip().lower() == "true"

    range_tag: str | None = None
    range_states: list[tuple[int, int, tuple[int, int, int], tuple[int, int, int]]] = []
    ranim = item.find("./ObjectList/Hmi.Dynamic.RangeAppearanceAnimation")
    if ranim is not None:
        range_tag = (ranim.findtext("./ObjectList/Hmi.Dynamic.TagElementTrigger/LinkList/Tag/Name") or "").strip() or None
        for rng in ranim.findall("./ObjectList/Hmi.Dynamic.Range"):
            r_lo = int(rng.findtext("./AttributeList/LowerLimit") or "0")
            r_hi = int(rng.findtext("./AttributeList/UpperLimit") or "0")
            r_bg = parse_rgb(rng.findtext("./AttributeList/BackColor"), back_color)
            r_fg = parse_rgb(rng.findtext("./AttributeList/ForeColor"), fore_color)
            range_states.append((r_lo, r_hi, r_bg, r_fg))

    move_h: tuple[str, int] | None = None
    hmov = item.find("./ObjectList/Hmi.Dynamic.HorizontalMovementAnimation")
    if hmov is not None:
        mtag = (hmov.findtext("./ObjectList/Hmi.Dynamic.TagElementTrigger/LinkList/Tag/Name") or "").strip()
        xd = int(hmov.findtext("./AttributeList/XDelta") or "0")
        move_h = (mtag, xd)

    move_v: tuple[str, int] | None = None
    vmov = item.find("./ObjectList/Hmi.Dynamic.VerticalMovementAnimation")
    if vmov is not None:
        mtag = (vmov.findtext("./ObjectList/Hmi.Dynamic.TagElementTrigger/LinkList/Tag/Name") or "").strip()
        yd = int(vmov.findtext("./AttributeList/YDelta") or "0")
        move_v = (mtag, yd)

    bound_tags: list[str] = []
    for el in item.findall(".//LinkList/Tag/Name"):
        if el.text and el.text.strip():
            bound_tags.append(el.text.strip())
    for param in item.findall(".//Hmi.Event.FunctionListEntryParameter"):
        if (param.findtext("./AttributeList/Name") or "").strip() == "Tag":
            val_el = param.find("./LinkList/Value/Name")
            if val_el is not None and val_el.text and val_el.text.strip():
                bound_tags.append(val_el.text.strip())

    return WidgetInfo(
        kind=kind,
        name=name,
        left=left,
        top=top,
        width=width,
        height=height,
        back_color=back_color,
        fore_color=fore_color,
        border_color=border_color,
        border_width=border_width,
        back_fill_style=back_fill_style,
        corner_radius=rc_w,
        align_h=align_h,
        align_v=align_v,
        font_size=font_size,
        font_bold=font_bold,
        mode=mode,
        fmt=fmt,
        field_length=field_length,
        radius=radius,
        text_main=text_main,
        text_on=text_on,
        bar_orientation=bar_orientation,
        bar_back=bar_back,
        vis_tag=vis_tag,
        vis_range=vis_range,
        vis_visible=vis_visible,
        range_tag=range_tag,
        range_states=range_states,
        move_h=move_h,
        move_v=move_v,
        bound_tags=bound_tags,
        text_list=text_list,
        caption=caption,
        thumb_color=thumb_color,
        min_val=min_val,
        max_val=max_val,
    )


def load_hmi_screen(xml_path: Path) -> tuple[dict[str, Any], list[WidgetInfo], str]:
    raw_text = Path(xml_path).read_text(encoding="utf-8")
    root = ET.fromstring(raw_text)
    screen = root.find("Hmi.Screen.Screen")
    if screen is None:
        raise ValueError(f"No <Hmi.Screen.Screen> found in {xml_path}")
    al = screen.find("AttributeList")
    assert al is not None
    width = int(al.findtext("Width") or "800")
    height = int(al.findtext("Height") or "480")
    name = (al.findtext("Name") or "").strip()
    back_color = parse_rgb(al.findtext("BackColor"), (235, 240, 246))

    widgets: list[WidgetInfo] = []
    for layer in screen.findall("./ObjectList/Hmi.Screen.ScreenLayer"):
        ol = layer.find("ObjectList")
        if ol is None:
            continue
        for item in ol:
            if item.tag.startswith("Hmi.Screen."):
                widgets.append(_parse_widget(item))

    meta = {
        "name": name,
        "width": width,
        "height": height,
        "back_color": back_color,
        "total_items": len(widgets),
    }
    return meta, widgets, raw_text


def _rects_overlap(a: WidgetInfo, b: WidgetInfo) -> bool:
    return not (
        a.left + a.width <= b.left
        or b.left + b.width <= a.left
        or a.top + a.height <= b.top
        or b.top + b.height <= a.top
    )


def _mutually_exclusive_vis(a: WidgetInfo, b: WidgetInfo) -> bool:
    if a.vis_tag and b.vis_tag and a.vis_tag == b.vis_tag and a.vis_range and b.vis_range:
        return a.vis_range[1] < b.vis_range[0] or b.vis_range[1] < a.vis_range[0]
    return False


def lint_hmi_screen(
    xml_path: Path,
    *,
    tag_whitelist: set[str] | None = None,
) -> dict[str, Any]:
    """Run offline geometry, invariant, text-clipping, interactive-overlap, and contrast lints."""
    meta, widgets, raw_text = load_hmi_screen(xml_path)
    w_scr, h_scr = meta["width"], meta["height"]
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    if "&lt;body&gt;" in raw_text or "&lt;p&gt;" in raw_text:
        errors.append({"code": "escaped_rich_text", "detail": "XML contains escaped '&lt;body&gt;' or '&lt;p&gt;'"})
    if "ns0:" in raw_text or "xmlns:ns0=" in raw_text:
        errors.append({"code": "ns0_pollution", "detail": "XML contains ElementTree 'ns0:' namespace prefix"})

    # Check ID uniqueness across whole XML
    root = ET.fromstring(raw_text)
    ids = [el.attrib["ID"] for el in root.iter() if "ID" in el.attrib]
    if len(ids) != len(set(ids)):
        errors.append({"code": "duplicate_id", "detail": f"Duplicate XML IDs detected (total={len(ids)}, unique={len(set(ids))})"})

    # Measurement canvas for exact 1x text bbox metrics
    dummy_img = Image.new("RGB", (1, 1))
    dummy_draw = ImageDraw.Draw(dummy_img)

    seen_names: set[str] = set()
    all_tags: set[str] = set()
    interactive: list[WidgetInfo] = []

    for w in widgets:
        all_tags.update(w.bound_tags)
        if not w.name or w.name in seen_names:
            errors.append({"code": "duplicate_name", "widget": w.name, "detail": f"Duplicate or empty ObjectName: {w.name!r}"})
        seen_names.add(w.name)

        if tag_whitelist is not None:
            for t in w.bound_tags:
                if t not in tag_whitelist:
                    errors.append({"code": "unknown_tag", "widget": w.name, "tag": t, "detail": f"Tag {t!r} not in HMI whitelist"})

        # Bounds check
        if w.left < 0 or w.top < 0 or w.width <= 0 or w.height <= 0 or (w.left + w.width) > w_scr or (w.top + w.height) > h_scr:
            errors.append({
                "code": "out_of_bounds",
                "widget": w.name,
                "rect": [w.left, w.top, w.width, w.height],
                "detail": f"Exceeds screen {w_scr}x{h_scr}",
            })

        if w.move_h is not None:
            xend = w.left + w.move_h[1]
            if xend < 0 or (xend + w.width) > w_scr:
                errors.append({
                    "code": "motion_out_of_bounds",
                    "widget": w.name,
                    "detail": f"Horizontal travel xend={xend}, right={xend + w.width} exceeds {w_scr}",
                })
        if w.move_v is not None:
            yend = w.top + w.move_v[1]
            if yend < 0 or (yend + w.height) > h_scr:
                errors.append({
                    "code": "motion_out_of_bounds",
                    "widget": w.name,
                    "detail": f"Vertical travel yend={yend}, bottom={yend + w.height} exceeds {h_scr}",
                })

        # Type-specific invariants
        if w.kind == "Hmi.Screen.Circle":
            if w.width != w.height or w.radius != w.width // 2:
                errors.append({
                    "code": "circle_invariant",
                    "widget": w.name,
                    "detail": f"W={w.width}, H={w.height}, Radius={w.radius} (expected W==H and Radius==W//2)",
                })
        elif w.kind == "Hmi.Screen.IOField":
            if w.field_length != len(w.fmt):
                errors.append({
                    "code": "iofield_length",
                    "widget": w.name,
                    "detail": f"FieldLength={w.field_length} != len(FormatPattern={w.fmt!r})",
                })
            if w.mode != "Output":
                interactive.append(w)
        elif w.kind == "Hmi.Screen.Button":
            if not w.text_main or not w.text_on:
                errors.append({"code": "button_empty_text", "widget": w.name, "detail": "TextOff and TextOn must both be non-empty"})
            interactive.append(w)
        elif w.kind == "Hmi.Screen.SymbolicIOField":
            if not w.text_list:
                errors.append({"code": "missing_text_list", "widget": w.name, "detail": "SymbolicIOField missing LinkList/TextList"})
            if w.mode != "Output":
                interactive.append(w)
        elif w.kind == "Hmi.Screen.Slider":
            interactive.append(w)

        # Text clipping check on TextField / Button / IOField
        sample_txt = ""
        if w.kind == "Hmi.Screen.TextField":
            sample_txt = w.text_main
        elif w.kind == "Hmi.Screen.Button":
            sample_txt = w.text_main if len(w.text_main) >= len(w.text_on) else w.text_on
        elif w.kind == "Hmi.Screen.IOField":
            sample_txt = _sample_io_value(w.fmt)

        if sample_txt:
            font = _get_font(w.font_size, bold=w.font_bold, scale=1.0)
            bb = dummy_draw.multiline_textbbox((0, 0), sample_txt, font=font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            inner_w = max(1, w.width - 2 * w.border_width)
            inner_h = max(1, w.height - 2 * w.border_width)
            if tw > inner_w + 4 or th > inner_h + 4:
                warnings.append({
                    "code": "text_clipping",
                    "widget": w.name,
                    "text": sample_txt,
                    "measured_px": [tw, th],
                    "box_px": [inner_w, inner_h],
                    "detail": f"Text {sample_txt!r} ({tw}x{th}px) may clip inside {inner_w}x{inner_h}px",
                })

        # Contrast check on opaque text-bearing widgets
        if w.kind in ("Hmi.Screen.Button", "Hmi.Screen.IOField") or (
            w.kind == "Hmi.Screen.TextField" and w.back_fill_style == "Solid" and w.text_main
        ):
            cr = contrast_ratio(w.fore_color, w.back_color)
            if cr < 2.2:
                warnings.append({
                    "code": "low_contrast",
                    "widget": w.name,
                    "contrast": round(cr, 2),
                    "detail": f"Low contrast ratio {cr:.2f} between fore={w.fore_color} and back={w.back_color}",
                })

    # Check overlapping interactive widgets (buttons / writable IOFields)
    for i in range(len(interactive)):
        for j in range(i + 1, len(interactive)):
            a, b = interactive[i], interactive[j]
            if _rects_overlap(a, b) and not _mutually_exclusive_vis(a, b):
                warnings.append({
                    "code": "interactive_overlap",
                    "widgets": [a.name, b.name],
                    "detail": f"Interactive controls {a.name!r} and {b.name!r} overlap without mutually-exclusive visibility",
                })

    return {
        "ok": len(errors) == 0,
        "screen": {
            "name": meta["name"],
            "width": w_scr,
            "height": h_scr,
            "total_items": meta["total_items"],
            "unique_tags": len(all_tags),
        },
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }


def _draw_dashed_rect(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    color: tuple[int, int, int],
    width: int = 2,
    dash: int = 6,
) -> None:
    x0, y0, x1, y1 = box
    for x in range(x0, x1, dash * 2):
        draw.line([(x, y0), (min(x + dash, x1), y0)], fill=color, width=width)
        draw.line([(x, y1), (min(x + dash, x1), y1)], fill=color, width=width)
    for y in range(y0, y1, dash * 2):
        draw.line([(x0, y), (x0, min(y + dash, y1))], fill=color, width=width)
        draw.line([(x1, y), (x1, min(y + dash, y1))], fill=color, width=width)


def _should_draw_widget(w: WidgetInfo, state: str) -> bool:
    if w.vis_tag is None or w.vis_range is None:
        return True
    lo, hi = w.vis_range
    if state == "idle":
        # Show items visible when tag == 0 (e.g. standby editable inputs, standby badges)
        in_range = lo <= 0 <= hi
        return in_range if w.vis_visible else not in_range
    # Active state: show items visible when tag == 1 (hides 0-only standby labels)
    in_range = lo <= 1 <= hi
    return in_range if w.vis_visible else not in_range


def _resolve_colors(w: WidgetInfo, state: str) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    bg, fg = w.back_color, w.fore_color
    if not w.range_states:
        return bg, fg
    target_val = 0 if state == "idle" else 1
    for lo, hi, r_bg, r_fg in w.range_states:
        if lo <= target_val <= hi:
            return r_bg, r_fg
    return bg, fg


def _render_single_frame(
    meta: dict[str, Any],
    widgets: list[WidgetInfo],
    *,
    state: str = "idle",
    scale: int = 2,
    show_motion: bool = True,
) -> Image.Image:
    w_scr, h_scr = meta["width"], meta["height"]
    img = Image.new("RGB", (w_scr * scale, h_scr * scale), meta["back_color"])
    draw = ImageDraw.Draw(img)

    def sc(v: int) -> int:
        return v * scale

    for w in widgets:
        if not _should_draw_widget(w, state):
            continue

        x0, y0 = sc(w.left), sc(w.top)
        x1, y1 = sc(w.left + w.width) - 1, sc(w.top + w.height) - 1
        bw = max(1, sc(w.border_width)) if w.border_width > 0 else 0
        rad = sc(w.corner_radius)
        bg, fg = _resolve_colors(w, state)

        if w.kind == "Hmi.Screen.Rectangle":
            fill_c = bg if w.back_fill_style == "Solid" else None
            out_c = w.border_color if bw > 0 else None
            if rad > 0:
                draw.rounded_rectangle([x0, y0, x1, y1], radius=rad, fill=fill_c, outline=out_c, width=bw)
            else:
                draw.rectangle([x0, y0, x1, y1], fill=fill_c, outline=out_c, width=bw)
            if show_motion and (w.move_h is not None or w.move_v is not None):
                dx = w.move_h[1] if w.move_h is not None else 0
                dy = w.move_v[1] if w.move_v is not None else 0
                gx0, gy0 = sc(w.left + dx), sc(w.top + dy)
                gx1, gy1 = sc(w.left + dx + w.width) - 1, sc(w.top + dy + w.height) - 1
                _draw_dashed_rect(draw, (gx0, gy0, gx1, gy1), color=(250, 204, 21), width=max(1, scale // 2), dash=4 * scale)

        elif w.kind == "Hmi.Screen.Circle":
            out_c = w.border_color if bw > 0 else None
            draw.ellipse([x0, y0, x1, y1], fill=bg, outline=out_c, width=bw)

        elif w.kind in ("Hmi.Screen.TextField", "Hmi.Screen.Button", "Hmi.Screen.IOField"):
            is_solid = w.back_fill_style == "Solid" or w.kind in ("Hmi.Screen.Button", "Hmi.Screen.IOField")
            fill_c = bg if is_solid else None
            out_c = w.border_color if bw > 0 else None
            if rad > 0:
                draw.rounded_rectangle([x0, y0, x1, y1], radius=rad, fill=fill_c, outline=out_c, width=bw)
            else:
                draw.rectangle([x0, y0, x1, y1], fill=fill_c, outline=out_c, width=bw)

            if w.kind == "Hmi.Screen.TextField":
                txt = w.text_main
            elif w.kind == "Hmi.Screen.Button":
                txt = w.text_on if (state == "active" and w.range_states and w.text_on) else w.text_main
            else:
                txt = _sample_io_value(w.fmt)

            if txt:
                font = _get_font(w.font_size, bold=w.font_bold, scale=scale)
                bb = draw.multiline_textbbox((0, 0), txt, font=font)
                tw, th = bb[2] - bb[0], bb[3] - bb[1]
                pad = sc(4)
                if w.align_h == "Center":
                    tx = x0 + ((x1 - x0 + 1) - tw) // 2 - bb[0]
                elif w.align_h == "Right":
                    tx = x1 - pad - tw - bb[0]
                else:
                    tx = x0 + pad - bb[0]
                if w.align_v == "Top":
                    ty = y0 + sc(2) - bb[1]
                elif w.align_v == "Bottom":
                    ty = y1 - sc(2) - th - bb[1]
                else:
                    ty = y0 + ((y1 - y0 + 1) - th) // 2 - bb[1]
                draw.multiline_text((tx, ty), txt, font=font, fill=fg, align=w.align_h.lower())

        elif w.kind == "Hmi.Screen.Bar":
            out_c = w.border_color if bw > 0 else None
            draw.rounded_rectangle([x0, y0, x1, y1], radius=rad, fill=w.bar_back, outline=out_c, width=bw)
            ratio = 0.68 if state == "active" else 0.35
            inner_x0, inner_y0 = x0 + bw + scale, y0 + bw + scale
            inner_x1, inner_y1 = x1 - bw - scale, y1 - bw - scale
            iw, ih = max(1, inner_x1 - inner_x0), max(1, inner_y1 - inner_y0)
            if w.bar_orientation == "Right":
                draw.rectangle([inner_x0, inner_y0, inner_x0 + int(iw * ratio), inner_y1], fill=fg)
            elif w.bar_orientation == "Left":
                draw.rectangle([inner_x1 - int(iw * ratio), inner_y0, inner_x1, inner_y1], fill=fg)
            elif w.bar_orientation == "Up":
                draw.rectangle([inner_x0, inner_y1 - int(ih * ratio), inner_x1, inner_y1], fill=fg)
            else:
                draw.rectangle([inner_x0, inner_y0, inner_x1, inner_y0 + int(ih * ratio)], fill=fg)

        elif w.kind == "Hmi.Screen.SymbolicIOField":
            out_c = w.border_color if bw > 0 else None
            draw.rounded_rectangle([x0, y0, x1, y1], radius=rad, fill=bg, outline=out_c, width=bw)
            drop_w = min(sc(22), max(sc(14), (x1 - x0) // 5))
            dx0 = x1 - bw - drop_w
            draw.rectangle([dx0, y0 + bw, x1 - bw, y1 - bw], fill=(226, 232, 240))
            draw.line([(dx0, y0 + bw), (dx0, y1 - bw)], fill=w.border_color, width=max(1, scale))
            # Draw crisp dropdown triangle ▼
            cx = (dx0 + x1 - bw) // 2
            cy = (y0 + y1) // 2
            tri = sc(4)
            draw.polygon([(cx - tri, cy - tri // 2), (cx + tri, cy - tri // 2), (cx, cy + tri)], fill=(51, 65, 85))
            label_txt = w.text_list or "模式选择"
            font = _get_font(w.font_size, bold=w.font_bold, scale=scale)
            bb = draw.textbbox((0, 0), label_txt, font=font)
            th = bb[3] - bb[1]
            ty = y0 + ((y1 - y0 + 1) - th) // 2 - bb[1]
            draw.text((x0 + bw + sc(6) - bb[0], ty), label_txt, font=font, fill=fg)

        elif w.kind == "Hmi.Screen.Slider":
            out_c = w.border_color if bw > 0 else None
            draw.rounded_rectangle([x0, y0, x1, y1], radius=rad, fill=bg, outline=out_c, width=bw)
            ratio = 0.65 if state == "active" else 0.30
            pad = bw + sc(6)
            cap_h = sc(16) if w.caption else 0
            val_h = sc(18)
            tx0, ty0 = x0 + pad, y0 + pad + cap_h
            tx1, ty1 = x1 - pad, y1 - pad - val_h
            if w.caption:
                cfont = _get_font(9, bold=True, scale=scale)
                cbb = draw.textbbox((0, 0), w.caption, font=cfont)
                draw.text((x0 + ((x1 - x0) - (cbb[2] - cbb[0])) // 2, y0 + bw + sc(2)), w.caption, font=cfont, fill=(51, 65, 85))
            if w.bar_orientation in ("Up", "Down"):
                track_w = max(sc(10), (tx1 - tx0) // 4)
                mx = (tx0 + tx1) // 2
                draw.rectangle([mx - track_w // 2, ty0, mx + track_w // 2, ty1], fill=w.bar_back)
                fill_h = int((ty1 - ty0) * ratio)
                thumb_y = (ty1 - fill_h) if w.bar_orientation == "Up" else (ty0 + fill_h)
                if w.bar_orientation == "Up":
                    draw.rectangle([mx - track_w // 2, thumb_y, mx + track_w // 2, ty1], fill=fg)
                else:
                    draw.rectangle([mx - track_w // 2, ty0, mx + track_w // 2, thumb_y], fill=fg)
                th_h = sc(10)
                th_w = min(tx1 - tx0, track_w + sc(16))
                draw.rounded_rectangle(
                    [mx - th_w // 2, thumb_y - th_h // 2, mx + th_w // 2, thumb_y + th_h // 2],
                    radius=sc(2),
                    fill=w.thumb_color,
                    outline=(255, 255, 255),
                    width=max(1, scale // 2),
                )
            else:
                track_h = max(sc(10), (ty1 - ty0) // 4)
                my = (ty0 + ty1) // 2
                draw.rectangle([tx0, my - track_h // 2, tx1, my + track_h // 2], fill=w.bar_back)
                fill_w = int((tx1 - tx0) * ratio)
                thumb_x = (tx0 + fill_w) if w.bar_orientation == "Right" else (tx1 - fill_w)
                if w.bar_orientation == "Right":
                    draw.rectangle([tx0, my - track_h // 2, thumb_x, my + track_h // 2], fill=fg)
                else:
                    draw.rectangle([thumb_x, my - track_h // 2, tx1, my + track_h // 2], fill=fg)
                th_w = sc(10)
                th_h = min(ty1 - ty0, track_h + sc(16))
                draw.rounded_rectangle(
                    [thumb_x - th_w // 2, my - th_h // 2, thumb_x + th_w // 2, my + th_h // 2],
                    radius=sc(2),
                    fill=w.thumb_color,
                    outline=(255, 255, 255),
                    width=max(1, scale // 2),
                )
            cur_val = int(round(w.min_val + (w.max_val - w.min_val) * ratio))
            vfont = _get_font(10, bold=True, scale=scale)
            vtxt = str(cur_val)
            vbb = draw.textbbox((0, 0), vtxt, font=vfont)
            draw.text((x0 + ((x1 - x0) - (vbb[2] - vbb[0])) // 2, y1 - val_h - bw), vtxt, font=vfont, fill=(15, 23, 42))

    return img


def render_hmi_preview(
    xml_path: Path,
    out_png: Path,
    *,
    mode: str = "both",
    scale: int = 2,
    show_motion: bool = True,
    tag_whitelist: set[str] | None = None,
) -> dict[str, Any]:
    """Render Classic WinCC HMI XML to PNG and return structured lint + render metadata."""
    if mode not in ("idle", "active", "both"):
        raise ValueError(f"Unsupported preview mode: {mode!r} (choose 'idle', 'active', or 'both')")

    xml_path = Path(xml_path)
    out_png = Path(out_png)
    meta, widgets, _ = load_hmi_screen(xml_path)
    lint = lint_hmi_screen(xml_path, tag_whitelist=tag_whitelist)

    if mode in ("idle", "active"):
        final_img = _render_single_frame(meta, widgets, state=mode, scale=scale, show_motion=show_motion)
    else:
        img_idle = _render_single_frame(meta, widgets, state="idle", scale=scale, show_motion=show_motion)
        img_active = _render_single_frame(meta, widgets, state="active", scale=scale, show_motion=show_motion)
        hdr_h = 26 * scale
        gap = 10 * scale
        total_w = img_idle.width
        total_h = hdr_h + img_idle.height + gap + hdr_h + img_active.height
        final_img = Image.new("RGB", (total_w, total_h), (18, 22, 33))
        draw = ImageDraw.Draw(final_img)
        hdr_font = _get_font(10, bold=True, scale=scale)
        w_s, h_s = meta["width"], meta["height"]
        label_top = (
            f"PREVIEW [IDLE / 待机态]  {meta['name']} ({w_s}x{h_s})  |  "
            f"Items={meta['total_items']}  Errors={lint['error_count']}  Warnings={lint['warning_count']}"
        )
        label_bot = (
            f"PREVIEW [ACTIVE / 运行与显隐态]  {meta['name']} ({w_s}x{h_s})  |  "
            f"Range=1 & Conditional Overlays + Yellow Dashed Motion Bounds"
        )
        draw.rectangle([0, 0, total_w, hdr_h], fill=(30, 41, 59))
        draw.text((10 * scale, 5 * scale), label_top, font=hdr_font, fill=(226, 232, 240))
        final_img.paste(img_idle, (0, hdr_h))

        y2 = hdr_h + img_idle.height + gap
        draw.rectangle([0, y2, total_w, y2 + hdr_h], fill=(30, 41, 59))
        draw.text((10 * scale, y2 + 5 * scale), label_bot, font=hdr_font, fill=(253, 224, 71))
        final_img.paste(img_active, (0, y2 + hdr_h))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    final_img.save(out_png, format="PNG")
    return {
        **lint,
        "mode": mode,
        "scale": scale,
        "preview_png": str(out_png),
        "preview_size": [final_img.width, final_img.height],
    }


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Offline 1:1 Classic WinCC HMI XML -> PNG Preview & Layout Linter")
    parser.add_argument("--xml", type=Path, required=True, help="Path to generated Classic HMI Screen XML")
    parser.add_argument("--out", type=Path, default=None, help="Output PNG path (default: <xml_dir>/<stem>_preview.png)")
    parser.add_argument("--mode", choices=("idle", "active", "both"), default="both", help="Preview state mode")
    parser.add_argument("--scale", type=int, default=2, help="Integer upscale factor (default: 2 -> 1600px wide)")
    parser.add_argument("--no-motion", action="store_true", help="Disable dashed movement-endpoint guides")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON summary")
    args = parser.parse_args(argv)

    out_png = args.out or args.xml.with_name(f"{args.xml.stem}_preview.png")
    result = render_hmi_preview(
        args.xml,
        out_png,
        mode=args.mode,
        scale=args.scale,
        show_motion=not args.no_motion,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        scr = result["screen"]
        print(
            f"[HMI PREVIEW] {result['preview_png']} ({result['preview_size'][0]}x{result['preview_size'][1]}) | "
            f"screen={scr['name']} ({scr['width']}x{scr['height']}), items={scr['total_items']}, "
            f"errors={result['error_count']}, warnings={result['warning_count']}"
        )
        for err in result["errors"]:
            print(f"  [ERROR] {err['code']}: {err.get('widget', '')} {err['detail']}")
        for warn in result["warnings"][:15]:
            print(f"  [WARN]  {warn['code']}: {warn.get('widget', warn.get('widgets', ''))} {warn['detail']}")
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
