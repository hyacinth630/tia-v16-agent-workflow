"""Declarative Classic WinCC HMI (TP700 Comfort / KTP700 Basic PN) XML builder."""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Sequence

from .config import locate_template
from .xml_utils import assert_unique_ids, reassign_hex_ids, serialize_xml_crlf

_REQUIRED_SEEDS = {
    "矩形_1",
    "矩形_2",
    "矩形_3",
    "圆_1",
    "文本域_1",
    "文本域_2",
    "按钮_1",
    "按钮_2",
    "I/O 域_1",
    "I/O 域_2",
    "I/O 域_3",
    "棒图_1",
}


def set_attr(parent: ET.Element, tag: str, value: str | int | bool) -> None:
    attr_list = parent.find("AttributeList")
    if attr_list is None:
        raise ValueError(f"Missing AttributeList on <{parent.tag}>")
    elem = attr_list.find(tag)
    if elem is None:
        raise ValueError(f"Attribute <{tag}> not found on <{parent.tag}>")
    elem.text = ("true" if value else "false") if isinstance(value, bool) else str(value)


def set_rich_text(ml_text_elem: ET.Element, text: str) -> None:
    text_el = ml_text_elem.find("./ObjectList/MultilingualTextItem/AttributeList/Text")
    if text_el is None:
        raise ValueError("MultilingualText missing Text element")
    text_el.clear()
    text_el.text = None
    if text:
        body = ET.SubElement(text_el, "body")
        p = ET.SubElement(body, "p")
        p.text = text


def set_font(item: ET.Element, size: int, style: str = "Bold", family: str = "宋体", culture: str = "zh-CN") -> None:
    font_item = item.find(
        "./ObjectList/Hmi.Globalization.MultiLingualFont"
        "/ObjectList/Hmi.Globalization.FontItem/AttributeList"
    )
    if font_item is None:
        raise ValueError(f"FontItem AttributeList not found on <{item.tag}>")
    for key, val in (("Culture", culture), ("FontFamily", family), ("FontSize", str(size)), ("FontStyle", style)):
        el = font_item.find(key)
        if el is None:
            raise ValueError(f"Font attribute <{key}> not found")
        el.text = val


def configure_range_appearance(
    anim: ET.Element,
    tag_name: str,
    ranges_spec: Sequence[tuple[int, int, str, str]],
) -> None:
    name_el = anim.find("./ObjectList/Hmi.Dynamic.TagElementTrigger/LinkList/Tag/Name")
    if name_el is None:
        raise ValueError("RangeAppearanceAnimation missing Tag/Name")
    name_el.text = tag_name
    ol = anim.find("ObjectList")
    assert ol is not None
    existing = ol.findall("Hmi.Dynamic.Range")
    if not existing:
        raise ValueError("RangeAppearanceAnimation missing prototype Hmi.Dynamic.Range")
    proto = copy.deepcopy(existing[0])
    for old in existing:
        ol.remove(old)
    for lo, hi, bg, fg in ranges_spec:
        rng = copy.deepcopy(proto)
        set_attr(rng, "LowerLimit", lo)
        set_attr(rng, "UpperLimit", hi)
        set_attr(rng, "BackColor", bg)
        set_attr(rng, "ForeColor", fg)
        set_attr(rng, "FlashingType", "No")
        ol.append(rng)


def _set_io_tag(item: ET.Element, tag_name: str) -> None:
    name_el = item.find(
        "./ObjectList/Hmi.Screen.Property/ObjectList/Hmi.Dynamic.TagConnectionDynamic/LinkList/Tag/Name"
    )
    if name_el is None:
        raise ValueError(f"TagConnectionDynamic Tag/Name not found on <{item.tag}>")
    name_el.text = tag_name


def _set_button_texts(btn: ET.Element, text_off: str, text_on: str | None = None) -> None:
    if not text_off or not text_off.strip():
        raise ValueError("Button TextOff must be non-empty")
    eff_on = text_on if (text_on and text_on.strip()) else text_off
    for ml in btn.findall("./ObjectList/MultilingualText"):
        comp = ml.attrib.get("CompositionName")
        if comp == "TextOff":
            set_rich_text(ml, text_off)
        elif comp == "TextOn":
            set_rich_text(ml, eff_on)
        elif comp == "HelpText":
            set_rich_text(ml, "")


def _set_button_event_tags(btn: ET.Element, tag_name: str) -> None:
    # Classic WinCC Button Events use <Value TargetID="@OpenLink"><Name> (NOT <Tag>!)
    vals = btn.findall(
        "./ObjectList/Hmi.Event.Event/ObjectList/Hmi.Event.FunctionListEventHandler"
        "/ObjectList/Hmi.Event.FunctionListEntry/ObjectList/Hmi.Event.FunctionListEntryParameter"
        "/LinkList/Value/Name"
    )
    if not vals:
        raise ValueError("Button missing Event FunctionListEntryParameter Value/Name")
    for el in vals:
        el.text = tag_name


def _load_kitchen_seeds(kitchen_path: Path) -> tuple[dict[str, ET.Element], ET.Element]:
    root = ET.parse(kitchen_path).getroot()
    layer = root.find("./Hmi.Screen.Screen/ObjectList/Hmi.Screen.ScreenLayer")
    if layer is None:
        raise ValueError(f"KitchenSink template missing Hmi.Screen.ScreenLayer: {kitchen_path}")
    items_ol = layer.find("ObjectList")
    if items_ol is None:
        raise ValueError(f"KitchenSink ScreenLayer missing ObjectList: {kitchen_path}")
    seeds: dict[str, ET.Element] = {}
    for item in items_ol:
        name_el = item.find("./AttributeList/ObjectName")
        if name_el is not None and name_el.text:
            seeds[name_el.text.strip()] = item
    missing = _REQUIRED_SEEDS - set(seeds.keys())
    if missing:
        raise ValueError(f"KitchenSink template missing required seed widgets: {sorted(missing)}")
    return seeds, layer


def _load_advanced_seeds(adv_path: Path) -> dict[str, ET.Element]:
    if not adv_path.is_file():
        return {}
    root = ET.parse(adv_path).getroot()
    items_ol = root.find("./Hmi.Screen.Screen/ObjectList/Hmi.Screen.ScreenLayer/ObjectList")
    if items_ol is None:
        return {}
    adv: dict[str, ET.Element] = {}
    for item in items_ol:
        if item.tag == "Hmi.Screen.SymbolicIOField":
            adv["symbolic_io"] = item
        elif item.tag == "Hmi.Screen.Slider":
            adv["slider"] = item
        elif item.tag == "Hmi.Screen.Button":
            # Verify it carries ActivateScreen event
            entries = item.findall(
                "./ObjectList/Hmi.Event.Event/ObjectList/Hmi.Event.FunctionListEventHandler"
                "/ObjectList/Hmi.Event.FunctionListEntry/AttributeList/Name"
            )
            if any((e.text or "").strip() == "ActivateScreen" for e in entries):
                adv["nav_button"] = item
    return adv


class HmiScreenBuilder:
    """Declarative Classic WinCC HMI screen builder preserving real target dimensions and shell."""

    def __init__(
        self,
        base_screen_xml: Path,
        *,
        kitchen_xml: Path | None = None,
        advanced_kitchen_xml: Path | None = None,
        tag_whitelist: set[str] | None = None,
        screen_whitelist: set[str] | None = None,
        back_color: str | None = None,
        workspace_root: Path | None = None,
    ) -> None:
        base_path = Path(base_screen_xml)
        if not base_path.is_file():
            raise FileNotFoundError(
                f"Exported target baseline screen XML not found: {base_path}. "
                "Export the target screen with ExportHmiScreen(exportOptions='WithDefaults') first."
            )
        kitchen_path = (
            Path(kitchen_xml)
            if kitchen_xml is not None
            else locate_template("HMI_Screen_KitchenSink.xml", workspace_root)
        )
        self.seeds, kitchen_layer = _load_kitchen_seeds(kitchen_path)
        try:
            adv_path = (
                Path(advanced_kitchen_xml)
                if advanced_kitchen_xml is not None
                else locate_template("HMI_Screen_Advanced_KitchenSink.xml", workspace_root)
            )
            self.adv_seeds = _load_advanced_seeds(adv_path)
        except FileNotFoundError:
            self.adv_seeds = {}
        self.tag_whitelist = set(tag_whitelist) if tag_whitelist is not None else None
        self.screen_whitelist = set(screen_whitelist) if screen_whitelist is not None else None

        self.root = ET.parse(base_path).getroot()
        screen = self.root.find("Hmi.Screen.Screen")
        if screen is None:
            raise ValueError(f"No <Hmi.Screen.Screen> in {base_path}")
        al = screen.find("AttributeList")
        assert al is not None

        w_txt = (al.findtext("Width") or "").strip()
        h_txt = (al.findtext("Height") or "").strip()
        if not w_txt.isdigit() or not h_txt.isdigit():
            raise ValueError(
                f"Baseline screen XML missing concrete Width/Height ({w_txt!r}x{h_txt!r}); "
                "re-export with exportOptions='WithDefaults'."
            )
        self.width = int(w_txt)
        self.height = int(h_txt)
        self.screen_name = (al.findtext("Name") or "").strip()

        if back_color is not None:
            set_attr(screen, "BackColor", back_color)

        screen_ol = screen.find("ObjectList")
        if screen_ol is None:
            screen_ol = ET.SubElement(screen, "ObjectList")

        layer = screen_ol.find("Hmi.Screen.ScreenLayer")
        if layer is None:
            layer = copy.deepcopy(kitchen_layer)
            layer_ol = layer.find("ObjectList")
            if layer_ol is not None:
                layer_ol.clear()
            screen_ol.insert(0, layer)

        self.items_ol = layer.find("ObjectList")
        if self.items_ol is None:
            self.items_ol = ET.SubElement(layer, "ObjectList")
        self.items_ol.clear()

        self._next_tab_index = 1
        self._seen_names: set[str] = set()

    def _alloc_tab_index(self, explicit: int | None) -> int:
        if explicit is not None:
            if explicit >= self._next_tab_index:
                self._next_tab_index = explicit + 1
            return explicit
        val = self._next_tab_index
        self._next_tab_index += 1
        return val

    def _attach_range_appearance(
        self,
        item: ET.Element,
        tag_name: str,
        ranges_spec: Sequence[tuple[int, int, str, str]],
    ) -> None:
        anim_seed = self.seeds["圆_1"].find("./ObjectList/Hmi.Dynamic.RangeAppearanceAnimation")
        assert anim_seed is not None
        anim = copy.deepcopy(anim_seed)
        configure_range_appearance(anim, tag_name, ranges_spec)
        ol = item.find("ObjectList")
        if ol is None:
            ol = ET.SubElement(item, "ObjectList")
        ol.insert(0, anim)

    def _attach_visibility(
        self,
        item: ET.Element,
        tag_name: str,
        lo: int = 1,
        hi: int = 1,
        visible: bool = True,
    ) -> None:
        vis = item.find("./ObjectList/Hmi.Dynamic.VisibilityAnimation")
        if vis is None:
            vis_seed = self.seeds["文本域_2"].find("./ObjectList/Hmi.Dynamic.VisibilityAnimation")
            assert vis_seed is not None
            vis = copy.deepcopy(vis_seed)
            ol = item.find("ObjectList")
            if ol is None:
                ol = ET.SubElement(item, "ObjectList")
            ol.append(vis)
        set_attr(vis, "RangeStart", lo)
        set_attr(vis, "RangeEnd", hi)
        set_attr(vis, "Visible", visible)
        name_el = vis.find("./ObjectList/Hmi.Dynamic.TagElementTrigger/LinkList/Tag/Name")
        assert name_el is not None
        name_el.text = tag_name

    def add_item(self, elem: ET.Element) -> ET.Element:
        name = (elem.findtext("./AttributeList/ObjectName") or "").strip()
        if not name:
            raise ValueError(f"HMI widget missing ObjectName: <{elem.tag}>")
        if name in self._seen_names:
            raise ValueError(f"Duplicate HMI ObjectName: {name!r}")
        self._seen_names.add(name)
        self.items_ol.append(elem)
        return elem

    # --- 9 KitchenSink Widget Builders ---

    def add_rect(
        self,
        name: str,
        left: int,
        top: int,
        width: int,
        height: int,
        back_color: str,
        *,
        border_color: str = "203, 213, 225",
        border_width: int = 0,
        round_corner: int = 0,
        vis_tag: str | None = None,
        vis_range: tuple[int, int] = (1, 1),
        range_tag: str | None = None,
        range_spec: Sequence[tuple[int, int, str, str]] | None = None,
    ) -> ET.Element:
        el = copy.deepcopy(self.seeds["矩形_1"])
        set_attr(el, "ObjectName", name)
        set_attr(el, "Left", left)
        set_attr(el, "Top", top)
        set_attr(el, "Width", width)
        set_attr(el, "Height", height)
        set_attr(el, "BackColor", back_color)
        set_attr(el, "BackFillStyle", "Solid")
        set_attr(el, "BorderColor", border_color)
        set_attr(el, "BorderWidth", border_width)
        set_attr(el, "EdgeStyle", "Solid")
        set_attr(el, "RoundCornerHeight", round_corner)
        set_attr(el, "RoundCornerWidth", round_corner)
        set_attr(el, "TabIndex", -1)
        set_attr(el, "UseDesignColorSchema", False)
        if range_tag is not None and range_spec is not None:
            self._attach_range_appearance(el, range_tag, range_spec)
        if vis_tag is not None:
            self._attach_visibility(el, vis_tag, vis_range[0], vis_range[1])
        return self.add_item(el)

    def add_moving_rect(
        self,
        name: str,
        left: int,
        top: int,
        width: int,
        height: int,
        back_color: str,
        *,
        direction: str,
        move_tag: str,
        delta: int,
        range_start: int = 0,
        range_end: int = 100,
        border_color: str = "15, 23, 42",
        border_width: int = 1,
        round_corner: int = 3,
        vis_tag: str | None = None,
        vis_range: tuple[int, int] = (1, 1),
        range_tag: str | None = None,
        range_spec: Sequence[tuple[int, int, str, str]] | None = None,
    ) -> ET.Element:
        dir_u = direction.upper()
        if dir_u not in ("H", "V"):
            raise ValueError(f"direction must be 'H' or 'V', got {direction!r}")
        if dir_u == "H":
            el = copy.deepcopy(self.seeds["矩形_2"])
            anim = el.find("./ObjectList/Hmi.Dynamic.HorizontalMovementAnimation")
            assert anim is not None
            set_attr(anim, "RangeStart", range_start)
            set_attr(anim, "RangeEnd", range_end)
            set_attr(anim, "XDelta", delta)
            set_attr(anim, "XPosEnd", left + delta)
            set_attr(anim, "YDelta", 0)
        else:
            el = copy.deepcopy(self.seeds["矩形_3"])
            anim = el.find("./ObjectList/Hmi.Dynamic.VerticalMovementAnimation")
            assert anim is not None
            set_attr(anim, "RangeStart", range_start)
            set_attr(anim, "RangeEnd", range_end)
            set_attr(anim, "XDelta", 0)
            set_attr(anim, "YDelta", delta)
            set_attr(anim, "YPosEnd", top + delta)
        tag_el = anim.find("./ObjectList/Hmi.Dynamic.TagElementTrigger/LinkList/Tag/Name")
        assert tag_el is not None
        tag_el.text = move_tag

        set_attr(el, "ObjectName", name)
        set_attr(el, "Left", left)
        set_attr(el, "Top", top)
        set_attr(el, "Width", width)
        set_attr(el, "Height", height)
        set_attr(el, "BackColor", back_color)
        set_attr(el, "BackFillStyle", "Solid")
        set_attr(el, "BorderColor", border_color)
        set_attr(el, "BorderWidth", border_width)
        set_attr(el, "EdgeStyle", "Solid")
        set_attr(el, "RoundCornerHeight", round_corner)
        set_attr(el, "RoundCornerWidth", round_corner)
        set_attr(el, "TabIndex", -1)
        set_attr(el, "UseDesignColorSchema", False)
        if range_tag is not None and range_spec is not None:
            self._attach_range_appearance(el, range_tag, range_spec)
        if vis_tag is not None:
            self._attach_visibility(el, vis_tag, vis_range[0], vis_range[1])
        return self.add_item(el)

    def add_circle(
        self,
        name: str,
        left: int,
        top: int,
        diameter: int,
        back_color: str,
        border_color: str,
        *,
        border_width: int = 1,
        tag_name: str | None = None,
        ranges_spec: Sequence[tuple[int, int, str, str]] | None = None,
        vis_tag: str | None = None,
        vis_range: tuple[int, int] = (1, 1),
    ) -> ET.Element:
        if diameter <= 0 or diameter % 2 != 0:
            raise ValueError(f"Circle diameter must be a positive even integer (Radius == Width // 2): {diameter}")
        el = copy.deepcopy(self.seeds["圆_1"])
        set_attr(el, "ObjectName", name)
        set_attr(el, "Left", left)
        set_attr(el, "Top", top)
        set_attr(el, "Width", diameter)
        set_attr(el, "Height", diameter)
        set_attr(el, "Radius", diameter // 2)
        set_attr(el, "BackColor", back_color)
        set_attr(el, "BackFillStyle", "Solid")
        set_attr(el, "BorderColor", border_color)
        set_attr(el, "BorderWidth", border_width)
        set_attr(el, "EdgeStyle", "Solid")
        set_attr(el, "TabIndex", -1)
        set_attr(el, "UseDesignColorSchema", False)

        anim = el.find("./ObjectList/Hmi.Dynamic.RangeAppearanceAnimation")
        if tag_name is not None and ranges_spec is not None:
            assert anim is not None
            configure_range_appearance(anim, tag_name, ranges_spec)
        else:
            ol = el.find("ObjectList")
            if ol is not None and anim is not None:
                ol.remove(anim)
        if vis_tag is not None:
            self._attach_visibility(el, vis_tag, vis_range[0], vis_range[1])
        return self.add_item(el)

    def add_text(
        self,
        name: str,
        left: int,
        top: int,
        width: int,
        height: int,
        text: str,
        *,
        fore_color: str = "15, 23, 42",
        font_size: int = 10,
        font_style: str = "Bold",
        align: str = "Left",
        back_color: str | None = None,
        border_color: str = "203, 213, 225",
        border_width: int = 0,
        corner_radius: int = 4,
        vis_tag: str | None = None,
        vis_range: tuple[int, int] = (1, 1),
        range_tag: str | None = None,
        range_spec: Sequence[tuple[int, int, str, str]] | None = None,
    ) -> ET.Element:
        el = copy.deepcopy(self.seeds["文本域_2" if vis_tag is not None else "文本域_1"])
        set_attr(el, "ObjectName", name)
        set_attr(el, "Left", left)
        set_attr(el, "Top", top)
        set_attr(el, "Width", width)
        set_attr(el, "Height", height)
        set_attr(el, "ForeColor", fore_color)
        if back_color is not None:
            set_attr(el, "BackColor", back_color)
            set_attr(el, "BackFillStyle", "Solid")
        else:
            set_attr(el, "BackColor", "255, 255, 255")
            set_attr(el, "BackFillStyle", "Transparent")
        set_attr(el, "BorderColor", border_color)
        set_attr(el, "BorderWidth", border_width)
        set_attr(el, "EdgeStyle", "Solid")
        set_attr(el, "CornerRadius", corner_radius)
        set_attr(el, "FitToLargest", False)
        set_attr(el, "HorizontalAlignment", align)
        set_attr(el, "VerticalAlignment", "Middle")
        set_attr(el, "TabIndex", -1)
        set_attr(el, "UseDesignColorSchema", False)
        set_font(el, font_size, font_style)
        ml = el.find("./ObjectList/MultilingualText[@CompositionName='Text']")
        assert ml is not None
        set_rich_text(ml, text)
        if vis_tag is not None:
            self._attach_visibility(el, vis_tag, vis_range[0], vis_range[1], True)
        if range_tag is not None and range_spec is not None:
            self._attach_range_appearance(el, range_tag, range_spec)
        return self.add_item(el)

    def add_banner(
        self,
        name: str,
        left: int,
        top: int,
        width: int,
        height: int,
        text: str,
        vis_tag: str,
        *,
        back_color: str = "220, 38, 38",
        fore_color: str = "255, 255, 255",
        border_color: str = "254, 202, 202",
        font_size: int = 11,
        vis_range: tuple[int, int] = (1, 1),
    ) -> ET.Element:
        return self.add_text(
            name,
            left,
            top,
            width,
            height,
            text,
            fore_color=fore_color,
            font_size=font_size,
            align="Center",
            back_color=back_color,
            border_color=border_color,
            border_width=2,
            corner_radius=4,
            vis_tag=vis_tag,
            vis_range=vis_range,
        )

    def add_momentary_button(
        self,
        name: str,
        left: int,
        top: int,
        width: int,
        height: int,
        label: str,
        tag_name: str,
        *,
        back_color: str = "15, 118, 110",
        border_color: str = "13, 148, 136",
        fore_color: str = "255, 255, 255",
        font_size: int = 12,
        border_width: int = 2,
        corner_radius: int = 5,
        tab_index: int | None = None,
    ) -> ET.Element:
        el = copy.deepcopy(self.seeds["按钮_1"])
        set_attr(el, "ObjectName", name)
        set_attr(el, "Left", left)
        set_attr(el, "Top", top)
        set_attr(el, "Width", width)
        set_attr(el, "Height", height)
        set_attr(el, "Mode", "Text")
        set_attr(el, "TabIndex", self._alloc_tab_index(tab_index))
        set_attr(el, "BackColor", back_color)
        set_attr(el, "BackFillStyle", "Solid")
        set_attr(el, "FirstGradientColor", back_color)
        set_attr(el, "MiddleGradientColor", back_color)
        set_attr(el, "SecondGradientColor", back_color)
        set_attr(el, "UseFirstGradient", False)
        set_attr(el, "UseSecondGradient", False)
        set_attr(el, "BorderColor", border_color)
        set_attr(el, "BorderBackColor", border_color)
        set_attr(el, "BorderWidth", border_width)
        set_attr(el, "CornerRadius", corner_radius)
        set_attr(el, "ForeColor", fore_color)
        set_attr(el, "UseDesignColorSchema", False)
        set_font(el, font_size, "Bold")
        _set_button_texts(el, label, label)
        _set_button_event_tags(el, tag_name)
        return self.add_item(el)

    def add_toggle_button(
        self,
        name: str,
        left: int,
        top: int,
        width: int,
        height: int,
        label_off: str,
        label_on: str,
        tag_name: str,
        *,
        off_back: str = "71, 85, 105",
        off_fore: str = "255, 255, 255",
        on_back: str = "245, 158, 11",
        on_fore: str = "15, 23, 42",
        border_color: str = "148, 163, 184",
        font_size: int = 11,
        border_width: int = 2,
        corner_radius: int = 5,
        tab_index: int | None = None,
    ) -> ET.Element:
        el = copy.deepcopy(self.seeds["按钮_2"])
        set_attr(el, "ObjectName", name)
        set_attr(el, "Left", left)
        set_attr(el, "Top", top)
        set_attr(el, "Width", width)
        set_attr(el, "Height", height)
        set_attr(el, "Mode", "Text")
        set_attr(el, "TabIndex", self._alloc_tab_index(tab_index))
        set_attr(el, "BackColor", off_back)
        set_attr(el, "BackFillStyle", "Solid")
        set_attr(el, "FirstGradientColor", off_back)
        set_attr(el, "MiddleGradientColor", off_back)
        set_attr(el, "SecondGradientColor", off_back)
        set_attr(el, "UseFirstGradient", False)
        set_attr(el, "UseSecondGradient", False)
        set_attr(el, "BorderColor", border_color)
        set_attr(el, "BorderBackColor", border_color)
        set_attr(el, "BorderWidth", border_width)
        set_attr(el, "CornerRadius", corner_radius)
        set_attr(el, "ForeColor", off_fore)
        set_attr(el, "UseDesignColorSchema", False)
        set_font(el, font_size, "Bold")
        _set_button_texts(el, label_off, label_on)
        _set_button_event_tags(el, tag_name)
        anim = el.find("./ObjectList/Hmi.Dynamic.RangeAppearanceAnimation")
        assert anim is not None
        configure_range_appearance(anim, tag_name, [(0, 0, off_back, off_fore), (1, 1, on_back, on_fore)])
        return self.add_item(el)

    def add_io_field(
        self,
        name: str,
        left: int,
        top: int,
        width: int,
        height: int,
        tag_name: str,
        *,
        mode: str = "Output",
        fmt: str = "99",
        is_real: bool = False,
        back_color: str = "248, 250, 252",
        fore_color: str = "15, 23, 42",
        border_color: str = "148, 163, 184",
        font_size: int = 12,
        border_width: int = 1,
        align: str = "Center",
        corner_radius: int = 4,
        tab_index: int | None = None,
        vis_tag: str | None = None,
        vis_range: tuple[int, int] = (1, 1),
    ) -> ET.Element:
        if vis_tag is not None:
            seed_key = "I/O 域_3"
        elif is_real or "." in fmt:
            seed_key = "I/O 域_2"
        else:
            seed_key = "I/O 域_1"
        el = copy.deepcopy(self.seeds[seed_key])
        eff_tab = -1 if mode == "Output" else self._alloc_tab_index(tab_index)

        set_attr(el, "ObjectName", name)
        set_attr(el, "Left", left)
        set_attr(el, "Top", top)
        set_attr(el, "Width", width)
        set_attr(el, "Height", height)
        set_attr(el, "Mode", mode)
        set_attr(el, "TabIndex", eff_tab)
        set_attr(el, "BackColor", back_color)
        set_attr(el, "BackFillStyle", "Solid")
        set_attr(el, "ForeColor", fore_color)
        set_attr(el, "BorderColor", border_color)
        set_attr(el, "BorderBackColor", border_color)
        set_attr(el, "BorderWidth", border_width)
        set_attr(el, "EdgeStyle", "Solid")
        set_attr(el, "CornerRadius", corner_radius)
        set_attr(el, "DataFormat", "Decimal")
        set_attr(el, "FormatPattern", fmt)
        set_attr(el, "FieldLength", len(fmt))
        set_attr(el, "HorizontalAlignment", align)
        set_attr(el, "VerticalAlignment", "Middle")
        set_attr(el, "FitToLargest", False)
        set_attr(el, "UseDesignColorSchema", False)
        set_font(el, font_size, "Bold")
        _set_io_tag(el, tag_name)
        if vis_tag is not None:
            self._attach_visibility(el, vis_tag, vis_range[0], vis_range[1], True)
        return self.add_item(el)

    def add_bar(
        self,
        name: str,
        left: int,
        top: int,
        width: int,
        height: int,
        tag_name: str,
        *,
        orientation: str = "Right",
        min_val: int = 0,
        max_val: int = 100,
        bar_back: str = "226, 232, 240",
        fore_color: str = "14, 165, 233",
        border_color: str = "148, 163, 184",
        border_width: int = 1,
        show_scale: bool = False,
    ) -> ET.Element:
        if orientation not in ("Up", "Down", "Left", "Right"):
            raise ValueError(f"Unsupported BarOrientation: {orientation!r}")
        el = copy.deepcopy(self.seeds["棒图_1"])
        set_attr(el, "ObjectName", name)
        set_attr(el, "Left", left)
        set_attr(el, "Top", top)
        set_attr(el, "Width", width)
        set_attr(el, "Height", height)
        set_attr(el, "BarOrientation", orientation)
        set_attr(el, "BackColor", bar_back)
        set_attr(el, "BarBackColor", bar_back)
        set_attr(el, "ForeColor", fore_color)
        set_attr(el, "RangeNormalColor", fore_color)
        set_attr(el, "RangeNormalEnabled", False)
        set_attr(el, "RangeLower1Enabled", False)
        set_attr(el, "RangeLower2Enabled", False)
        set_attr(el, "RangeUpper1Enabled", False)
        set_attr(el, "RangeUpper2Enabled", False)
        set_attr(el, "BorderColor", border_color)
        set_attr(el, "BorderBackColor", border_color)
        set_attr(el, "BorderWidth", border_width)
        set_attr(el, "EdgeStyle", "Solid")
        set_attr(el, "CornerRadius", 3)
        set_attr(el, "MinimumValue", min_val)
        set_attr(el, "MaximumValue", max_val)
        set_attr(el, "ShowScale", show_scale)
        set_attr(el, "ShowTickLabels", show_scale)
        set_attr(el, "ShowProcessValue", False)
        set_attr(el, "ShowLimitMarkers", False)
        set_attr(el, "ShowLimitLines", False)
        set_attr(el, "ShowLimitRanges", False)
        set_attr(el, "TabIndex", -1)
        set_attr(el, "UseDesignColorSchema", False)
        set_font(el, 9, "Bold")
        _set_io_tag(el, tag_name)
        return self.add_item(el)

    # --- P2-B Advanced KitchenSink Widget Builders (Multi-Screen Nav, SymbolicIOField, Slider) ---

    def add_nav_button(
        self,
        name: str,
        left: int,
        top: int,
        width: int,
        height: int,
        label: str,
        target_screen: str,
        *,
        object_number: int = 0,
        back_color: str = "30, 64, 175",
        border_color: str = "96, 165, 250",
        fore_color: str = "255, 255, 255",
        font_size: int = 11,
        border_width: int = 2,
        corner_radius: int = 5,
        tab_index: int | None = None,
    ) -> ET.Element:
        """Add a multi-screen ActivateScreen navigation button from HMI_Screen_Advanced_KitchenSink.xml."""
        if "nav_button" not in self.adv_seeds:
            raise FileNotFoundError("Advanced seed 'nav_button' missing; ensure HMI_Screen_Advanced_KitchenSink.xml exists")
        if not target_screen or not target_screen.strip():
            raise ValueError("target_screen must be a non-empty HMI screen name (e.g. '根画面')")

        el = copy.deepcopy(self.adv_seeds["nav_button"])
        set_attr(el, "ObjectName", name)
        set_attr(el, "Left", left)
        set_attr(el, "Top", top)
        set_attr(el, "Width", width)
        set_attr(el, "Height", height)
        set_attr(el, "Mode", "Text")
        set_attr(el, "TabIndex", self._alloc_tab_index(tab_index))
        set_attr(el, "BackColor", back_color)
        set_attr(el, "BackFillStyle", "Solid")
        set_attr(el, "FirstGradientColor", back_color)
        set_attr(el, "MiddleGradientColor", back_color)
        set_attr(el, "SecondGradientColor", back_color)
        set_attr(el, "UseFirstGradient", False)
        set_attr(el, "UseSecondGradient", False)
        set_attr(el, "BorderColor", border_color)
        set_attr(el, "BorderBackColor", border_color)
        set_attr(el, "BorderWidth", border_width)
        set_attr(el, "CornerRadius", corner_radius)
        set_attr(el, "ForeColor", fore_color)
        set_attr(el, "UseDesignColorSchema", False)
        set_font(el, font_size, "Bold")
        _set_button_texts(el, label, label)

        # Bind ActivateScreen parameters: 'Screen name' & 'Object number'
        bound_screen = False
        for param in el.findall(".//Hmi.Event.FunctionListEntryParameter"):
            pname = (param.findtext("./AttributeList/Name") or "").strip()
            if pname == "Screen name":
                val_el = param.find("./LinkList/Value/Name")
                assert val_el is not None
                val_el.text = target_screen.strip()
                bound_screen = True
            elif pname == "Object number":
                val_el = param.find("./AttributeList/Value")
                if val_el is not None:
                    val_el.text = str(int(object_number))
        if not bound_screen:
            raise ValueError("ActivateScreen button template missing 'Screen name' parameter")
        return self.add_item(el)

    def add_symbolic_io_field(
        self,
        name: str,
        left: int,
        top: int,
        width: int,
        height: int,
        tag_name: str,
        text_list_name: str,
        *,
        mode: str = "InOutput",
        count_visible_items: int = 3,
        back_color: str = "255, 255, 255",
        fore_color: str = "15, 23, 42",
        border_color: str = "100, 116, 139",
        border_width: int = 2,
        font_size: int = 12,
        align: str = "Left",
        corner_radius: int = 4,
        tab_index: int | None = None,
    ) -> ET.Element:
        """Add a dropdown Hmi.Screen.SymbolicIOField bound to an HMI tag and TextList."""
        if "symbolic_io" not in self.adv_seeds:
            raise FileNotFoundError("Advanced seed 'symbolic_io' missing; ensure HMI_Screen_Advanced_KitchenSink.xml exists")
        if not text_list_name or not text_list_name.strip():
            raise ValueError("SymbolicIOField requires a non-empty text_list_name")

        el = copy.deepcopy(self.adv_seeds["symbolic_io"])
        eff_tab = -1 if mode == "Output" else self._alloc_tab_index(tab_index)
        set_attr(el, "ObjectName", name)
        set_attr(el, "Left", left)
        set_attr(el, "Top", top)
        set_attr(el, "Width", width)
        set_attr(el, "Height", height)
        set_attr(el, "Mode", mode)
        set_attr(el, "TabIndex", eff_tab)
        set_attr(el, "CountVisibleItems", int(count_visible_items))
        set_attr(el, "BackColor", back_color)
        set_attr(el, "BackFillStyle", "Solid")
        set_attr(el, "ForeColor", fore_color)
        set_attr(el, "BorderColor", border_color)
        set_attr(el, "BorderBackColor", border_color)
        set_attr(el, "BorderWidth", border_width)
        set_attr(el, "EdgeStyle", "Solid")
        set_attr(el, "CornerRadius", corner_radius)
        set_attr(el, "HorizontalAlignment", align)
        set_attr(el, "VerticalAlignment", "Middle")
        set_attr(el, "FitToLargest", False)
        set_attr(el, "UseDesignColorSchema", False)
        set_font(el, font_size, "Bold")
        _set_io_tag(el, tag_name)

        tl_el = el.find("./LinkList/TextList/Name")
        assert tl_el is not None
        tl_el.text = text_list_name.strip()
        return self.add_item(el)

    def add_slider(
        self,
        name: str,
        left: int,
        top: int,
        width: int,
        height: int,
        tag_name: str,
        *,
        min_val: int = 0,
        max_val: int = 100,
        orientation: str = "Up",
        caption: str = "",
        back_color: str = "241, 245, 249",
        bar_back: str = "51, 65, 85",
        fore_color: str = "14, 165, 233",
        thumb_color: str = "30, 41, 59",
        border_color: str = "100, 116, 139",
        border_width: int = 2,
        font_size: int = 10,
        show_scale: bool = True,
        show_position: bool = True,
        tab_index: int | None = None,
    ) -> ET.Element:
        """Add an interactive Hmi.Screen.Slider bound to an Int/Real HMI tag."""
        if "slider" not in self.adv_seeds:
            raise FileNotFoundError("Advanced seed 'slider' missing; ensure HMI_Screen_Advanced_KitchenSink.xml exists")
        if orientation not in ("Up", "Down", "Left", "Right"):
            raise ValueError(f"Unsupported Slider BarOrientation: {orientation!r}")

        el = copy.deepcopy(self.adv_seeds["slider"])
        set_attr(el, "ObjectName", name)
        set_attr(el, "Left", left)
        set_attr(el, "Top", top)
        set_attr(el, "Width", width)
        set_attr(el, "Height", height)
        set_attr(el, "BarOrientation", orientation)
        set_attr(el, "MinimumValue", min_val)
        set_attr(el, "MaximumValue", max_val)
        set_attr(el, "BackColor", back_color)
        set_attr(el, "BackFillStyle", "Solid")
        set_attr(el, "BarBackColor", bar_back)
        set_attr(el, "ForeColor", fore_color)
        set_attr(el, "ThumbBackColor", thumb_color)
        set_attr(el, "BorderColor", border_color)
        set_attr(el, "BorderBackColor", border_color)
        set_attr(el, "BorderWidth", border_width)
        set_attr(el, "EdgeStyle", "Solid")
        set_attr(el, "ShowScale", show_scale)
        set_attr(el, "ShowTickLabels", show_scale)
        set_attr(el, "ShowTicks", show_scale)
        set_attr(el, "ShowPosition", show_position)
        set_attr(el, "TabIndex", self._alloc_tab_index(tab_index))
        set_attr(el, "UseDesignColorSchema", False)
        set_font(el, font_size, "Bold")
        cap_el = el.find("./ObjectList/MultilingualText[@CompositionName='Caption']/ObjectList/MultilingualTextItem/AttributeList/Text")
        if cap_el is not None:
            cap_el.text = caption
        _set_io_tag(el, tag_name)
        return self.add_item(el)

    # --- Offline Validation & Save ---

    def validate(self) -> dict[str, int]:
        """Run strict offline geometry, invariant, ID uniqueness, and tag whitelist validation."""
        items = list(self.items_ol)
        seen_names: set[str] = set()
        bound_tags: set[str] = set()

        for item in items:
            al = item.find("AttributeList")
            if al is None:
                raise ValueError(f"Widget <{item.tag}> missing AttributeList")
            name = (al.findtext("ObjectName") or "").strip()
            if not name or name in seen_names:
                raise ValueError(f"Missing or duplicate ObjectName: {name!r}")
            seen_names.add(name)

            left = int(al.findtext("Left") or "0")
            top = int(al.findtext("Top") or "0")
            w = int(al.findtext("Width") or "0")
            h = int(al.findtext("Height") or "0")
            if left < 0 or top < 0 or w <= 0 or h <= 0 or (left + w) > self.width or (top + h) > self.height:
                raise ValueError(
                    f"Widget {name!r} out of screen bounds ({self.width}x{self.height}): "
                    f"rect=({left},{top},{w},{h})"
                )

            if item.tag == "Hmi.Screen.Circle":
                rad = int(al.findtext("Radius") or "-1")
                if w != h or rad != w // 2:
                    raise ValueError(f"Circle {name!r} invariant violated: W={w}, H={h}, Radius={rad}")
            elif item.tag == "Hmi.Screen.IOField":
                fmt = (al.findtext("FormatPattern") or "").strip()
                flen = int(al.findtext("FieldLength") or "-1")
                if flen != len(fmt):
                    raise ValueError(
                        f"IOField {name!r} invariant violated: FieldLength={flen} != len({fmt!r})"
                    )
            elif item.tag == "Hmi.Screen.Button":
                for comp in ("TextOff", "TextOn"):
                    txt = "".join(
                        item.findall(
                            f"./ObjectList/MultilingualText[@CompositionName='{comp}']"
                            "/ObjectList/MultilingualTextItem/AttributeList/Text//p"
                        )[0].itertext()
                    ) if item.findall(
                        f"./ObjectList/MultilingualText[@CompositionName='{comp}']"
                        "/ObjectList/MultilingualTextItem/AttributeList/Text//p"
                    ) else ""
                    if not txt.strip():
                        raise ValueError(f"Button {name!r} missing non-empty {comp} text")

            # Check movement animation endpoints remain in bounds
            for hmov in item.findall("./ObjectList/Hmi.Dynamic.HorizontalMovementAnimation"):
                xd = int(hmov.findtext("./AttributeList/XDelta") or "0")
                xend = left + xd
                if xend < 0 or (xend + w) > self.width:
                    raise ValueError(
                        f"Horizontal movement of {name!r} overflows screen width {self.width}: "
                        f"left={left}, XDelta={xd}, width={w}"
                    )
            for vmov in item.findall("./ObjectList/Hmi.Dynamic.VerticalMovementAnimation"):
                yd = int(vmov.findtext("./AttributeList/YDelta") or "0")
                yend = top + yd
                if yend < 0 or (yend + h) > self.height:
                    raise ValueError(
                        f"Vertical movement of {name!r} overflows screen height {self.height}: "
                        f"top={top}, YDelta={yd}, height={h}"
                    )

            # Collect all bound HMI tags (Tag links + Button Event 'Tag' parameters; skip ActivateScreen 'Screen name')
            for tag_el in item.findall(".//LinkList/Tag/Name"):
                if tag_el.text and tag_el.text.strip():
                    tname = tag_el.text.strip()
                    bound_tags.add(tname)
                    if self.tag_whitelist is not None and tname not in self.tag_whitelist:
                        raise ValueError(f"Widget {name!r} references tag not in HMI whitelist: {tname!r}")
            for param in item.findall(".//Hmi.Event.FunctionListEntryParameter"):
                pname = (param.findtext("./AttributeList/Name") or "").strip()
                val_el = param.find("./LinkList/Value/Name")
                if val_el is None or not (val_el.text and val_el.text.strip()):
                    continue
                vtxt = val_el.text.strip()
                if pname == "Screen name":
                    if self.screen_whitelist is not None and vtxt not in self.screen_whitelist:
                        raise ValueError(f"Nav button {name!r} targets unknown screen: {vtxt!r}")
                elif pname == "Tag":
                    bound_tags.add(vtxt)
                    if self.tag_whitelist is not None and vtxt not in self.tag_whitelist:
                        raise ValueError(f"Widget {name!r} references tag not in HMI whitelist: {vtxt!r}")

            if item.tag == "Hmi.Screen.SymbolicIOField":
                tl_name = (item.findtext("./LinkList/TextList/Name") or "").strip()
                if not tl_name:
                    raise ValueError(f"SymbolicIOField {name!r} missing LinkList/TextList/Name")

        return {
            "width": self.width,
            "height": self.height,
            "items": len(items),
            "unique_tags_bound": len(bound_tags),
        }

    def save(self, out_path: Path) -> dict[str, int | str]:
        total_ids = reassign_hex_ids(self.root)
        assert_unique_ids(self.root)
        stats = self.validate()
        serialize_xml_crlf(
            self.root,
            out_path,
            assert_no_ns0=True,
            assert_no_escaped_body=True,
        )
        return {"output": str(out_path), "ids": total_ids, **stats}
