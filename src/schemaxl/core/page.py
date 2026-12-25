"""ページ設定(用紙・向き・余白・ヘッダ / フッタ)の宣言。

用紙は「寸法を持つ値」(`PaperSize`)で、向きや余白は `Page` が受け持つ。solver は
`Page` の寸法だけを見るので、特定の用紙を知らない。

`A4(orientation=..., margin=...)` は `Page(size=A4, orientation=..., margin=...)` の短縮形。
"""

from __future__ import annotations

import string
from dataclasses import dataclass
from typing import Any, Literal, get_args

from schemaxl.core.units import Length, mm
from schemaxl.core.values import check_text

Orientation = Literal["portrait", "landscape"]

# ヘッダ / フッタに書ける差し込み。page = ページ番号、pages = 総ページ数。
PageField = Literal["page", "pages"]

_NO_MARGIN = mm(0)
_NO_SLACK = mm(0)


@dataclass(frozen=True)
class PaperSize:
    """用紙。寸法は縦置きのときの幅と高さ(mm)。

    呼び出すと、その用紙の `Page` を作る(`A4(margin=mm(15))`)。
    """

    name: str
    width_mm: float
    height_mm: float

    def __call__(
        self,
        orientation: Orientation = "portrait",
        margin: Length | Margin | None = None,
        header: str | None = None,
        footer: str | None = None,
        slack: Length = _NO_SLACK,
    ) -> Page:
        return Page(
            size=self,
            orientation=orientation,
            margin=margin,
            header=header,
            footer=footer,
            slack=slack,
        )


A3 = PaperSize("A3", 297.0, 420.0)
A4 = PaperSize("A4", 210.0, 297.0)
# 日本で B5 といえば JIS の B5(182×257mm)。ISO の B5(176×250mm)ではない。
B5 = PaperSize("B5", 182.0, 257.0)
Letter = PaperSize("Letter", 215.9, 279.4)

# これより用紙の端に近いと、プリンタ・複合機で印字が欠けうる。端の印字できない幅は機種ごとに
# 違うが、フチなし印刷でなければ 3〜5mm のものが多いので、広いほうを採る。
MIN_PRINTER_MARGIN = mm(5)

# ヘッダ / フッタを付けたとき、本文との間に空ける高さ。LibreOffice は余白の広さによらず
# この高さを本文から取るので、控えておかないと最後の行が次のページへ出る。
_PAGE_TEXT_GAP = mm(1)


@dataclass(frozen=True)
class Margin:
    """辺ごとの余白。省いた辺は 0。4 辺とも同じなら `margin=mm(15)` と書ける。"""

    top: Length = _NO_MARGIN
    right: Length = _NO_MARGIN
    bottom: Length = _NO_MARGIN
    left: Length = _NO_MARGIN

    def __post_init__(self) -> None:
        for name in ("top", "right", "bottom", "left"):
            if not isinstance(getattr(self, name), Length):
                raise TypeError(f"余白 {name} は mm(...) / pt(...) で指定する")


def parse_page_text(text: str) -> list[tuple[str, PageField | None]]:
    """ヘッダ / フッタの文字列を「文字、その後ろの差し込み」の並びに分ける。

    `"{page} / {pages}"` → `[("", "page"), (" / ", "pages")]`。波かっこそのものは `{{` / `}}`。
    """
    if any(char in text for char in "\t\n\r"):
        # openpyxl が "_x000a_" のように書き、LibreOffice ではその文字のまま印字される。
        raise ValueError("改行とタブは使えない(1 行で書く)")
    try:
        parts = list(string.Formatter().parse(text))
    except ValueError as error:
        raise ValueError("波かっこの対応が取れていない(文字として書くなら {{ / }})") from error
    parsed: list[tuple[str, PageField | None]] = []
    for literal, name, spec, conversion in parts:
        if name is not None and (name not in get_args(PageField) or spec or conversion):
            raise ValueError("差し込めるのは {page}(ページ番号)と {pages}(総ページ数)だけ")
        parsed.append((literal, name))  # type: ignore[arg-type]
    return parsed


def _check_page_text(value: Any, name: str) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise TypeError(f"{name} は文字列で指定する")
    check_text(value, name)
    try:
        parse_page_text(value)
    except ValueError as error:
        raise ValueError(f"{name}: {error}") from error


@dataclass(frozen=True)
class Page:
    """ページ設定。

    `header` / `footer` は各ページの上下の余白の中央に印字する文字列。`{page}` がページ番号、
    `{pages}` が総ページ数になる(`footer="{page} / {pages}"`)。

    `slack` は、本文を幅・高さとも用紙に対してどれだけ控えめに割り付けるか。プリンタドライバや
    フォントの違いで少し大きく描かれても、右端の列や最後の行が次のページへ出ないようにする遊び。
    出力ファイルの余白は変わらない(余白を広げると、遊びにならず印字領域ごと狭くなる)。
    """

    size: PaperSize = A4
    orientation: Orientation = "portrait"
    margin: Length | Margin | None = None
    header: str | None = None
    footer: str | None = None
    slack: Length = _NO_SLACK

    def __post_init__(self) -> None:
        if not isinstance(self.size, PaperSize):
            raise TypeError(f"size は A4 / A3 / B5 / Letter などの用紙で指定する: {self.size!r}")
        if self.orientation not in get_args(Orientation):
            raise ValueError(
                f"未対応の orientation: {self.orientation!r}"
                f"({' / '.join(get_args(Orientation))} のいずれか)"
            )
        if not isinstance(self.margin, (Length, Margin, type(None))):
            raise TypeError(f"margin は mm(...) か Margin(...) で指定する: {self.margin!r}")
        if not isinstance(self.slack, Length):
            raise TypeError(f"slack は mm(...) / pt(...) で指定する: {self.slack!r}")
        _check_page_text(self.header, "header")
        _check_page_text(self.footer, "footer")
        if min(self.printable_size_pt()) <= 0:
            raise ValueError("余白と slack の合計が用紙より大きく、印字できる領域が残らない")

    def margins(self) -> Margin:
        """辺ごとの余白。1 つの長さで指定されていれば 4 辺に広げる。"""
        if isinstance(self.margin, Margin):
            return self.margin
        margin = self.margin if self.margin is not None else _NO_MARGIN
        return Margin(top=margin, right=margin, bottom=margin, left=margin)

    def size_pt(self) -> tuple[float, float]:
        """向きを適用した用紙の寸法(幅, 高さ)pt。"""
        width_pt, height_pt = mm(self.size.width_mm).to_pt(), mm(self.size.height_mm).to_pt()
        return (height_pt, width_pt) if self.orientation == "landscape" else (width_pt, height_pt)

    def printable_size_pt(self) -> tuple[float, float]:
        """本文を割り付ける領域の寸法(幅, 高さ)pt。

        用紙から、余白、ヘッダ / フッタとの間隔、`slack` を除く。
        """
        width_pt, height_pt = self.size_pt()
        margins = self.margins()
        slack_pt = self.slack.to_pt()
        gap_pt = _PAGE_TEXT_GAP.to_pt() * sum(1 for text in (self.header, self.footer) if text)
        return (
            width_pt - margins.left.to_pt() - margins.right.to_pt() - slack_pt,
            height_pt - margins.top.to_pt() - margins.bottom.to_pt() - gap_pt - slack_pt,
        )
