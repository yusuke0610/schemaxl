"""テスト用の小さなフォントを作る。環境に入っているフォントには頼らない。"""

from __future__ import annotations

from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen


def build_font(path: Path, widths: dict[str, int], *, units_per_em: int = 1000) -> str:
    """文字 → 送り幅(フォント単位)だけを持つ TrueType フォントを書き出す。字形は空。"""
    names = {ch: f"g{ord(ch):04X}" for ch in widths}
    builder = FontBuilder(units_per_em, isTTF=True)
    builder.setupGlyphOrder([".notdef", *names.values()])
    builder.setupCharacterMap({ord(ch): name for ch, name in names.items()})
    empty = TTGlyphPen(None).glyph()
    builder.setupGlyf(dict.fromkeys([".notdef", *names.values()], empty))
    metrics = {name: (widths[ch], 0) for ch, name in names.items()}
    builder.setupHorizontalMetrics({".notdef": (500, 0), **metrics})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({"familyName": path.stem, "psName": path.stem, "styleName": "Regular"})
    builder.setupOS2()
    builder.setupPost()
    builder.save(path)
    return str(path)
