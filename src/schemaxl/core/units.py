"""単位型。

帳票レイアウトはミリメートル (mm) とポイント (pt) が混在する。
内部基準単位は **pt** に統一し、`Length.to_pt()` で正規化する。

`PlacementPlan` の長さも pt で、「Excel の列幅単位・行高単位」へは openpyxl バックエンドが
書き出すときに変換する。その変換係数はマジックナンバーにせず、本モジュールの定数
(`PT_PER_COLUMN_WIDTH_UNIT`)に一元化する。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# 1 inch = 25.4 mm = 72 pt。この 2 つの定義から他の係数を導く。
PT_PER_INCH = 72.0
MM_PER_INCH = 25.4
PT_PER_MM = PT_PER_INCH / MM_PER_INCH

# Excel の列幅は「標準フォント(Calibri 11pt)の数字の文字数」で表される特殊な単位。
# 1 単位が実際に何 pt になるかは描く先で変わる:
# - 画面(96dpi)では整数 px に丸められて 7px = 5.25pt。
# - 紙・PDF では丸めが無くなり、数字の本来の幅(1038/2048 em)の 5.575pt まで広がる
#   (LibreOffice の実測は 5.55pt)。
# 用紙に収まるかは広いほうで見積もる。狭いほうで見積もると、合計が印字幅ちょうどの表の
# 右端の列が別のページへ押し出される。
_PT_PER_PX = PT_PER_INCH / 96.0
_STANDARD_DIGIT_WIDTH_PT = 11.0 * 1038 / 2048
PT_PER_COLUMN_WIDTH_UNIT = _STANDARD_DIGIT_WIDTH_PT  # ≒ 5.575

# 逆に、文字が列に収まるかは狭いほう(画面)で見積もる。画面の列幅は整数 px になるので、
# 端数は切り捨てて考える。列幅のうち 5px(左右の余白 2px ずつ + 枠線 1px。ECMA-376
# 18.3.1.13)には文字を置けない。
_PX_PER_COLUMN_WIDTH_UNIT = 7
_CELL_PADDING_PX = 5
# 換算の丸め誤差で、ちょうど整数の px を 1px 少なく(多く)数えないための許容量。
_PX_TOLERANCE = 1e-6

# Excel の行の高さの上限(Excel の仕様と制限)。
MAX_ROW_HEIGHT_PT = 409.0

_UNIT_TO_PT = {"mm": PT_PER_MM, "pt": 1.0}

# 等価・ハッシュ・順序比較の基準にする pt の丸め桁数。
# mm(25.4).to_pt() は 72.00000000000001 になりうるため、厳密比較では物理的に同じ長さが
# 等しくならない。math.isclose では「等しいものは同じハッシュ」を満たせないので、
# pt を量子化した値を比較キーにする。1e-6pt ≒ 0.35nm で、帳票の精度としては十分に細かい。
_PT_COMPARE_DIGITS = 6


@dataclass(frozen=True, eq=False)
class Length:
    """長さを表す値オブジェクト。内部基準単位は pt。

    負の長さは存在しないため生成時に拒否する(mm(0) / pt(0) は有効)。
    等価・ハッシュ・大小比較はすべて物理的な長さ(pt 換算)で行うため、単位が違っても
    `mm(25.4) == pt(72)` となり、順序比較とも矛盾しない(改ページ計算での高さ累積に用いる)。
    比較キーは pt を `_PT_COMPARE_DIGITS` 桁に丸めた値なので、丸めの境界をまたぐ
    極めて近い 2 値は等しくならないことがある。
    """

    value: float
    unit: str

    def __post_init__(self) -> None:
        if self.unit not in _UNIT_TO_PT:
            raise ValueError(f"未知の単位: {self.unit!r}(mm または pt)")
        # NaN は自分自身とも等しくならず、set / dict のキーとして壊れる。無限大も長さではない。
        if not math.isfinite(self.value):
            raise ValueError(f"長さは有限の値で指定する: {self.value}{self.unit}")
        if self.value < 0:
            raise ValueError(f"長さに負値は指定できない: {self.value}{self.unit}")

    def to_pt(self) -> float:
        """ポイントへ変換する。"""
        return self.value * _UNIT_TO_PT[self.unit]

    def _key(self) -> float:
        """等価・ハッシュ・順序比較に共通の比較キー(量子化した pt)。"""
        return round(self.to_pt(), _PT_COMPARE_DIGITS)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Length):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __add__(self, other: Length) -> Length:
        if not isinstance(other, Length):
            return NotImplemented
        # 同一単位なら単位を保ったまま、異なるなら pt へ正規化して返す。
        if self.unit == other.unit:
            return Length(self.value + other.value, self.unit)
        return Length(self.to_pt() + other.to_pt(), "pt")

    def __lt__(self, other: Length) -> bool:
        if not isinstance(other, Length):
            return NotImplemented
        return self._key() < other._key()

    def __le__(self, other: Length) -> bool:
        if not isinstance(other, Length):
            return NotImplemented
        return self._key() <= other._key()

    def __gt__(self, other: Length) -> bool:
        if not isinstance(other, Length):
            return NotImplemented
        return self._key() > other._key()

    def __ge__(self, other: Length) -> bool:
        if not isinstance(other, Length):
            return NotImplemented
        return self._key() >= other._key()


def mm(value: float) -> Length:
    """ミリメートル指定の長さを返す。負値は ValueError。"""
    return Length(value, "mm")


def pt(value: float) -> Length:
    """ポイント指定の長さを返す。負値は ValueError。"""
    return Length(value, "pt")


def pt_to_excel_row_height(value_pt: float) -> float:
    """pt を Excel の行高単位へ変換する。行高は pt そのものなので恒等。"""
    return value_pt


def pt_to_excel_column_width(value_pt: float) -> float:
    """pt を Excel の列幅単位(標準フォントの文字数)へ変換する。"""
    return value_pt / PT_PER_COLUMN_WIDTH_UNIT


def pt_to_excel_margin(value_pt: float) -> float:
    """pt を Excel のページ余白単位(インチ)へ変換する。"""
    return value_pt / PT_PER_INCH


def column_to_content_width(*widths_pt: float) -> float:
    """列幅のうち、文字を置ける幅 pt を返す(列が最も狭く描かれる場合の値)。

    複数の列幅を渡すと、それらを結合したセルの値になる。
    """
    cell_px = sum(
        math.floor(pt_to_excel_column_width(width) * _PX_PER_COLUMN_WIDTH_UNIT + _PX_TOLERANCE)
        for width in widths_pt
    )
    return max(0, cell_px - _CELL_PADDING_PX) * _PT_PER_PX


def content_to_column_width(content_pt: float) -> float:
    """幅 content_pt の文字を置ける最小の列幅 pt を返す(整数 px に切り上げる)。"""
    column_px = math.ceil(content_pt / _PT_PER_PX - _PX_TOLERANCE) + _CELL_PADDING_PX
    return column_px / _PX_PER_COLUMN_WIDTH_UNIT * PT_PER_COLUMN_WIDTH_UNIT
