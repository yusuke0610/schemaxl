"""配置計画の中間表現 (PlacementPlan)。

solver が出力し、backend が消費するデータ構造。
「どのセルに何を、どの書式で書くか」を宣言的に保持する純粋なデータであり、
特定の出力ライブラリ(openpyxl 等)に依存しない。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from schemaxl.core.errors import LayoutWarning
from schemaxl.core.style import (
    DEFAULT_LINE_HEIGHT,
    DEFAULT_VALIGN,
    BorderStyle,
    HorizontalAlign,
    VerticalAlign,
)
from schemaxl.core.values import PlanValue, ValueKind


@dataclass(frozen=True)
class CellPlacement:
    """1 セル(結合セルを含む)の配置。"""

    row: int
    col: int
    row_span: int = 1
    col_span: int = 1
    # JSON がそのまま表せる値。Decimal / date / datetime は文字列に符号化されており、
    # 元の型は value_kind が示す(backend が戻す)。
    value: PlanValue = None
    value_kind: ValueKind = "text"
    # Excel の表示書式。None なら backend は書式に触れない。
    number_format: str | None = None
    font_pt: float | None = None
    wrap: bool = False
    bold: bool = False
    # 横位置。None なら出力先の既定(Excel では文字は左、数値・日付は右)。
    align: HorizontalAlign | None = None
    valign: VerticalAlign = DEFAULT_VALIGN
    # 背景色("#RRGGBB")。None なら塗らない。
    background: str | None = None
    # セルの四辺に引く線種。None なら引かない。
    border: BorderStyle | None = None
    # フォント名。None なら出力先の標準フォント。
    font_name: str | None = None
    # 折り返しと表示書式を適用した後の、描く文字の行。None なら value をそのまま 1 行で描く。
    # 自分で折り返したり数値を書式化したりしない出力先(PDF など)は、これを描く。
    # solver は、この行数で行の高さを決めている。
    lines: tuple[str, ...] | None = None


@dataclass(frozen=True)
class CellRange:
    """セルの矩形範囲(1 始まり・両端を含む)。印刷範囲の表現に使う。"""

    first_row: int
    first_col: int
    last_row: int
    last_col: int


@dataclass(frozen=True)
class PageSetup:
    """ページの物理設定。

    solver はここに載せた用紙・余白を前提に改ページ位置を決めている。backend が
    これを出力ファイルへ写さないと、計算前提と実際の印刷結果が食い違う。

    寸法はすべて **pt**(ライブラリの内部基準単位)で持ち、各バックエンドが
    自分の単位へ変換する(Excel のページ余白はインチ)。ここを Excel 単位に
    しないことが、バックエンド差し替えの境界を保つということ。
    """

    # 用紙の呼称。backend が自分のコード体系へ写す(Excel は paperSize の番号)。
    paper: str
    orientation: str
    # 向きを適用した後の用紙寸法。landscape なら幅 > 高さになる。
    width_pt: float
    height_pt: float
    margin_top_pt: float
    margin_right_pt: float
    margin_bottom_pt: float
    margin_left_pt: float
    # 用紙の端からヘッダ / フッタの文字までの距離。文字が無ければ 0。
    header_margin_pt: float = 0.0
    footer_margin_pt: float = 0.0
    # 各ページの上下の余白の中央に印字する文字列。{page} はページ番号、{pages} は総ページ数。
    # Excel のコードにはせず、`core.page.parse_page_text` で読める形のまま載せる。
    header: str | None = None
    footer: str | None = None


@dataclass
class PageBreak:
    """改ページ位置。"""

    before_row: int


@dataclass
class PlacementPlan:
    """1 冊分の帳票の配置計画。

    solver の出力。backend はこれを読んで物理ファイルへ書き出す。
    座標は 1 始まりのシート行 / 列。長さはすべて pt。Excel の列幅単位のような
    出力先に固有の単位へは、backend が変換する。
    `dataclasses.asdict` + `json.dumps` で直列化可能な純データに保つ。
    """

    cells: list[CellPlacement] = field(default_factory=list)
    page_breaks: list[PageBreak] = field(default_factory=list)
    column_widths: dict[int, float] = field(default_factory=dict)
    row_heights: dict[int, float] = field(default_factory=dict)
    # 各ページ先頭で繰り返す行数(repeat_header)。始まりの行は `header_first_row`。
    # 印刷タイトル行に対応し、この行より後のページで繰り返される。
    header_rows: int = 0
    # 用紙・向き・余白。None なら backend はページ設定に触れない。
    page: PageSetup | None = None
    # 印刷範囲。None なら backend は指定しない(Excel の既定は使用済み範囲)。
    print_area: CellRange | None = None
    # 見切れ等の警告。solver は積むだけで送出しない。扱いは render の strict が決める。
    warnings: list[LayoutWarning] = field(default_factory=list)
    # シート名。None なら backend の既定に任せる。
    sheet_name: str | None = None
    # 繰り返す行の始まり。表の前にブロックがあると 1 行目ではない。
    header_first_row: int = 1
    # 1 行の高さ(フォントサイズに対する比)。`CellPlacement.lines` の行送りに使う。
    line_height: float = DEFAULT_LINE_HEIGHT
