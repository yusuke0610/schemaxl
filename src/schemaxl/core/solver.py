"""制約解決層。

Pydantic モデル + データ行から、列幅・行高・改ページ位置を決定し、
PlacementPlan を構築する。**副作用を持たない純粋関数群**として実装する。

この純粋性が本ライブラリの核。ファイル I/O なしで単体テスト可能
(tests/test_solver.py, tests/test_overflow.py を参照)。

内部計算はすべて **pt** で行い、plan にも pt で載せる。Excel の単位への変換は backend が行う。
文字幅計測は `measure`(実フォント非依存の注入点)を通す。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from schemaxl.core.block import Block, KeyValue, Spacer, Text
from schemaxl.core.errors import (
    WARNING_NARROW_MARGIN,
    WARNING_OVERFLOW,
    WARNING_TRUNCATED,
    LayoutError,
    LayoutWarning,
)
from schemaxl.core.model import Auto as AutoWidth
from schemaxl.core.model import (
    Body,
    Column,
    Table,
    cell_value,
    columns_of,
    key_value_columns,
    parse_body,
    total_value,
)
from schemaxl.core.model import Fill as FillWidth
from schemaxl.core.overflow import (
    DEFAULT_FONT_PT,
    FitResult,
    SplitBlock,
    TextMeasurer,
    Truncate,
    Wrap,
    default_measure,
    fit,
    paragraphs,
)
from schemaxl.core.page import MIN_PRINTER_MARGIN, Page, parse_page_text
from schemaxl.core.plan import CellPlacement, CellRange, PageBreak, PageSetup, PlacementPlan
from schemaxl.core.style import (
    DEFAULT_LINE_HEIGHT,
    DEFAULT_VALIGN,
    BorderStyle,
    HeaderStyle,
    check_line_height,
    check_table_style,
)
from schemaxl.core.units import (
    MAX_ROW_HEIGHT_PT,
    PT_PER_MM,
    column_to_content_width,
    content_to_column_width,
)
from schemaxl.core.values import CellValue

# 列の既定の最小幅。基準フォントの全角 1 文字が入る幅。これを下回ると折り返しが
# 1 文字ずつに退化し、帳票として読めなくなる。
MIN_COLUMN_WIDTH_PT = content_to_column_width(DEFAULT_FONT_PT)

# mm → pt の換算で生じる丸め誤差の許容量。ちょうど収まる構成を「超過」と判定しない。
_TOLERANCE_PT = 1e-6


def narrow_margin_warnings(page: Page) -> list[LayoutWarning]:
    """プリンタ・複合機で印字が欠けうるほど、用紙の端に近い余白とヘッダ / フッタの警告。

    行データによらずページの宣言だけで決まるので、静的検証(`check`)もこれを直接呼ぶ。
    """
    margins = page.margins()
    limit = f"{MIN_PRINTER_MARGIN.value:g}mm"
    warnings: list[LayoutWarning] = []

    sides = (
        ("上", margins.top),
        ("右", margins.right),
        ("下", margins.bottom),
        ("左", margins.left),
    )
    narrow = [
        f"{name} {margin.to_pt() / PT_PER_MM:.1f}mm"
        for name, margin in sides
        if margin < MIN_PRINTER_MARGIN
    ]
    if narrow:
        warnings.append(
            LayoutWarning(
                message=f"余白({'、'.join(narrow)})が {limit} より狭く、"
                "プリンタ・複合機によっては端の印字が欠ける",
                kind=WARNING_NARROW_MARGIN,
            )
        )

    for name, text, margin in (
        ("header", page.header, margins.top),
        ("footer", page.footer, margins.bottom),
    ):
        # 余白そのものが狭い辺は、上で知らせている。
        if not text or margin < MIN_PRINTER_MARGIN:
            continue
        # 文字は余白の中央に置く(`_page_text_margin_pt`)。行の上下の空きは欠けても困らない。
        distance_pt = (margin.to_pt() - DEFAULT_FONT_PT) / 2
        if distance_pt < MIN_PRINTER_MARGIN.to_pt():
            warnings.append(
                LayoutWarning(
                    message=f"{name} の文字が用紙の端から {distance_pt / PT_PER_MM:.1f}mm"
                    f"({limit} 未満)にあり、プリンタ・複合機によっては欠ける。余白を広げる",
                    kind=WARNING_NARROW_MARGIN,
                )
            )
    return warnings


def _page_text_margin_pt(
    text: str | None,
    name: str,
    edge_pt: float,
    printable_width: float,
    page_count: int,
    measure: TextMeasurer,
) -> float:
    """ヘッダ / フッタの文字を余白の中央に置くための、用紙の端からの距離 pt。

    余白の外へはみ出すと本文と重なるので、入らなければ LayoutError。文字列そのものは
    セルの値と同じく文面に載せない。
    """
    if not text:
        return 0.0
    # 差し込みは、いちばん幅の広い数字を総ページ数の桁数だけ並べて測る。行数が少し増えただけで
    # 失敗しないよう、少なくとも 3 桁ぶんは見込む。
    widest = max("0123456789", key=lambda digit: measure(digit, DEFAULT_FONT_PT))
    number = widest * max(len(str(page_count)), 3)
    shown = "".join(
        literal + (number if field is not None else "") for literal, field in parse_page_text(text)
    )
    height_pt = DEFAULT_FONT_PT * DEFAULT_LINE_HEIGHT
    if height_pt > edge_pt + _TOLERANCE_PT:
        raise LayoutError(
            f"{name} の高さ {height_pt:.1f}pt が余白 {edge_pt:.1f}pt に収まらない",
            overage_pt=height_pt - edge_pt,
        )
    overage_pt = measure(shown, DEFAULT_FONT_PT) - printable_width
    if overage_pt > _TOLERANCE_PT:
        raise LayoutError(
            f"{name} の幅が印字可能幅 {printable_width:.1f}pt を {overage_pt:.1f}pt 超過",
            overage_pt=overage_pt,
        )
    return (edge_pt - height_pt) / 2


def _page_setup(page: Page, page_count: int, measure: TextMeasurer) -> PageSetup:
    """ページ設定を backend 非依存の純データへ写す。

    改ページ位置はここで決めた用紙・余白を前提に計算されている。同じ値を必ず
    plan に載せ、backend 側の既定値が使われないようにする(でないと solver の
    計算前提と実際の印刷結果が食い違う)。
    """
    width_pt, height_pt = page.size_pt()
    printable_width, _ = page.printable_size_pt()
    margins = page.margins()
    top_pt, bottom_pt = margins.top.to_pt(), margins.bottom.to_pt()
    return PageSetup(
        paper=page.size.name,
        orientation=page.orientation,
        width_pt=width_pt,
        height_pt=height_pt,
        margin_top_pt=top_pt,
        margin_right_pt=margins.right.to_pt(),
        margin_bottom_pt=bottom_pt,
        margin_left_pt=margins.left.to_pt(),
        header=page.header,
        footer=page.footer,
        header_margin_pt=_page_text_margin_pt(
            page.header, "header", top_pt, printable_width, page_count, measure
        ),
        footer_margin_pt=_page_text_margin_pt(
            page.footer, "footer", bottom_pt, printable_width, page_count, measure
        ),
    )


def _columns(table: Table) -> list[Column]:
    """table にバインドされた行モデルから列を取り出す。bind 必須。"""
    if table.bind is None:
        raise LayoutError("Table に行モデルがバインドされていない(bind / Report ジェネリクス)")
    return columns_of(table.bind)


def _auto_cap_pt(
    width: AutoWidth, has_overflow: bool, printable_width: float, column_count: int
) -> float | None:
    """Auto 列の内容幅に課す上限 pt。None なら上限なし(内容幅をそのまま使う)。

    `max` の明示が最優先。未指定でも overflow 戦略が宣言されていれば上限を課す。
    課さないと Auto 列は内容が 1 行で収まる幅を常に確保し、Wrap も Shrink も
    発動しないまま終わる。

    **戦略の有無を最初に見る。** overflow が無い列は溢れた分を引き取る術がないので、
    `max` が明示されていても上限を課さない(課すと折り返しも縮小も警告もないまま
    見切れた帳票が書き出されてしまう)。上限は `max` → `min` → 印字可能幅を列数で
    割った値、の順に決める(最後のものは Fill 列も頭数に入る粗い受け皿)。
    """
    if not has_overflow:
        return None
    if width.max is not None:
        return width.max.to_pt()
    if width.min is not None:
        return width.min.to_pt()
    return printable_width / column_count


def _fill_min_pt(width: FillWidth) -> float:
    """Fill 列の下限幅 pt。未指定ならライブラリ既定の最小幅。"""
    return width.min.to_pt() if width.min is not None else MIN_COLUMN_WIDTH_PT


def _cell_value(column: Column, row: Any, sheet_row: int) -> CellValue:
    """1 セルの値を得る。Excel に書けない値なら、シート上の位置を添えて ValueError にする。"""
    try:
        return cell_value(column, row)
    except ValueError as error:
        place = f"行 {sheet_row} / 列 {column.index + 1}"
        raise ValueError(f"{place}: {error}") from error


def usable_width_pt(*column_widths_pt: float) -> float:
    """列幅のうち、文字が収まるかの判定に使う幅 pt(セルの余白を除く)。

    複数の列幅を渡すと、それらを結合したセルの幅になる。
    内容ぴったりに決めた列が、換算の丸め誤差で「収まらない」にならないよう許容量を足す。
    """
    return column_to_content_width(*column_widths_pt) + _TOLERANCE_PT


def _content_width_pt(
    column: Column,
    rows: list[Any],
    measure: TextMeasurer,
    *,
    labels: Sequence[str],
    header_row: int,
) -> float:
    """列の内容(ヘッダ + 全行 + 合計)を折り返さずに描くのに要る列幅 pt(セルの余白を含む)。

    `Wrap` 列では文字列中の改行で行が分かれるので、いちばん長い行で測る。それ以外の列では
    Excel が改行を無視して 1 行で表示するので、全体で測る。値は書式適用後の表示文字列で測る(`1234567` は `"1,234,567"` の幅)。
    """
    values = [_cell_value(column, row, n) for n, row in enumerate(rows, start=header_row + 1)]
    if column.total is not None:
        values.append(total_value(column, rows))
    texts = [column.header, *labels, *(value.display for value in values)]
    if isinstance(column.overflow, Wrap):
        texts = [line for text in texts for line in paragraphs(text)]
    return content_to_column_width(max(measure(text, DEFAULT_FONT_PT) for text in texts))


def resolve_auto_width(
    table: Table,
    column: Column,
    rows: list[Any],
    page: Page,
    *,
    column_count: int,
    measure: TextMeasurer = default_measure,
    labels: Sequence[str] = (),
    header_row: int = 1,
) -> float:
    """Auto 列 1 つの幅 pt。`column_count` は表の列数。ほかは `resolve_column_widths` と同じ。"""
    min_pt = 0.0
    cap_pt: float | None = None
    if isinstance(column.width, AutoWidth):
        if column.width.min is not None:
            min_pt = column.width.min.to_pt()
        printable_width, _ = page.printable_size_pt()
        cap_pt = _auto_cap_pt(
            column.width, column.overflow is not None, printable_width, column_count
        )
    first_labels = (*labels, table.total_label or "") if column.index == 0 else ()
    content_pt = _content_width_pt(
        column, rows, measure, labels=first_labels, header_row=header_row
    )
    if cap_pt is not None:
        content_pt = min(content_pt, cap_pt)
    return max(min_pt, content_pt)


def resolve_column_widths(
    table: Table,
    rows: list[Any],
    page: Page,
    *,
    measure: TextMeasurer = default_measure,
    labels: Sequence[str] = (),
    header_row: int = 1,
) -> dict[int, float]:
    """各列の幅を pt で決定する(Auto / Fill と min 下限を解決)。

    `labels` は 1 列目に書く、データ以外の文字列(`KeyValue` の項目名)。`header_row` は
    ヘッダのシート行(エラーの文面に使う)。

    幅はセルの余白を含む列全体の幅。文字を置ける幅は `usable_width_pt` で求める。

    - Auto:  max(min, min(内容幅, 上限))。上限は `_auto_cap_pt` が決める。
    - Fill:  まず各列へ下限(`Fill.min`、未指定なら `MIN_COLUMN_WIDTH_PT`)を配り、
             残りを等分して上乗せする。下限が等しければ従来どおりの等分になる。
    - Auto 列の合計が印字可能幅を超える → LayoutError(仕様決定1)。
    - Fill 列の下限を賄う残り幅がない → LayoutError。幅 0 の列を黙って作ると、
      折り返しが 1 文字ずつに退化した帳票がそのまま出力されてしまう。
    """
    columns = _columns(table)
    printable_width, _ = page.printable_size_pt()

    widths: dict[int, float] = {}
    # Fill 指定は幅決定を後回しにする。narrowing を保つため指定も一緒に持つ。
    fill_columns: list[tuple[Column, FillWidth]] = []
    fixed_total = 0.0
    for column in columns:
        if isinstance(column.width, FillWidth):
            fill_columns.append((column, column.width))
            continue
        width = resolve_auto_width(
            table,
            column,
            rows,
            page,
            column_count=len(columns),
            measure=measure,
            labels=labels,
            header_row=header_row,
        )
        widths[column.index] = width
        fixed_total += width

    if fixed_total > printable_width + _TOLERANCE_PT:
        overage = fixed_total - printable_width
        raise LayoutError(
            f"列幅合計 {fixed_total:.1f}pt が印字可能幅 {printable_width:.1f}pt "
            f"を {overage:.1f}pt 超過",
            overage_pt=overage,
        )

    if fill_columns:
        minimums = [_fill_min_pt(spec) for _, spec in fill_columns]
        remaining = printable_width - fixed_total
        required = sum(minimums)
        if remaining < required - _TOLERANCE_PT:
            shortfall = required - remaining
            raise LayoutError(
                f"Fill 列 {len(fill_columns)} 個の最小幅合計 {required:.1f}pt に対し、"
                f"残り幅は {remaining:.1f}pt しかない({shortfall:.1f}pt 不足)",
                overage_pt=shortfall,
            )
        surplus = max(0.0, remaining - required) / len(fill_columns)
        for (column, _), minimum in zip(fill_columns, minimums):
            widths[column.index] = minimum + surplus

    return widths


@dataclass(frozen=True)
class RowSize:
    """改ページを決めるのに要る、1 行の大きさ。"""

    # 分けずに置くときの高さ。
    height_pt: float
    # `SplitBlock` の列がある表のデータ行か。False なら分けられない。
    splittable: bool = False
    # 分けられないセルの高さ。続きのページにも同じ値を書くので、分けた後のどの部分もこれより高い。
    fixed_pt: float = 0.0
    # 分けられるセルの、最も多い行数と 1 行の高さ。
    lines: int = 0
    line_pt: float = 0.0

    @property
    def minimum_pt(self) -> float:
        """この行を書き始めるのに要る高さ。1 行だけをページの下端に残さないよう、2 行は要るとする。"""
        if not self.splittable:
            return self.height_pt
        return min(self.height_pt, max(self.fixed_pt, 2 * self.line_pt))


@dataclass(frozen=True)
class RowPart:
    """1 ページに置く、1 行の全体か一部。"""

    index: int
    height_pt: float
    # この部分の直前で改ページするか。
    new_page: bool
    # 分けられるセルの、何行目から何行目まで(終わりは含まない)か。None なら行の全体。
    lines: tuple[int, int] | None = None


def _header_height_pt(line_height: float, headers: Sequence[_ResolvedCell] = ()) -> float:
    """ヘッダ行の高さ pt。

    ヘッダも overflow 戦略を通るので、折り返した行数・縮んだフォントを反映する。
    解決済みヘッダを渡さない場合は 1 行ぶん(既定フォント)を返す。
    """
    return max(
        (header.height_pt(line_height) for header in headers),
        default=DEFAULT_FONT_PT * line_height,
    )


def resolve_row_heights(
    table: Table,
    rows: list[Any],
    column_widths: dict[int, float],
    *,
    measure: TextMeasurer = default_measure,
    header_row: int = 1,
) -> dict[int, float]:
    """overflow 戦略(Wrap / Shrink)を適用して各行の高さを決定する。

    キーはデータ行のインデックス(0 始まり)。行高は行内セルの高さの最大値。`SplitBlock` の列が
    ある行では、分けずに置くときの高さ。
    """
    sizes = resolve_row_sizes(table, rows, column_widths, measure=measure, header_row=header_row)
    return {n: size.height_pt for n, size in enumerate(sizes)}


def resolve_row_sizes(
    table: Table,
    rows: list[Any],
    column_widths: dict[int, float],
    *,
    measure: TextMeasurer = default_measure,
    header_row: int = 1,
) -> list[RowSize]:
    """データ行それぞれの、改ページを決めるのに要る大きさ。"""
    columns = _columns(table)
    return [
        _table_row(
            table,
            columns,
            [_cell_value(column, row, header_row + 1 + row_index) for column in columns],
            header_row + 1 + row_index,
            column_widths,
            measure,
        ).size
        for row_index, row in enumerate(rows)
    ]


def _check_row_height(height_pt: float, name: str, *, row: int | None = None) -> None:
    """Excel が表示できる高さを超える行を LayoutError にする。黙って書くと下の行が見切れる。"""
    overage = height_pt - MAX_ROW_HEIGHT_PT
    if overage > _TOLERANCE_PT:
        raise LayoutError(
            f"{name}の高さ {height_pt:.1f}pt が Excel の行の高さの上限 {MAX_ROW_HEIGHT_PT:.0f}pt "
            f"を {overage:.1f}pt 超過",
            overage_pt=overage,
            row=row,
        )


def resolve_page_breaks(
    table: Table,
    row_heights: dict[int, float],
    page: Page,
    *,
    header_height_pt: float | None = None,
    before_pt: float = 0.0,
    names: Mapping[int, str] | None = None,
) -> list[int]:
    """`break_inside="avoid_row"` を尊重して改ページ位置を決定する。

    戻り値は改ページを入れる直前のデータ行インデックスのリスト。行は途中で割らず、
    収まらない行はページ先頭へ送る。repeat_header 時はヘッダのぶんを毎ページ差し引く。
    繰り返さない場合もヘッダは 1 ページ目(シート 1 行目)に載るので、1 ページ目だけ計上する。
    `header_height_pt` を省略すると 1 行ぶんとみなす(ヘッダが折り返す場合は
    `solve` が実際の高さを渡す。渡さないと繰り返しヘッダのぶんを過小に見積もる)。
    1 行だけでページに収まらない場合は LayoutError(仕様決定3)。ヘッダだけで収まらない場合も同じ。
    ページに収まっても、Excel の行の高さの上限を超える行は LayoutError。

    `before_pt` は表の前のブロックの高さ。1 ページ目だけに載る。表の前のブロック・ヘッダ・
    最初のデータ行は必ず同じページに置き、置けなければ LayoutError(表題だけのページを作らない)。
    `row_heights` にはデータ行に続けて、合計行と表の後のブロックの行も渡せる。その行は
    `names` に呼び名を入れる(データの行番号で呼ばないため)。

    `break_inside` は現在 "avoid_row" しか取れない。`Table` は生成時に他の値を拒否するが、
    可変なので生成後に書き換えられうる。黙って avoid_row として扱わないよう、ここでも拒否する。
    """
    parts = resolve_row_parts(
        table,
        {index: RowSize(height) for index, height in row_heights.items()},
        page,
        header_height_pt=header_height_pt,
        before_pt=before_pt,
        name_of=lambda index, _: names.get(index) if names is not None else None,
    )
    return [part.index for part in parts if part.new_page]


def resolve_row_parts(
    table: Table,
    sizes: Mapping[int, RowSize],
    page: Page,
    *,
    header_height_pt: float | None = None,
    before_pt: float = 0.0,
    name_of: Callable[[int, int], str | None] = lambda index, added: None,
) -> list[RowPart]:
    """`resolve_page_breaks` の本体。1 ページに入らない行を分けることもできる。

    分けるのは、`splittable` な行が 1 ページに入らないときと、表の前のブロックの下に最初の行が
    入らないときだけ。それ以外は、分けられない行と同じように、丸ごと次のページへ送る。
    分けられる行は、Excel の行の高さの上限も超えてよい(シートの複数の行に書く)。

    `name_of` は、データ行でない行の呼び名を返す(データ行なら None)。2 つ目の引数は、それより上の
    行を書くために増えたシートの行数。
    """
    if table.break_inside != "avoid_row":
        raise ValueError(f"未対応の break_inside: {table.break_inside!r}(現在は 'avoid_row' のみ)")
    _, printable_height = page.printable_size_pt()
    header_pt = (
        _header_height_pt(table.line_height) if header_height_pt is None else header_height_pt
    )
    overage = before_pt + header_pt - printable_height
    if overage > 0:
        name = "表の前のブロックとヘッダ" if before_pt > 0 else "ヘッダ"
        raise LayoutError(
            f"{name}の高さ {before_pt + header_pt:.1f}pt がページ印字可能高 {printable_height:.1f}pt "
            f"を {overage:.1f}pt 超過",
            overage_pt=overage,
        )
    _check_row_height(header_pt, "ヘッダ")
    available = printable_height - (header_pt if table.repeat_header else 0.0)

    parts: list[RowPart] = []
    added = 0
    # ヘッダは常に 1 ページ目にある。繰り返さない場合は 1 ページ目だけ使用済みとして数える。
    used = before_pt + (0.0 if table.repeat_header else header_pt)
    for index in sorted(sizes):
        size = sizes[index]
        other_name = name_of(index, added)
        name = other_name if other_name is not None else f"行 {index}"
        data_row = index if other_name is None else None
        height_name = "書き始めるのに要る高さ" if size.splittable else "高さ"
        overage = size.minimum_pt - available
        if overage > 0:
            raise LayoutError(
                f"{name} の{height_name} {size.minimum_pt:.1f}pt がページ印字可能高 "
                f"{available:.1f}pt を {overage:.1f}pt 超過",
                overage_pt=overage,
                row=data_row,
            )
        if not size.splittable:
            _check_row_height(size.height_pt, f"{name} ", row=data_row)

        # 表の前のブロックの下に置く行は、次のページへ送れない。
        pinned = before_pt > 0 and data_row == 0
        whole = size.height_pt <= available and not (
            pinned and used + size.height_pt - available > 0.0
        )
        needed_pt = size.height_pt if whole else size.minimum_pt
        overage = used + needed_pt - available
        new_page = used > 0.0 and overage > 0.0
        if new_page and pinned:
            raise LayoutError(
                f"{name} の{height_name} {needed_pt:.1f}pt が、表の前のブロックとヘッダを置いた残り "
                f"{available - used:.1f}pt を {overage:.1f}pt 超過"
                "(表の前のブロックと最初の行は同じページに置く)",
                overage_pt=overage,
                row=data_row,
            )
        if new_page:
            used = 0.0
        placed = (
            [RowPart(index, size.height_pt, new_page)]
            if whole
            else _split_row(index, size, new_page, available - used, available)
        )
        used = placed[-1].height_pt + (used if len(placed) == 1 else 0.0)
        added += sum(sheet_row_count(part.height_pt) for part in placed) - 1
        parts += placed
    return parts


def _split_row(
    index: int, size: RowSize, new_page: bool, room_pt: float, page_pt: float
) -> list[RowPart]:
    """1 行を、最初は高さ `room_pt`、続きのページでは `page_pt` に入るだけの行数ずつに分ける。"""
    parts: list[RowPart] = []
    start = 0
    while start < size.lines:
        count = max(1, math.floor((room_pt + _TOLERANCE_PT) / size.line_pt))
        end = min(size.lines, start + count)
        height_pt = max(size.fixed_pt, (end - start) * size.line_pt)
        parts.append(RowPart(index, height_pt, new_page, (start, end)))
        start, new_page, room_pt = end, True, page_pt
    return parts


def sheet_row_count(height_pt: float) -> int:
    """高さ `height_pt` を書くのに使うシートの行数。Excel の行の高さの上限を超えると増える。"""
    return max(1, math.ceil((height_pt - _TOLERANCE_PT) / MAX_ROW_HEIGHT_PT))


@dataclass(frozen=True)
class _ResolvedCell:
    """1 セルの確定結果。warnings は座標つきで plan へ積む。

    `text` はセルに書く文字列、`lines` はそれを折り返した後の、描く文字の行。`spans` は、途中で
    分けられるセル(`SplitBlock`)の `lines` それぞれの、`text` での範囲。`overages_pt` は、その
    セルに幅を超える行があるときの、`lines` それぞれが幅を超える量(超えなければ 0 以下)。
    """

    text: str
    font_pt: float
    wrap: bool
    lines: tuple[str, ...]
    warnings: tuple[LayoutWarning, ...] = ()
    spans: tuple[tuple[int, int], ...] = ()
    overages_pt: tuple[float, ...] = ()

    def height_pt(self, line_height: float) -> float:
        """このセルを収めるのに要る高さ pt。`line_height` は `Table.line_height`。"""
        return len(self.lines) * self.font_pt * line_height

    def placed_lines(self) -> tuple[str, ...] | None:
        """`CellPlacement.lines` に載せる行。`text` をそのまま 1 行で描くなら None。"""
        return None if self.lines == (self.text,) else self.lines

    def part(self, start: int, end: int) -> _ResolvedCell | None:
        """`lines` の一部だけを書くセル。その範囲に行が無ければ None。切れ目の空白と改行は落とす。

        警告は、幅を超える行がその範囲にあるときだけ残す。ほかの部分の警告を付けると、出力先が
        実際の見切れを、知らされていたものと取り違える。
        """
        spans = self.spans[start:end]
        if not spans:
            return None
        overage_pt = max(self.overages_pt[start:end], default=0.0)
        return replace(
            self,
            text=self.text[spans[0][0] : spans[-1][1]],
            lines=self.lines[start:end],
            spans=spans,
            overages_pt=self.overages_pt[start:end],
            warnings=(
                tuple(replace(warning, overage_pt=overage_pt) for warning in self.warnings)
                if overage_pt > 0
                else ()
            ),
        )


def _one_line(text: str) -> str:
    """折り返さないセルでの見え方。Excel は改行を無視して 1 行で表示する。"""
    return "".join(paragraphs(text))


def _resolve_text(
    column: Column,
    text: str,
    sheet_row: int,
    width_pt: float,
    measure: TextMeasurer,
    *,
    wrappable: bool = True,
    truncatable: bool = True,
) -> _ResolvedCell:
    """文字列を幅 `width_pt` に収めた結果(表示文字列・フォント・折り返し・行数・警告)を返す。

    ヘッダ行もデータ行も同じ経路を通す。ヘッダだけ戦略を適用しないと、列幅が
    頭打ちになったときにヘッダが無警告で見切れる。

    `wrappable=False`(数値・日付)は `Wrap` 列でも折り返さず、`Truncate` 列でも
    切り詰めない。Excel は数値を折り返さず、収まらなければ「###」と表示するうえ、
    切り詰めた数値は別の値に見えてしまうため。収まらない場合は警告を積む。
    overflow 未宣言の列(狭い Fill 列など)は、入らなくても変えずに書き、警告を積む。隣のセルに
    値があると、Excel は入らない文字を表示しない。
    `truncatable=False` は、桁を守るため文字列で書く長い ID なども含む(折り返しはできる)。
    """
    fixed = (not wrappable and isinstance(column.overflow, Wrap)) or (
        not truncatable and isinstance(column.overflow, Truncate)
    )
    if column.overflow is None or fixed:
        overage_pt = measure(text, DEFAULT_FONT_PT) - width_pt
        warnings: tuple[LayoutWarning, ...] = ()
        if overage_pt > _TOLERANCE_PT:
            reason = (
                "overflow を指定していない列の文字が、"
                if column.overflow is None and wrappable
                else "数値・日付は折り返し・切り詰めができず、"
            )
            warnings = (
                LayoutWarning(
                    message=f"{reason}幅 {width_pt:.1f}pt に収まらない",
                    kind=WARNING_OVERFLOW,
                    field_name=column.field_name,
                    row=sheet_row,
                    col=column.index + 1,
                    overage_pt=overage_pt,
                ),
            )
        return _ResolvedCell(
            text=text,
            font_pt=DEFAULT_FONT_PT,
            wrap=False,
            lines=(_one_line(text),),
            warnings=warnings,
        )
    result = fit(text, width_pt, column.overflow, base_font_pt=DEFAULT_FONT_PT, measure=measure)

    warnings = _fit_warnings(
        result, width_pt, measure, field_name=column.field_name, row=sheet_row, col=column.index + 1
    )
    # 切り詰めは宣言どおりの結果だが、情報が失われるので黙らせない。
    shown = text
    if result.truncated:
        overage_pt = measure(text, result.font_pt) - width_pt
        shown = result.lines[0]
        warnings += (
            LayoutWarning(
                message=f"幅 {width_pt:.1f}pt に収まらず切り詰めた",
                kind=WARNING_TRUNCATED,
                field_name=column.field_name,
                row=sheet_row,
                col=column.index + 1,
                overage_pt=overage_pt if overage_pt > 0 else None,
            ),
        )
    return _ResolvedCell(
        text=shown,
        font_pt=result.font_pt,
        wrap=isinstance(column.overflow, Wrap),
        lines=(result.lines if isinstance(column.overflow, Wrap) else (_one_line(shown),)),
        warnings=warnings,
        spans=result.spans if isinstance(column.overflow, SplitBlock) else (),
        overages_pt=(
            tuple(measure(line, result.font_pt) - width_pt for line in result.lines)
            if result.warnings and isinstance(column.overflow, SplitBlock)
            else ()
        ),
    )


def _fit_warnings(
    result: FitResult,
    width_pt: float,
    measure: TextMeasurer,
    *,
    field_name: str | None,
    row: int,
    col: int,
) -> tuple[LayoutWarning, ...]:
    """`fit` の警告を構造化する。fit は「収まらなかった」ことを文面で返すだけで座標を知らない。"""
    # 収まらなかったのは表示する文字列(省略記号だけが残った場合はその記号)。
    overage_pt = max(measure(line, result.font_pt) for line in result.lines) - width_pt
    return tuple(
        LayoutWarning(
            message=message,
            kind=WARNING_OVERFLOW,
            field_name=field_name,
            row=row,
            col=col,
            overage_pt=overage_pt if overage_pt > 0 else None,
        )
        for message in result.warnings
    )


def _resolved_cell(
    column: Column,
    value: CellValue,
    sheet_row: int,
    width_pt: float,
    measure: TextMeasurer,
) -> _ResolvedCell:
    """データセル 1 つを幅に収めた結果を返す。表示文字列(書式適用後)で判定する。"""
    return _resolve_text(
        column,
        value.display,
        sheet_row,
        width_pt,
        measure,
        wrappable=value.wrappable,
        truncatable=value.truncatable,
    )


@dataclass(frozen=True)
class _SheetRow:
    """配置の決まったシートの 1 行。"""

    height_pt: float
    cells: tuple[CellPlacement, ...] = ()
    warnings: tuple[LayoutWarning, ...] = ()
    # 改ページを決めるのに要る大きさ。
    size: RowSize = RowSize(0.0)
    # 途中で分けられるセル。キーはシートの列。
    split: Mapping[int, _ResolvedCell] = field(default_factory=dict)

    def part(self, part: RowPart, first_row: int) -> _SheetRow:
        """`part` のぶんを、シートの `first_row` 行目から書く配置。

        高さが Excel の上限を超えるなら、複数の行に縦に結合したセルにする。
        """
        span = sheet_row_count(part.height_pt)
        if part.lines is None and span == 1 and all(c.row == first_row for c in self.cells):
            return self
        cells = [replace(cell, row=first_row, row_span=span) for cell in self.cells]
        warnings = list(self.warnings)
        if part.lines is not None:
            for n, cell in enumerate(cells):
                if cell.col not in self.split:
                    continue
                resolved = self.split[cell.col].part(*part.lines)
                warnings = [warning for warning in warnings if warning.col != cell.col]
                if resolved is not None:
                    warnings += resolved.warnings
                if resolved is None:
                    cells[n] = replace(cell, value=None, lines=None)
                elif resolved != self.split[cell.col]:
                    cells[n] = replace(cell, value=resolved.text, lines=resolved.placed_lines())
        return replace(
            self,
            height_pt=part.height_pt,
            cells=tuple(cells),
            warnings=tuple(replace(warning, row=first_row) for warning in warnings),
        )


def _value_cell(
    column: Column,
    value: CellValue,
    resolved: _ResolvedCell,
    sheet_row: int,
    *,
    font: str | None,
    border: BorderStyle | None = None,
    col_span: int = 1,
) -> CellPlacement:
    """値を書くセル(データ・合計・`KeyValue` の値)の配置。"""
    return CellPlacement(
        row=sheet_row,
        col=column.index + 1,
        col_span=col_span,
        # 型を保った値(表示文字列ではない)と、その解読・表示に要る情報。
        # 文字列だけは overflow 戦略で変わりうる(Truncate の切り詰め)ので、
        # 確定した表示文字列を書く。
        value=(resolved.text if value.kind == "text" and value.value is not None else value.value),
        value_kind=value.kind,
        number_format=value.number_format,
        font_pt=resolved.font_pt,
        font_name=font,
        wrap=resolved.wrap,
        bold=column.bold,
        align=column.align,
        valign=column.valign or DEFAULT_VALIGN,
        border=border,
        lines=(
            resolved.placed_lines()
            if value.kind == "text" or value.value is None
            else resolved.lines
        ),
    )


def _table_row(
    table: Table,
    columns: list[Column],
    values: list[CellValue],
    sheet_row: int,
    column_widths: dict[int, float],
    measure: TextMeasurer,
) -> _SheetRow:
    """表の 1 行(データ行か合計行)。行の高さは行内のセルの高さの最大値。"""
    resolved = [
        _resolved_cell(
            column, value, sheet_row, usable_width_pt(column_widths[column.index]), measure
        )
        for column, value in zip(columns, values)
    ]
    one_line_pt = DEFAULT_FONT_PT * table.line_height
    height_pt = max((cell.height_pt(table.line_height) for cell in resolved), default=one_line_pt)
    fixed = [cell.height_pt(table.line_height) for cell in resolved if not cell.spans]
    return _SheetRow(
        height_pt=height_pt,
        size=RowSize(
            height_pt,
            splittable=any(isinstance(column.overflow, SplitBlock) for column in columns),
            fixed_pt=max(fixed, default=0.0),
            lines=max((len(cell.spans) for cell in resolved), default=0),
            line_pt=one_line_pt,
        ),
        split={column.index + 1: cell for column, cell in zip(columns, resolved) if cell.spans},
        cells=tuple(
            _value_cell(column, value, cell, sheet_row, font=table.font, border=table.border)
            for column, value, cell in zip(columns, values, resolved)
        ),
        warnings=tuple(warning for cell in resolved for warning in cell.warnings),
    )


def _total_values(table: Table, columns: list[Column], rows: list[Any]) -> list[CellValue] | None:
    """合計行の値。どの列にも `total` が無ければ合計行は作らない。"""
    if all(column.total is None for column in columns):
        if table.total_label is not None:
            raise ValueError('total_label には、Layout(total="sum") を付けた列が要る')
        return None
    if table.total_label is not None and columns[0].total is not None:
        raise ValueError("1 列目に total を付けると、total_label を書く場所が無い")
    empty, label = CellValue(None, "text", None, ""), table.total_label
    first = CellValue(label, "text", None, label) if label is not None else empty
    return [
        total_value(column, rows) if column.total is not None else (first if n == 0 else empty)
        for n, column in enumerate(columns)
    ]


@dataclass(frozen=True)
class BlockWidths:
    """表の外のブロックが使える列の幅 pt。"""

    # 表の各列の幅。
    columns: tuple[float, ...]
    # 表の右に残る幅。0 なら、表が印字幅を使い切っている。
    spare_pt: float = 0.0

    @classmethod
    def of(cls, column_widths: dict[int, float], page: Page) -> BlockWidths:
        columns = tuple(width for _, width in sorted(column_widths.items()))
        spare_pt = page.printable_size_pt()[0] - sum(columns)
        return cls(columns, spare_pt if spare_pt > _TOLERANCE_PT else 0.0)

    def span(self, first: int, needed_pt: float) -> tuple[float, ...]:
        """幅 `needed_pt` の文字を `first` 列目(0 始まり)から書くのに使う列の幅。

        表の右端までに入りきらないときだけ、表の右の空きも使う。狭い表に付けた表題や日付が、
        空きがあるのに折り返したり見切れたりするのを防ぐ。
        """
        columns = self.columns[first:]
        if not columns and column_to_content_width(self.spare_pt) <= 0.0:
            raise LayoutError("KeyValue の値を書く列が無い(2 列以上の表が要る)")
        if self.spare_pt and (not columns or needed_pt > usable_width_pt(*columns)):
            return (*columns, self.spare_pt)
        return columns


def _text_row(
    block: Text,
    sheet_row: int,
    widths: BlockWidths,
    table: Table,
    count: int,
    measure: TextMeasurer,
) -> _SheetRow:
    """`Text` の行。表の幅に結合したセルに、折り返して書く。"""
    text = block.shown(count)
    columns = widths.span(0, max(measure(line, block.font_pt) for line in paragraphs(text)))
    width_pt = usable_width_pt(*columns)
    result = fit(text, width_pt, Wrap(), base_font_pt=block.font_pt, measure=measure)
    cell = CellPlacement(
        row=sheet_row,
        col=1,
        col_span=len(columns),
        value=text,
        font_pt=block.font_pt,
        font_name=table.font,
        wrap=True,
        bold=block.bold,
        align=block.align,
        lines=None if result.lines == (text,) else result.lines,
    )
    return _SheetRow(
        height_pt=result.line_count * block.font_pt * table.line_height,
        cells=(cell,),
        warnings=_fit_warnings(result, width_pt, measure, field_name=None, row=sheet_row, col=1),
    )


def _key_value_rows(
    block: KeyValue,
    first_row: int,
    widths: BlockWidths,
    table: Table,
    info: Any,
    measure: TextMeasurer,
) -> list[_SheetRow]:
    """`KeyValue` の行。項目名は 1 列目、値は残りの列を結合したセルに書く。"""
    placed: list[_SheetRow] = []
    for sheet_row, column in enumerate(key_value_columns(block), start=first_row):
        label = _resolve_text(
            replace(column, index=0, overflow=Wrap()),
            column.header,
            sheet_row,
            usable_width_pt(widths.columns[0]),
            measure,
        )
        value = _cell_value(column, info, sheet_row)
        # 折り返す値は、最も長い 1 行が入れば足りる。
        lines = paragraphs(value.display) if isinstance(column.overflow, Wrap) else [value.display]
        columns = widths.span(1, max(measure(line, DEFAULT_FONT_PT) for line in lines))
        resolved = _resolved_cell(column, value, sheet_row, usable_width_pt(*columns), measure)
        placed.append(
            _SheetRow(
                height_pt=max(cell.height_pt(table.line_height) for cell in (label, resolved)),
                cells=(
                    CellPlacement(
                        row=sheet_row,
                        col=1,
                        value=label.text,
                        font_pt=label.font_pt,
                        font_name=table.font,
                        wrap=label.wrap,
                        valign=column.valign or DEFAULT_VALIGN,
                        lines=label.placed_lines(),
                    ),
                    _value_cell(
                        column,
                        value,
                        resolved,
                        sheet_row,
                        font=table.font,
                        col_span=len(columns),
                    ),
                ),
                warnings=(*label.warnings, *resolved.warnings),
            )
        )
    return placed


def _block_rows(
    blocks: Sequence[Block],
    first_row: int,
    widths: BlockWidths,
    table: Table,
    count: int,
    info: Any,
    measure: TextMeasurer,
) -> list[_SheetRow]:
    """表の前(後)のブロックを、上から順にシートの行へ割り付ける。"""
    placed: list[_SheetRow] = []
    for block in blocks:
        sheet_row = first_row + len(placed)
        if isinstance(block, Text):
            placed.append(_text_row(block, sheet_row, widths, table, count, measure))
        elif isinstance(block, Spacer):
            placed.append(_SheetRow(height_pt=block.height.to_pt()))
        elif isinstance(block, KeyValue):
            placed += _key_value_rows(block, sheet_row, widths, table, info, measure)
        else:
            raise TypeError(f"未知のブロック: {block!r}")
    return placed


def row_count(blocks: Sequence[Block]) -> int:
    """表の前(後)のブロックが使うシートの行数。"""
    return sum(len(key_value_columns(b)) if isinstance(b, KeyValue) else 1 for b in blocks)


def resolve_key_value_heights(
    block: KeyValue,
    info: Any,
    widths: BlockWidths,
    table: Table,
    *,
    measure: TextMeasurer = default_measure,
) -> list[float]:
    """`KeyValue` の各項目の行の高さ pt。"""
    rows = _key_value_rows(block, 1, widths, table, info, measure)
    return [placed.height_pt for placed in rows]


def resolve_header_height(
    table: Table,
    column_widths: dict[int, float],
    *,
    header_row: int = 1,
    measure: TextMeasurer = default_measure,
) -> float:
    """ヘッダ行の高さ pt。`column_widths` は `resolve_column_widths` の結果。"""
    headers = _resolve_headers(_columns(table), column_widths, header_row, measure)
    return _header_height_pt(table.line_height, headers)


def _resolve_headers(
    columns: list[Column], column_widths: dict[int, float], header_row: int, measure: TextMeasurer
) -> list[_ResolvedCell]:
    """ヘッダを、データ行と同じ経路で列幅に収める。"""
    return [
        _resolve_text(
            column, column.header, header_row, usable_width_pt(column_widths[column.index]), measure
        )
        for column in columns
    ]


def key_value_labels(body: Body) -> list[str]:
    """1 列目に書く `KeyValue` の項目名。1 列目の幅を決めるのに使う。"""
    block = body.key_value
    return [column.header for column in key_value_columns(block)] if block is not None else []


def solve(
    page: Page,
    body: Body | Table | Sequence[Block],
    rows: list[Any],
    *,
    info: Any = None,
    measure: TextMeasurer = default_measure,
    sheet_name: str | None = None,
) -> PlacementPlan:
    """制約解決のエントリポイント。PlacementPlan を返す純粋関数。

    列幅・行高・改ページを解決し、シート座標(1 始まり)へ写して PlacementPlan を組み立てる。
    シートには、表の前のブロック・ヘッダ・データ・合計行・表の後のブロックの順に積む。
    幅も高さも pt で載せる(Excel の単位への変換は backend が行う)。`info` は `KeyValue` に書く値。
    `sheet_name` はそのまま plan に載せる(backend が自分で決めないように)。
    """
    return solve_rows(page, body, rows, info=info, measure=measure, sheet_name=sheet_name)[0]


def solve_rows(
    page: Page,
    body: Body | Table | Sequence[Block],
    rows: list[Any],
    *,
    info: Any = None,
    measure: TextMeasurer = default_measure,
    sheet_name: str | None = None,
) -> tuple[PlacementPlan, dict[int, int]]:
    """`solve` の本体。シートの行 → データ行のインデックス(0 始まり)の対応も返す。

    `SplitBlock` の行はシートの複数の行に書くので、シートの行からデータの行を計算では求められない。
    縦に結合したセルは、先頭の行だけを載せる。
    """
    body = body if isinstance(body, Body) else parse_body(body)
    table = body.table
    # Table は生成後に書き換えられるので、宣言時の検査をここでも通す。
    check_table_style(table.header_style, table.border, table.font)
    check_line_height(table.line_height)
    columns = _columns(table)
    if body.blocks != (table,) and not columns:
        raise LayoutError("表に列が無く、ほかのブロックを置く幅が決まらない")

    header_row = 1 + row_count(body.before)
    first_data_row = header_row + 1
    column_widths_pt = resolve_column_widths(
        table,
        rows,
        page,
        measure=measure,
        labels=key_value_labels(body),
        header_row=header_row,
    )
    widths = [column_widths_pt[column.index] for column in columns]

    block_widths = BlockWidths.of(column_widths_pt, page)
    before = _block_rows(body.before, 1, block_widths, table, len(rows), info, measure)
    for sheet_row, placed in enumerate(before, start=1):
        _check_row_height(placed.height_pt, f"シートの {sheet_row} 行目")

    # 改ページはヘッダの実高に依存する(repeat_header で毎ページ差し引くため)ので、
    # 先に解決しておく。
    headers = _resolve_headers(columns, column_widths_pt, header_row, measure)
    header_height_pt = _header_height_pt(table.line_height, headers)

    # ヘッダより下の行。データ行、合計行、表の後のブロックの順。
    row_values = [
        [_cell_value(column, row, sheet_row) for column in columns]
        for sheet_row, row in enumerate(rows, start=first_data_row)
    ]
    totals = _total_values(table, columns, rows)
    if totals is not None:
        row_values.append(totals)
    below = [
        _table_row(table, columns, values, sheet_row, column_widths_pt, measure)
        for sheet_row, values in enumerate(row_values, start=first_data_row)
    ]
    below += _block_rows(
        body.after, first_data_row + len(below), block_widths, table, len(rows), info, measure
    )

    def name_of(index: int, added: int) -> str | None:
        return None if index < len(rows) else f"シートの {first_data_row + index + added} 行目"

    # データ行だけが分けられる。合計行は、分けると二重に数えて見える。
    parts = resolve_row_parts(
        table,
        {
            n: placed.size if n < len(rows) else RowSize(placed.height_pt)
            for n, placed in enumerate(below)
        },
        page,
        header_height_pt=header_height_pt,
        before_pt=sum(placed.height_pt for placed in before),
        name_of=name_of,
    )

    # ヘッダ行。位置の指定が無ければ、その列のデータに揃える。
    header_style = table.header_style if table.header_style is not None else HeaderStyle()
    header = _SheetRow(
        height_pt=header_height_pt,
        cells=tuple(
            CellPlacement(
                row=header_row,
                col=column.index + 1,
                value=resolved.text,
                font_pt=resolved.font_pt,
                font_name=table.font,
                wrap=resolved.wrap,
                bold=header_style.bold,
                align=header_style.align or column.align,
                valign=header_style.valign or column.valign or DEFAULT_VALIGN,
                background=header_style.background,
                border=table.border,
                lines=resolved.placed_lines(),
            )
            for column, resolved in zip(columns, headers)
        ),
        warnings=tuple(warning for resolved in headers for warning in resolved.warnings),
    )

    plan = PlacementPlan(
        header_rows=1 if table.repeat_header else 0,
        header_first_row=header_row,
        line_height=table.line_height,
        page=_page_setup(page, sum(part.new_page for part in parts) + 1, measure),
        sheet_name=sheet_name,
        column_widths={column.index + 1: width for column, width in zip(columns, widths)},
        warnings=narrow_margin_warnings(page),
    )
    for sheet_row, placed in enumerate([*before, header], start=1):
        plan.cells.extend(placed.cells)
        plan.warnings.extend(placed.warnings)
        plan.row_heights[sheet_row] = placed.height_pt
    data_rows: dict[int, int] = {}
    for part in parts:
        sheet_row = len(plan.row_heights) + 1
        if part.new_page:
            plan.page_breaks.append(PageBreak(before_row=sheet_row))
        if part.index < len(rows):
            data_rows[sheet_row] = part.index
        placed = below[part.index].part(part, sheet_row)
        plan.cells.extend(placed.cells)
        plan.warnings.extend(placed.warnings)
        span = sheet_row_count(part.height_pt)
        for n in range(span):
            plan.row_heights[sheet_row + n] = part.height_pt / span

    last_col = max((cell.col + cell.col_span - 1 for cell in plan.cells), default=0)
    if last_col > len(columns):
        plan.column_widths[last_col] = block_widths.spare_pt
    # 印刷範囲はすべての行 × 使っている列。列が無ければ指定しない。
    if columns:
        plan.print_area = CellRange(
            first_row=1, first_col=1, last_row=len(plan.row_heights), last_col=last_col
        )

    return plan, data_rows
