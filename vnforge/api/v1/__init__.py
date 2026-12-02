"""VNForge Public Plugin SDK — Version 1.x (Additive-Only Compatibility Contract)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from ...catalog import Layer, Sheet, VariantEntry
from . import utils
from .context import BridgeResult, CancelledError, PluginContext
from .model import (
    ArchiveSliceSource,
    BatchExportRequest,
    CachedImageSource,
    CroppedImageSource,
    FileImageSource,
    ImageSource,
    LayerSpec,
    MemoryImageSource,
    ProbeResult,
    SheetSpec,
    SingleExportRequest,
    VariantSpec,
)
from .plugins import (
    ArchivePlugin,
    DecoderPlugin,
    ExporterPlugin,
    ImageCodecPlugin,
    PluginBase,
    register_plugin,
)

API_VERSION: tuple[int, int] = (1, 0)
API_VERSION_STR: str = f"{API_VERSION[0]}.{API_VERSION[1]}"


def parse_api_version(ver: str) -> tuple[int, int]:
    m = re.match(r"^\s*(\d+)\.(\d+)", str(ver))
    if not m:
        raise ValueError(f"无效的 API 版本号格式：{ver!r}（应如 '1.0'）")
    return int(m.group(1)), int(m.group(2))


def check_api_compatibility(min_api: str) -> tuple[bool, str]:
    """Verify whether the current VNForge host supports a plugin's ``min_api`` version.

    Rules:
    - Major version 1 is permanently supported via ``vnforge.api.v1``.
    - Within major version 1, host minor >= plugin required minor is always compatible.
    """
    if not min_api:
        return True, ""
    try:
        req_major, req_minor = parse_api_version(min_api)
    except ValueError as e:
        return False, str(e)
    host_major, host_minor = API_VERSION
    if req_major != host_major:
        return (
            False,
            f"插件需要 API v{req_major}.x，当前主程序提供 API v{API_VERSION_STR}",
        )
    if req_minor > host_minor:
        return (
            False,
            f"插件至少需要 VNForge API {req_major}.{req_minor}（当前主程序为 {API_VERSION_STR}），请升级 VNForge",
        )
    return True, ""


@dataclass(frozen=True)
class _ApiAssetAdapter:
    """Adapts a public v1 ImageSource + optional focus_box to VNForge's internal Asset duck-type."""

    img_source: ImageSource
    focus: tuple[int, int, int, int] | None = None

    @property
    def source(self) -> Path:
        return self.img_source.label_path

    @property
    def thumb(self) -> Path:
        return self.img_source.label_path

    @property
    def size(self) -> tuple[int, int]:
        return self.img_source.size

    def focus_bounds(self) -> tuple[int, int, int, int] | None:
        return self.focus

    def open_image(self):
        return self.img_source.open_image()

    def open_thumb(self):
        return self.img_source.open_thumb()


def translate_sheet_spec(spec: SheetSpec) -> Sheet:
    """Translate a public v1 ``SheetSpec`` tree into VNForge's internal ``catalog.Sheet``.

    Even if VNForge's internal ``Sheet`` or ``Layer`` representation evolves in the future,
    this adapter guarantees that ``v1`` plugins continue working without modification.
    """
    internal_layers: list[Layer] = []
    for idx, ls in enumerate(spec.layers):
        internal_layers.append(
            Layer(
                asset=_ApiAssetAdapter(ls.source, ls.focus_box),  # type: ignore[arg-type]
                name=ls.name,
                group=tuple(ls.group),
                x=ls.x,
                y=ls.y,
                opacity=ls.opacity,
                rank=idx if ls.rank is None else ls.rank,
                match=ls.match,
                visible=ls.visible,
                replace=ls.replace,
            )
        )

    internal_variants = tuple(
        VariantEntry(
            outfit=vs.outfit,
            scale=vs.scale,
            sheet=translate_sheet_spec(vs.sheet),
        )
        for vs in spec.variants
    )

    if not internal_layers and internal_variants:
        first_s = internal_variants[0].sheet
        internal_layers = list(first_s.layers)
        size = first_s.size
        src = spec.source or first_s.source
    else:
        size = spec.size
        src = spec.source or (
            internal_layers[0].asset.source if internal_layers else Path(spec.name)
        )

    return Sheet(
        character=spec.character,
        name=spec.name,
        size=size,
        layers=internal_layers,
        source=src,
        variants=internal_variants,
    )


__all__ = [
    "API_VERSION",
    "API_VERSION_STR",
    "parse_api_version",
    "check_api_compatibility",
    "translate_sheet_spec",
    "utils",
    "PluginBase",
    "DecoderPlugin",
    "ArchivePlugin",
    "ImageCodecPlugin",
    "ExporterPlugin",
    "register_plugin",
    "PluginContext",
    "BridgeResult",
    "CancelledError",
    "ImageSource",
    "FileImageSource",
    "ArchiveSliceSource",
    "CroppedImageSource",
    "CachedImageSource",
    "MemoryImageSource",
    "ProbeResult",
    "LayerSpec",
    "VariantSpec",
    "SheetSpec",
    "SingleExportRequest",
    "BatchExportRequest",
]
