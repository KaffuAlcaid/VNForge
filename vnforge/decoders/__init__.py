"""Decode a KiriKiri TLG byte stream into a straight-alpha Pillow RGBA image."""

from .tlg import decode_tlg

__all__ = ["decode_tlg"]
