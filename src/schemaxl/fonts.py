"""実フォントの文字幅による計測器(optional extra: `pip install "schemaxl[fonts]"`)。

既定の `default_measure` は全角 1.0em / 半角 0.5em の近似で、`i` と `W` を区別しない。
`FontMetricsMeasurer` はフォントファイルに書かれた 1 文字ごとの送り幅で測る。

フォントファイルを読むので core には置かない。solver からはほかの計測器と同じく、
`(text, font_pt) -> pt` の関数にしか見えない。
"""

from __future__ import annotations

import os
import warnings
from collections.abc import Mapping

from schemaxl.backends.base import StrPath
from schemaxl.core.errors import SchemaxlWarning
from schemaxl.core.overflow import default_measure

# フォントファイル。複数の書体が入った .ttc は (パス, 番号) で書体を選ぶ。
FontSource = StrPath | tuple[StrPath, int]


def _read_advances(path: StrPath, number: int) -> dict[int, float]:
    """フォントファイルから、文字コード → 送り幅(em)の表を読む。"""
    try:
        from fontTools.ttLib import TTFont
    except ImportError as error:
        raise ImportError(
            'FontMetricsMeasurer には fontTools が要る: pip install "schemaxl[fonts]"'
        ) from error
    try:
        with TTFont(path, fontNumber=number, lazy=True) as font:
            cmap: Mapping[int, str] | None = font.getBestCmap()
            units_per_em: int = font["head"].unitsPerEm
            metrics = font["hmtx"].metrics
            advances = {
                code: metrics[glyph][0] / units_per_em for code, glyph in (cmap or {}).items()
            }
    except (OSError, ImportError):
        # ファイルが無い・権限が無い・展開用のライブラリが無いなど、フォントの中身以外の原因。
        raise
    except Exception as error:
        # 壊れ方によって fontTools は TTLibError 以外(struct.error / AssertionError /
        # KeyError 等)も送出する。
        raise ValueError(
            f"フォントとして読めない: {os.fspath(path)}({type(error).__name__}: {error})"
        ) from error
    if cmap is None:
        raise ValueError(f"Unicode の文字表を持たないフォント: {os.fspath(path)}")
    return advances


class FontMetricsMeasurer:
    """フォントファイルの送り幅で文字列の幅を測る計測器。`measure=` に渡して使う。

    複数のフォントを渡すと、文字ごとに **先に渡したものから順に** 探す。Excel が欧文フォントに
    無い日本語を別のフォントで描くのと同じ考え方で、`(Calibri, 游ゴシック)` のように並べる。

    どのフォントにも無い文字は `default_measure` の近似で測る。ファイルが見つからないフォントは
    `SchemaxlWarning` で知らせて飛ばすので、フォントの無い環境(CI など)でも動く。
    ただし、そのときの列幅はフォントのある環境と変わりうる。

    字間の詰め(カーニング)と太字による幅の増加は考慮しない。太字の列を正確に測りたいときは、
    太字のフォントファイルを渡す。
    """

    def __init__(self, *fonts: FontSource) -> None:
        if not fonts:
            raise ValueError("フォントファイルを 1 つ以上指定する")
        self._advances: dict[int, float] = {}
        for source in fonts:
            path, number = source if isinstance(source, tuple) else (source, 0)
            try:
                advances = _read_advances(path, number)
            except FileNotFoundError:
                warnings.warn(
                    f"フォントが見つからないため、文字幅を近似で測る: {os.fspath(path)}",
                    SchemaxlWarning,
                    stacklevel=2,
                )
                continue
            # 先に渡したフォントを優先する。
            self._advances = advances | self._advances

    def __call__(self, text: str, font_pt: float) -> float:
        """`text` を `font_pt` で描いた幅 pt を返す。"""
        return sum(
            self._advances[ord(ch)] * font_pt
            if ord(ch) in self._advances
            else default_measure(ch, font_pt)
            for ch in text
        )
