"""Public, backward-compatible VNForge Plugin SDK.

Plugin authors should import from ``vnforge.api.v1`` (or ``vnforge.api`` for v1 aliases).
All public symbols in ``v1`` follow an additive-only compatibility policy: existing
classes, fields, and method signatures will never be removed or broken across 1.x updates.
"""

from __future__ import annotations

from . import v1
from .v1 import (
    API_VERSION,
    API_VERSION_STR,
    ArchivePlugin,
    ArchiveSliceSource,
    BatchExportRequest,
    BridgeResult,
    CachedImageSource,
    CancelledError,
    CroppedImageSource,
    DecoderPlugin,
    ExporterPlugin,
    FileImageSource,
    ImageCodecPlugin,
    ImageSource,
    LayerSpec,
    MemoryImageSource,
    PluginBase,
    PluginContext,
    ProbeResult,
    SheetSpec,
    SingleExportRequest,
    VariantSpec,
    check_api_compatibility,
    register_plugin,
)

__all__ = [
    "v1",
    "API_VERSION",
    "API_VERSION_STR",
    "ArchivePlugin",
    "ArchiveSliceSource",
    "BatchExportRequest",
    "BridgeResult",
    "CachedImageSource",
    "CancelledError",
    "CroppedImageSource",
    "DecoderPlugin",
    "ExporterPlugin",
    "FileImageSource",
    "ImageCodecPlugin",
    "ImageSource",
    "LayerSpec",
    "MemoryImageSource",
    "PluginBase",
    "PluginContext",
    "ProbeResult",
    "SheetSpec",
    "SingleExportRequest",
    "VariantSpec",
    "check_api_compatibility",
    "register_plugin",
]
