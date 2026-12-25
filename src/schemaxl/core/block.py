"""表の前後に置くブロック(表題・項目の一覧・空き)の宣言。

`Report.body` に `Table` と一緒に並べると、上から順に積まれる。`Table` は行モデルや列の幅を
受け持つので `core.model` に置く。ここには宣言と検査だけを置き、配置は solver が決める。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from schemaxl.core.overflow import DEFAULT_FONT_PT
from schemaxl.core.style import HorizontalAlign, check_align, check_bold
from schemaxl.core.units import MAX_ROW_HEIGHT_PT, Length
from schemaxl.core.values import check_text, parse_template

# Excel が受け付けるフォントサイズの範囲。
_MIN_FONT_PT = 1
_MAX_FONT_PT = 409


class Block:
    """`Report.body` に並べられるものの基底。"""


@dataclass(frozen=True)
class Text(Block):
    """表の幅いっぱいに書く文字(表題・注記など)。入りきらなければ折り返す。

    `{count}` はデータの行数になる。波かっこそのものは `{{` / `}}` と書く。
    """

    text: str
    font_pt: float = DEFAULT_FONT_PT
    bold: bool = False
    align: HorizontalAlign | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise TypeError(f"Text には文字列を渡す: {self.text!r}")
        check_text(self.text, "Text")
        try:
            self.shown(0)
        except ValueError as error:
            raise ValueError(f"Text: {error}") from error
        if isinstance(self.font_pt, bool) or not isinstance(self.font_pt, (int, float)):
            raise TypeError(f"font_pt は数値で指定する: {self.font_pt!r}")
        if not _MIN_FONT_PT <= self.font_pt <= _MAX_FONT_PT:
            raise ValueError(
                f"font_pt は {_MIN_FONT_PT}〜{_MAX_FONT_PT} で指定する: {self.font_pt!r}"
            )
        check_bold(self.bold)
        check_align(self.align, None)

    def shown(self, count: int) -> str:
        """データが `count` 行のときに書く文字列。"""
        parts = parse_template(self.text, {"count": "データの行数"})
        return "".join(literal + (str(count) if field else "") for literal, field in parts)


@dataclass(frozen=True)
class KeyValue(Block):
    """項目名と値を 1 行ずつ並べる(発行日・対象など)。

    `bind` は、行モデルと同じく `Layout` を付けた Pydantic モデル。`Layout.header` が項目名になる。
    項目名は 1 列目、値は残りの列を結合したセルに書く。値は `render(..., info={...})` で渡す。
    """

    bind: type[Any]

    def __post_init__(self) -> None:
        if not isinstance(self.bind, type):
            raise TypeError(f"KeyValue には Pydantic モデルのクラスを渡す: {self.bind!r}")


@dataclass(frozen=True)
class Spacer(Block):
    """空き。`Spacer(mm(5))` のように高さを指定する。"""

    height: Length

    def __post_init__(self) -> None:
        if not isinstance(self.height, Length):
            raise TypeError(f"Spacer の高さは mm(...) / pt(...) で指定する: {self.height!r}")
        if not 0 < self.height.to_pt() <= MAX_ROW_HEIGHT_PT:
            raise ValueError(
                f"Spacer の高さは 0 より大きく {MAX_ROW_HEIGHT_PT:.0f}pt 以下で指定する"
                "(Excel の行の高さの上限)"
            )
