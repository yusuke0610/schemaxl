"""セルの見た目の宣言(配置・太字・背景色・罫線・フォント名)。

列ごとの指定は `Layout`、表全体の指定(ヘッダの書式・罫線・フォント名)は `Table` が受け持つ。
ここには両者が共有する値の種類と検査だけを置く。出力ライブラリには依存しない。
"""

from __future__ import annotations

import re
import sys
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Literal, get_args

from schemaxl.core.values import check_text

HorizontalAlign = Literal["left", "center", "right"]
VerticalAlign = Literal["top", "center", "bottom"]
BorderStyle = Literal["hair", "thin", "medium"]
# 合計行に書く値の求め方。
Total = Literal["sum"]

# 縦位置の既定。折り返した列と 1 行の列が並んだとき、読み始めの高さを揃える。
DEFAULT_VALIGN: VerticalAlign = "top"

# 1 行の高さの既定(フォントサイズに対する比)。Excel の標準の行(Calibri 11pt で 15pt)と同じ
# 比率にする。フォント自体の行送りは 1.22 だが、Calibri に無い日本語は別のフォントで描かれて
# 1.27〜1.4 ほど要り、それより低いと文字の下端が欠ける。
DEFAULT_LINE_HEIGHT = 15 / 11

# Excel が保持できるフォント名の長さ。
MAX_FONT_NAME_LENGTH = 31

_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")


def _check_choice(value: Any, choices: Collection[Any], name: str) -> None:
    """型検査を通さない利用者のために、知らない指定を宣言の時点で拒否する。"""
    if value is not None and value not in choices:
        raise ValueError(f"未対応の {name}: {value!r}({' / '.join(choices)} のいずれか)")


def check_align(align: Any, valign: Any) -> None:
    """横位置・縦位置の指定を検査する。None は「指定なし」。"""
    _check_choice(align, get_args(HorizontalAlign), "align")
    _check_choice(valign, get_args(VerticalAlign), "valign")


def check_bold(bold: Any) -> None:
    """太字の指定を検査する。"false" のような文字列が真として扱われるのを防ぐ。"""
    if not isinstance(bold, bool):
        raise TypeError(f"bold は True / False で指定する: {bold!r}")


def check_total(total: Any) -> None:
    """合計行の指定を検査する。None は「指定なし」。"""
    _check_choice(total, get_args(Total), "total")


def check_line_height(line_height: Any) -> None:
    """1 行の高さの指定を検査する。1 未満では文字そのものが入らない。"""
    if isinstance(line_height, bool) or not isinstance(line_height, (int, float)):
        raise TypeError(f"line_height は数値で指定する: {line_height!r}")
    # NaN・無限大と、float にできない大きさの整数もここで落ちる。
    if not 1 <= line_height <= sys.float_info.max:
        raise ValueError(f"line_height は 1 以上で指定する: {line_height!r}")


@dataclass(frozen=True)
class HeaderStyle:
    """ヘッダ行の書式。`Table(header_style=...)` で全列にまとめて指定する。

    `align` / `valign` を省くと、その列の `Layout` の指定に従う(右寄せの金額列なら
    見出しも右寄せ)。`background` は "#RRGGBB"。
    """

    align: HorizontalAlign | None = None
    valign: VerticalAlign | None = None
    bold: bool = False
    background: str | None = None

    def __post_init__(self) -> None:
        check_align(self.align, self.valign)
        check_bold(self.bold)
        if self.background is not None and not (
            isinstance(self.background, str) and _COLOR.fullmatch(self.background)
        ):
            raise ValueError(f"background は '#RRGGBB' で指定する: {self.background!r}")


def check_font_name(font: Any) -> None:
    """フォント名を検査する。"""
    if not isinstance(font, str):
        raise TypeError(f"font はフォント名の文字列で指定する: {font!r}")
    if not 1 <= len(font) <= MAX_FONT_NAME_LENGTH:
        raise ValueError(f"font は 1〜{MAX_FONT_NAME_LENGTH} 文字のフォント名で指定する")
    check_text(font, "font")


def check_table_style(header_style: Any, border: Any, font: Any) -> None:
    """表全体の書式の指定を検査する。None は「指定なし」。"""
    if header_style is not None and not isinstance(header_style, HeaderStyle):
        raise TypeError(f"header_style は HeaderStyle で指定する: {header_style!r}")
    _check_choice(border, get_args(BorderStyle), "border")
    if font is not None:
        check_font_name(font)
