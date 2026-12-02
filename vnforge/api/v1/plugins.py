"""Extension point base classes and registration decorator for VNForge API v1."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from PIL import Image

from .model import BatchExportRequest, ProbeResult, SheetSpec, SingleExportRequest

if TYPE_CHECKING:
    from .context import PluginContext

# Active collection bucket populated while loading a Python plugin module
_ACTIVE_BUCKET: list[type[PluginBase]] | None = None


class PluginBase:
    """Common base class for all VNForge API v1 plugins."""

    id: str = ""
    name: str = ""
    version: str = "0.1.0"


class DecoderPlugin(PluginBase):
    """Full-pipeline asset decoder plugin (probes game dir/archive and builds SheetSpecs)."""

    asset_modes: tuple[str, ...] = ("sprite", "cg")

    def probe(self, ctx: PluginContext) -> ProbeResult | None:
        return None

    def build_sheets(self, ctx: PluginContext) -> Sequence[SheetSpec]:
        raise NotImplementedError


class ArchivePlugin(PluginBase):
    """Container extraction plugin (extracts files to ctx.unpacked_dir; host handles composition)."""

    asset_modes: tuple[str, ...] = ("sprite", "cg")

    def probe_archive(self, ctx: PluginContext) -> ProbeResult | None:
        return None

    def extract_archive(self, ctx: PluginContext) -> Path | Sequence[Path]:
        raise NotImplementedError


class ImageCodecPlugin(PluginBase):
    """Single-file raster image codec plugin (e.g. custom .wip / .akb / .mos bitmaps)."""

    extensions: tuple[str, ...] = ()

    def sniff_image(self, head: bytes, suffix: str) -> str | None:
        return None

    def decode_image(self, stream: BinaryIO, ctx: PluginContext) -> Image.Image:
        raise NotImplementedError


class ExporterPlugin(PluginBase):
    """Custom export format plugin added to the studio export menu."""

    format_label: str = "自定义格式"
    file_extension: str = "png"
    supports_batch: bool = False

    def export_single(self, req: SingleExportRequest, ctx: PluginContext) -> Path:
        raise NotImplementedError

    def export_batch(self, req: BatchExportRequest, ctx: PluginContext) -> Path:
        raise NotImplementedError


def register_plugin(cls: type[PluginBase]) -> type[PluginBase]:
    """Class decorator registering a plugin implementation with the VNForge loader."""
    if not isinstance(cls, type) or not issubclass(cls, PluginBase):
        raise TypeError("@register_plugin 只能用于继承自 PluginBase 的类")
    setattr(cls, "__vnforge_registered__", True)
    if _ACTIVE_BUCKET is not None and cls not in _ACTIVE_BUCKET:
        _ACTIVE_BUCKET.append(cls)
    return cls
