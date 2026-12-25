"""制約解決層のテスト(第3段〜第5段)。

solver は純粋関数なので、ファイル I/O・openpyxl なしで検証できる。
文字幅計測は決定的な計測器を注入し、期待値を環境非依存にする。

このファイルは
  第3段: resolve_column_widths(列幅)
  第4段: resolve_row_heights / resolve_page_breaks(行高・改ページ)
  第5段: solve(PlacementPlan 組み立て・JSON 直列化)
を扱う。
"""

import math
import traceback
from datetime import date
from decimal import Decimal
from typing import Annotated, Any

import pytest
from pydantic import BaseModel

from schemaxl.core.errors import LayoutError
from schemaxl.core.model import Auto, Fill, Layout, Table, Width, normalize_width
from schemaxl.core.overflow import Shrink, Truncate, Wrap
from schemaxl.core.page import A4
from schemaxl.core.units import mm, pt

# --- 決定的な計測器 -------------------------------------------------------

# A4 縦・余白 15mm の印字可能幅(pt)。テストの期待値計算に使う。
PRINTABLE_WIDTH_PT = mm(210).to_pt() - 2 * mm(15).to_pt()
PAGE = A4(orientation="portrait", margin=mm(15))


# 1 行の高さ(フォントサイズ比)。Excel の標準の行は 11pt の文字で 15pt。
LINE_HEIGHT = 15 / 11

# 列幅のうち文字を置ける幅。画面では 1 単位が 7px に丸められ、印刷時(数字の本来の幅)より
# 狭くなる。全体の px は切り捨てられ、さらに左右の余白と枠線で 5px 減る。
_PX = 72 / 96
_PRINTED_UNIT_PT = 11 * 1038 / 2048


def usable(column_pt: float) -> float:
    return (math.floor(column_pt / _PRINTED_UNIT_PT * 7 + 1e-6) - 5) * _PX


def column_for(content_pt: float) -> float:
    return (math.ceil(content_pt / _PX - 1e-6) + 5) / 7 * _PRINTED_UNIT_PT


def char_measure(text: str, font_pt: float) -> float:
    """1 文字 = font_pt の等幅計測器。"""
    return len(text) * font_pt


def zero_measure(text: str, font_pt: float) -> float:
    """内容幅を 0 とみなす計測器。min / Fill の効果を内容から切り離したいとき用。"""
    return 0.0


# --- 第3段: 列幅解決 -----------------------------------------------------


def test_auto_width_does_not_shrink_below_its_min() -> None:
    class Row(BaseModel):
        name: Annotated[str, Layout(header="名", width=Auto(min=mm(30)))]

    table = Table(bind=Row)
    widths = resolve(table, [{"name": "x"}], measure=zero_measure)
    assert widths[0] == pytest.approx(mm(30).to_pt())


def test_auto_width_grows_to_content_when_larger_than_min() -> None:
    class Row(BaseModel):
        name: Annotated[str, Layout(header="名", width=Auto(min=mm(1)))]

    table = Table(bind=Row)
    # 内容 "abcdefghij" = 10 文字 × 11pt(DEFAULT_FONT_PT)= 110pt と余白 > min。
    widths = resolve(table, [{"name": "abcdefghij"}], measure=char_measure)
    assert widths[0] == pytest.approx(column_for(10 * 11.0))


def test_auto_width_is_capped_by_max() -> None:
    class Row(BaseModel):
        long: Annotated[str, Layout(header="長", width=Auto(max=mm(50)), overflow=Wrap())]

    table = Table(bind=Row)
    widths = resolve(table, [{"long": "あ" * 40}], measure=char_measure)
    assert widths[0] == pytest.approx(mm(50).to_pt())


def test_auto_width_falls_back_to_min_as_the_cap_when_overflow_is_declared() -> None:
    # max 未指定でも overflow があれば上限を課す。でないと内容幅を丸取りして
    # Wrap / Shrink が永久に発動しない。
    class Row(BaseModel):
        long: Annotated[str, Layout(header="長", width=Auto(min=mm(30)), overflow=Wrap())]

    table = Table(bind=Row)
    widths = resolve(table, [{"long": "あ" * 40}], measure=char_measure)
    assert widths[0] == pytest.approx(mm(30).to_pt())


def test_auto_width_is_uncapped_without_an_overflow_strategy() -> None:
    # 戦略が無い列は切り詰める術がないので、従来どおり内容幅を確保する。
    class Row(BaseModel):
        long: Annotated[str, Layout(header="長", width=Auto(min=mm(30)))]

    table = Table(bind=Row)
    widths = resolve(table, [{"long": "あ" * 40}], measure=char_measure)
    assert widths[0] == pytest.approx(column_for(40 * 11.0))


def test_auto_max_is_ignored_without_an_overflow_strategy() -> None:
    """戦略が無い列は max を宣言していても切り詰めない。

    切り詰めると溢れた分を引き取る術がなく、折り返しも縮小も警告もないまま
    見切れた帳票が strict=True でも書き出されてしまう。
    """

    class Row(BaseModel):
        long: Annotated[str, Layout(header="長", width=Auto(max=mm(20)))]

    table = Table(bind=Row)
    widths = resolve(table, [{"long": "あ" * 40}], measure=char_measure)
    assert widths[0] == pytest.approx(column_for(40 * 11.0))


def test_auto_width_without_bounds_falls_back_to_an_even_share() -> None:
    class Row(BaseModel):
        a: Annotated[str, Layout(header="a", width=Auto(), overflow=Wrap())]
        b: Annotated[str, Layout(header="b", width=Auto(), overflow=Wrap())]

    table = Table(bind=Row)
    widths = resolve(table, [{"a": "あ" * 40, "b": "あ" * 40}], measure=char_measure)
    assert widths[0] == pytest.approx(PRINTABLE_WIDTH_PT / 2)
    assert widths[1] == pytest.approx(PRINTABLE_WIDTH_PT / 2)


def test_auto_width_keeps_content_that_already_fits_under_the_cap() -> None:
    class Row(BaseModel):
        short: Annotated[str, Layout(header="短", width=Auto(max=mm(50)), overflow=Wrap())]

    table = Table(bind=Row)
    widths = resolve(table, [{"short": "あい"}], measure=char_measure)
    # ヘッダ "短" 1 文字 と本文 2 文字。上限に届かないので内容幅のまま。
    assert widths[0] == pytest.approx(column_for(2 * 11.0))


def test_auto_max_below_min_is_rejected() -> None:
    with pytest.raises(ValueError, match="max"):
        Auto(min=mm(50), max=mm(30))


def test_fill_column_takes_the_remaining_width() -> None:
    class Row(BaseModel):
        code: Annotated[str, Layout(header="コード", width=Auto(min=mm(30)))]
        note: Annotated[str, Layout(header="備考", width=Fill)]

    table = Table(bind=Row)
    widths = resolve(table, [{"code": "x", "note": "y"}], measure=zero_measure)
    auto = mm(30).to_pt()
    assert widths[0] == pytest.approx(auto)
    assert widths[1] == pytest.approx(PRINTABLE_WIDTH_PT - auto)


def test_multiple_fill_columns_split_the_remaining_width_equally() -> None:
    class Row(BaseModel):
        a: Annotated[str, Layout(header="a", width=Fill)]
        b: Annotated[str, Layout(header="b", width=Fill)]

    table = Table(bind=Row)
    widths = resolve(table, [{"a": "x", "b": "y"}], measure=zero_measure)
    assert widths[0] == pytest.approx(PRINTABLE_WIDTH_PT / 2)
    assert widths[1] == pytest.approx(PRINTABLE_WIDTH_PT / 2)


def test_fixed_columns_exceeding_printable_width_raise_layout_error() -> None:
    # 仕様決定1: 固定(Auto)列の合計が印字可能幅を超えたら LayoutError、
    # 超過量をメッセージ/属性に含める。
    class Row(BaseModel):
        left: Annotated[str, Layout(header="左", width=Auto(min=mm(150)))]
        right: Annotated[str, Layout(header="右", width=Auto(min=mm(150)))]

    table = Table(bind=Row)
    with pytest.raises(LayoutError) as exc:
        resolve(table, [{"left": "x", "right": "y"}], measure=zero_measure)

    expected_overage = 2 * mm(150).to_pt() - PRINTABLE_WIDTH_PT
    assert exc.value.overage_pt == pytest.approx(expected_overage)
    assert "超過" in str(exc.value)


def test_fill_column_without_room_for_its_minimum_raises_layout_error() -> None:
    # 残り幅が最小幅に足りないなら、幅 0 の列を黙って作らず落とす。
    class Row(BaseModel):
        big: Annotated[str, Layout(header="大", width=Auto(min=mm(180)))]
        rest: Annotated[str, Layout(header="残", width=Fill)]

    from schemaxl.core.solver import MIN_COLUMN_WIDTH_PT

    table = Table(bind=Row)
    with pytest.raises(LayoutError) as exc:
        resolve(table, [{"big": "x", "rest": "y"}], measure=zero_measure)

    remaining = PRINTABLE_WIDTH_PT - mm(180).to_pt()
    assert exc.value.overage_pt == pytest.approx(MIN_COLUMN_WIDTH_PT - remaining)
    assert "不足" in str(exc.value)


def test_fill_column_is_never_narrower_than_its_declared_minimum() -> None:
    class Row(BaseModel):
        big: Annotated[str, Layout(header="大", width=Auto(min=mm(100)))]
        rest: Annotated[str, Layout(header="残", width=Fill(min=mm(60)))]

    table = Table(bind=Row)
    widths = resolve(table, [{"big": "x", "rest": "y"}], measure=zero_measure)
    assert widths[1] >= mm(60).to_pt()
    assert widths[1] == pytest.approx(PRINTABLE_WIDTH_PT - mm(100).to_pt())


def test_fill_columns_receive_their_minimums_then_share_the_surplus_equally() -> None:
    class Row(BaseModel):
        a: Annotated[str, Layout(header="a", width=Fill(min=mm(20)))]
        b: Annotated[str, Layout(header="b", width=Fill(min=mm(80)))]

    table = Table(bind=Row)
    widths = resolve(table, [{"a": "x", "b": "y"}], measure=zero_measure)
    # 余りは等分されるので、幅の差は下限の差そのものになる。
    assert widths[1] - widths[0] == pytest.approx(mm(80).to_pt() - mm(20).to_pt())
    assert widths[0] + widths[1] == pytest.approx(PRINTABLE_WIDTH_PT)


def test_fill_class_reference_and_instance_are_equivalent() -> None:
    class ByClass(BaseModel):
        a: Annotated[str, Layout(header="a", width=Fill)]

    class ByInstance(BaseModel):
        a: Annotated[str, Layout(header="a", width=Fill())]

    rows = [{"a": "x"}]
    assert resolve(Table(bind=ByClass), rows, measure=zero_measure) == resolve(
        Table(bind=ByInstance), rows, measure=zero_measure
    )


def test_normalize_width_instantiates_class_references() -> None:
    assert normalize_width(Fill) == Fill()
    assert normalize_width(Auto) == Auto()
    assert normalize_width(Auto(min=mm(10))) == Auto(min=mm(10))


def test_normalize_width_rejects_non_width() -> None:
    with pytest.raises(TypeError):
        normalize_width("Fill")  # type: ignore[arg-type]


def test_width_subclasses_share_a_common_base() -> None:
    assert isinstance(Fill(), Width)
    assert isinstance(Auto(), Width)


# --- 第4段: 行高解決 -----------------------------------------------------


def test_wrap_row_height_reflects_wrapped_line_count() -> None:
    from schemaxl.core.solver import resolve_row_heights

    class Row(BaseModel):
        name: Annotated[str, Layout(header="名", width=Auto(), overflow=Wrap())]

    table = Table(bind=Row)
    # 幅 30pt。char_measure・font 11pt では 1 行 2 文字。5 文字 → 3 行。
    heights = resolve_row_heights(table, [{"name": "あいうえお"}], {0: 30.0}, measure=char_measure)
    assert heights[0] == pytest.approx(3 * 11.0 * LINE_HEIGHT)


def test_wrap_in_an_auto_column_actually_increases_the_row_height() -> None:
    """Auto 列でも Wrap が効くこと(内容幅を丸取りして戦略が死んでいた回帰)。"""
    from schemaxl.core.solver import resolve_column_widths, resolve_row_heights

    class Row(BaseModel):
        long: Annotated[str, Layout(header="長", width=Auto(min=mm(30)), overflow=Wrap())]

    table = Table(bind=Row)
    rows = [{"long": "あ" * 40}]
    widths = resolve_column_widths(table, rows, PAGE, measure=char_measure)
    heights = resolve_row_heights(table, rows, widths, measure=char_measure)
    # 幅 30mm のうち文字を置けるのは 75.75pt。11pt の文字は 6 文字ぶんで、40 文字なら 7 行。
    assert heights[0] == pytest.approx(7 * 11.0 * LINE_HEIGHT)


def test_shrink_row_height_stays_single_line() -> None:
    from schemaxl.core.solver import resolve_row_heights

    class Row(BaseModel):
        code: Annotated[str, Layout(header="コード", width=Auto(), overflow=Shrink(min_pt=1))]

    table = Table(bind=Row)
    # 10 文字 × 11pt = 110pt を、文字を置ける幅 49.5pt へ。font = 11*49.5/110 = 4.95pt、1 行。
    widths = {0: column_for(49.5)}
    heights = resolve_row_heights(table, [{"code": "abcdefghij"}], widths, measure=char_measure)
    assert heights[0] == pytest.approx(1 * 4.95 * LINE_HEIGHT)


def test_row_height_is_the_max_across_columns() -> None:
    from schemaxl.core.solver import resolve_row_heights

    class Row(BaseModel):
        tall: Annotated[str, Layout(header="長", width=Auto(), overflow=Wrap())]
        short: Annotated[str, Layout(header="短", width=Auto(), overflow=Wrap())]

    table = Table(bind=Row)
    # tall は 30pt 幅で 3 行、short は広い幅で 1 行 → 行高は 3 行ぶん。
    heights = resolve_row_heights(
        table,
        [{"tall": "あいうえお", "short": "x"}],
        {0: 30.0, 1: 1000.0},
        measure=char_measure,
    )
    assert heights[0] == pytest.approx(3 * 11.0 * LINE_HEIGHT)


# --- 第4段: 改ページ解決 -------------------------------------------------

PRINTABLE_HEIGHT_PT = mm(297).to_pt() - 2 * mm(15).to_pt()


def _one_col_table(repeat_header: bool = True) -> Table:
    class Row(BaseModel):
        name: Annotated[str, Layout(header="名", width=Fill)]

    return Table(bind=Row, repeat_header=repeat_header)


def test_page_break_inserted_before_row_that_would_overflow() -> None:
    from schemaxl.core.solver import resolve_page_breaks

    table = _one_col_table(repeat_header=True)
    header_h = 11.0 * LINE_HEIGHT
    avail = PRINTABLE_HEIGHT_PT - header_h
    h = 0.4 * avail  # 1 ページに 2 行まで
    row_heights = {0: h, 1: h, 2: h, 3: h}
    # row0+row1 = 0.8 ≤ 1、+row2 = 1.2 > 1 → row2 の前で改ページ。
    assert resolve_page_breaks(table, row_heights, PAGE) == [2]


def test_repeat_header_reduces_available_height() -> None:
    from schemaxl.core.solver import resolve_page_breaks

    header_h = 11.0 * LINE_HEIGHT
    # 2 行の合計がヘッダぶんだけ印字可能高を超える高さ。
    h = (PRINTABLE_HEIGHT_PT - header_h) / 2 + 1
    row_heights = {0: h, 1: h}

    # ヘッダ繰り返しありでは収まらず改ページ。
    assert resolve_page_breaks(_one_col_table(repeat_header=True), row_heights, PAGE) == [1]
    # 繰り返さなくても 1 ページ目にはヘッダが載るので、やはり収まらない。
    assert resolve_page_breaks(_one_col_table(repeat_header=False), row_heights, PAGE) == [1]


def test_header_counts_only_on_the_first_page_without_repeat_header() -> None:
    """repeat_header=False でも 1 ページ目はヘッダのぶんを差し引き、2 ページ目以降は差し引かない。"""
    from schemaxl.core.solver import resolve_page_breaks

    tall_header = 4 * 11.0 * LINE_HEIGHT
    # 1 ページ目: ヘッダ + 2 行は収まらない。2 ページ目以降: ヘッダが無いので 2 行収まる。
    h = (PRINTABLE_HEIGHT_PT - tall_header) / 2 + 1
    row_heights = {0: h, 1: h, 2: h, 3: h}
    table = _one_col_table(repeat_header=False)

    assert resolve_page_breaks(table, row_heights, PAGE, header_height_pt=tall_header) == [1, 3]


def test_first_row_moves_to_page_two_when_it_cannot_fit_under_the_header() -> None:
    """ヘッダの下に入らないが 1 ページには収まる先頭行は、ヘッダ直後で改ページして送る。"""
    from schemaxl.core.solver import resolve_page_breaks

    tall_header = 24 * 11.0 * LINE_HEIGHT
    h = PRINTABLE_HEIGHT_PT - tall_header + 1
    table = _one_col_table(repeat_header=False)

    assert resolve_page_breaks(table, {0: h}, PAGE, header_height_pt=tall_header) == [0]


def test_row_taller_than_page_raises_layout_error() -> None:
    # 仕様決定3: 1 行がページ印字可能高を超える(avoid_row と矛盾)→ LayoutError。
    from schemaxl.core.solver import resolve_page_breaks

    table = _one_col_table(repeat_header=True)
    header_h = 11.0 * LINE_HEIGHT
    avail = PRINTABLE_HEIGHT_PT - header_h
    too_tall = avail + 100.0
    with pytest.raises(LayoutError) as exc:
        resolve_page_breaks(table, {0: too_tall}, PAGE)
    assert exc.value.row == 0
    assert exc.value.overage_pt == pytest.approx(too_tall - avail)
    assert "行 0" in str(exc.value)


def test_break_inside_auto_is_rejected_instead_of_silently_ignored() -> None:
    # Excel の行は紙をまたげないため "auto" は未対応。指定しても無視されるのではなく、
    # 宣言の時点で拒否する。
    with pytest.raises(ValueError, match="break_inside"):
        Table(break_inside="auto")  # type: ignore[arg-type]


def test_break_inside_mutated_after_construction_is_rejected_by_the_solver() -> None:
    # Table は可変。生成後に書き換えられた未対応の値も、黙って avoid_row 扱いにしない。
    from schemaxl.core.solver import resolve_page_breaks

    table = _one_col_table()
    table.break_inside = "auto"  # type: ignore[assignment]
    with pytest.raises(ValueError, match="break_inside"):
        resolve_page_breaks(table, {0: 10.0}, PAGE)


# --- 第5段: solve / PlacementPlan ----------------------------------------


class AllergyRow(BaseModel):
    child_name: Annotated[str, Layout(header="児童名", width=Auto(min=mm(30)), overflow=Wrap())]
    allergens: Annotated[
        list[str], Layout(header="アレルゲン", width=Fill, join="、", overflow=Shrink(min_pt=8))
    ]


def _solve_allergy():
    from schemaxl.core.solver import solve

    table = Table(bind=AllergyRow, repeat_header=True)
    rows = [
        {"child_name": "山田", "allergens": ["卵", "乳"]},
        {"child_name": "佐藤", "allergens": ["小麦", "そば"]},
    ]
    return solve(PAGE, table, rows, measure=char_measure)


def test_solve_places_headers_on_the_first_sheet_row() -> None:
    plan = _solve_allergy()
    header_cells = {c.col: c.value for c in plan.cells if c.row == 1}
    assert header_cells == {1: "児童名", 2: "アレルゲン"}


def test_solve_joins_list_values_with_the_configured_separator() -> None:
    plan = _solve_allergy()
    # allergens 列(col 2)の 1 行目データ(row 2)。
    cell = next(c for c in plan.cells if c.row == 2 and c.col == 2)
    assert cell.value == "卵、乳"


def test_solve_marks_wrap_cells_and_not_shrink_cells() -> None:
    plan = _solve_allergy()
    name_cell = next(c for c in plan.cells if c.row == 2 and c.col == 1)
    allergen_cell = next(c for c in plan.cells if c.row == 2 and c.col == 2)
    assert name_cell.wrap is True  # child_name は Wrap
    assert allergen_cell.wrap is False  # allergens は Shrink(折り返さない)


def test_solve_sets_header_rows_for_repeat_header() -> None:
    plan = _solve_allergy()
    assert plan.header_rows == 1


def test_solve_records_column_and_row_dimensions() -> None:
    plan = _solve_allergy()
    # 1 始まり列で列幅を持つ。ヘッダ行 + データ 2 行の高さを持つ。
    assert set(plan.column_widths) == {1, 2}
    assert set(plan.row_heights) == {1, 2, 3}


def test_solve_records_the_page_setup_it_laid_out_against() -> None:
    plan = _solve_allergy()
    assert plan.page is not None
    assert plan.page.paper == "A4"
    assert plan.page.orientation == "portrait"
    assert plan.page.width_pt == pytest.approx(mm(210).to_pt())
    assert plan.page.height_pt == pytest.approx(mm(297).to_pt())
    for margin in (
        plan.page.margin_top_pt,
        plan.page.margin_right_pt,
        plan.page.margin_bottom_pt,
        plan.page.margin_left_pt,
    ):
        assert margin == pytest.approx(mm(15).to_pt())


def test_page_setup_is_consistent_with_the_printable_area_used_for_layout() -> None:
    """plan のページ設定と、列幅・改ページの根拠になった印字可能領域が一致すること。

    この 2 つがずれると backend が正しく書き出しても紙の上で改ページがずれる。
    """
    plan = _solve_allergy()
    assert plan.page is not None
    printable_width, printable_height = PAGE.printable_size_pt()
    width = plan.page.width_pt - plan.page.margin_left_pt - plan.page.margin_right_pt
    height = plan.page.height_pt - plan.page.margin_top_pt - plan.page.margin_bottom_pt
    assert width == pytest.approx(printable_width)
    assert height == pytest.approx(printable_height)


def test_landscape_swaps_the_paper_dimensions() -> None:
    from schemaxl.core.solver import solve

    table = Table(bind=AllergyRow, repeat_header=True)
    rows = [{"child_name": "山田", "allergens": ["卵"]}]
    plan = solve(A4(orientation="landscape", margin=mm(15)), table, rows, measure=char_measure)
    assert plan.page is not None
    assert plan.page.orientation == "landscape"
    assert plan.page.width_pt == pytest.approx(mm(297).to_pt())
    assert plan.page.height_pt == pytest.approx(mm(210).to_pt())


def test_page_margin_defaults_to_zero_when_unspecified() -> None:
    from schemaxl.core.solver import solve

    table = Table(bind=AllergyRow, repeat_header=True)
    plan = solve(A4(), table, [{"child_name": "山", "allergens": []}], measure=char_measure)
    assert plan.page is not None
    assert plan.page.margin_top_pt == 0.0
    assert plan.page.margin_left_pt == 0.0


def test_solve_sets_print_area_over_header_and_data_rows() -> None:
    plan = _solve_allergy()
    # ヘッダ 1 行 + データ 2 行、2 列。
    assert plan.print_area is not None
    assert (plan.print_area.first_row, plan.print_area.first_col) == (1, 1)
    assert (plan.print_area.last_row, plan.print_area.last_col) == (3, 2)


def test_solve_records_overflow_warnings_with_coordinates() -> None:
    """収まらなかったことが plan に構造化されて残ること(捨てられていた回帰)。"""
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        s: Annotated[str, Layout(header="s", width=Auto(min=mm(20)), overflow=Shrink(min_pt=8))]

    plan = solve(PAGE, Table(bind=Row), [{"s": "あ" * 30}], measure=char_measure)

    assert len(plan.warnings) == 1
    warning = plan.warnings[0]
    assert warning.kind == "overflow"
    assert warning.field_name == "s"
    # ヘッダが 1 行目なので、最初のデータ行はシート 2 行目 / 1 列目。
    assert (warning.row, warning.col) == (2, 1)
    assert warning.overage_pt == pytest.approx(30 * 8.0 - usable(mm(20).to_pt()))


def test_solve_does_not_raise_for_warnings() -> None:
    """警告は純データ。送出するかどうかは render の strict が決める。"""
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        s: Annotated[str, Layout(header="s", width=Auto(min=mm(20)), overflow=Shrink(min_pt=8))]

    plan = solve(PAGE, Table(bind=Row), [{"s": "あ" * 30}], measure=char_measure)
    assert plan.cells  # 例外にはならず、計画は最後まで組み立てられる


def test_header_uses_the_column_overflow_strategy_when_the_width_is_capped() -> None:
    """ヘッダも戦略を通ること。通さないと列幅が頭打ちのときヘッダだけ見切れる。"""
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        v: Annotated[
            str,
            Layout(header="非常に長いヘッダ名です", width=Auto(min=mm(10)), overflow=Wrap()),
        ]

    plan = solve(PAGE, Table(bind=Row), [{"v": "あ"}], measure=char_measure)
    header = next(c for c in plan.cells if c.row == 1)
    assert header.wrap is True
    # 幅 10mm(文字を置けるのは 22.5pt)に 11pt の文字は 2 文字ぶん。11 文字なら 6 行。
    assert plan.row_heights[1] == pytest.approx(6 * 11.0 * LINE_HEIGHT)


def test_header_overflow_is_reported_at_the_header_row() -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        v: Annotated[
            str,
            Layout(
                header="非常に長いヘッダ名です",
                width=Auto(min=mm(10)),
                overflow=Shrink(min_pt=8),
            ),
        ]

    plan = solve(PAGE, Table(bind=Row), [{"v": "あ"}], measure=char_measure)
    assert len(plan.warnings) == 1
    warning = plan.warnings[0]
    assert warning.row == 1  # ヘッダ行
    assert warning.col == 1
    assert warning.field_name == "v"
    assert warning.overage_pt == pytest.approx(11 * 8.0 - usable(mm(10).to_pt()))


def test_repeat_header_reserves_the_resolved_header_height() -> None:
    """折り返したヘッダのぶんを毎ページ差し引くこと(1 行ぶんの過小見積もりを防ぐ)。"""
    from schemaxl.core.solver import resolve_page_breaks

    tall_header = 4 * 11.0 * LINE_HEIGHT
    # ヘッダ 1 行ぶんなら 2 行とも収まるが、4 行ぶん差し引くと収まらない高さ。
    h = (PRINTABLE_HEIGHT_PT - 11.0 * LINE_HEIGHT) / 2
    row_heights = {0: h, 1: h}
    table = _one_col_table(repeat_header=True)

    assert resolve_page_breaks(table, row_heights, PAGE) == []
    assert resolve_page_breaks(table, row_heights, PAGE, header_height_pt=tall_header) == [1]


def test_solve_records_no_warnings_when_everything_fits() -> None:
    assert _solve_allergy().warnings == []


def test_solve_output_is_json_serializable() -> None:
    import dataclasses
    import json

    plan = _solve_allergy()
    # PlacementPlan は純データ。asdict → json.dumps が通ることを固定する。
    payload = json.dumps(dataclasses.asdict(plan))
    restored = json.loads(payload)
    assert "cells" in restored
    assert "page_breaks" in restored
    assert "header_rows" in restored
    # ページ設定・印刷範囲も純データであること(openpyxl 型を持ち込んでいない)。
    assert restored["page"]["paper"] == "A4"
    assert restored["print_area"]["last_col"] == 2
    assert restored["warnings"] == []


# --- セル値の型と表示書式 ------------------------------------------------


class TypedRow(BaseModel):
    qty: Annotated[int, Layout(header="数", number_format="#,##0")]
    price: Annotated[Decimal, Layout(header="単価")]
    served_on: Annotated[date, Layout(header="日付", number_format="yyyy/mm/dd")]
    ok: Annotated[bool, Layout(header="可")]


def _solve_typed():
    from schemaxl.core.solver import solve

    row = TypedRow(qty=1234567, price=Decimal("12.50"), served_on=date(2026, 9, 3), ok=True)
    return solve(PAGE, Table(bind=TypedRow), [row], measure=char_measure)


def test_solve_keeps_value_types_instead_of_stringifying() -> None:
    cells = {c.col: c for c in _solve_typed().cells if c.row == 2}
    assert (cells[1].value, cells[1].value_kind, cells[1].number_format) == (
        1234567,
        "number",
        "#,##0",
    )
    assert (cells[2].value, cells[2].value_kind) == ("12.50", "decimal")
    assert (cells[3].value, cells[3].value_kind, cells[3].number_format) == (
        "2026-09-03",
        "date",
        "yyyy/mm/dd",
    )
    assert (cells[4].value, cells[4].value_kind) == (True, "bool")


def test_column_width_is_measured_on_the_formatted_display_string() -> None:
    # 1234567 は "1,234,567"(9 文字)として表示される。カンマ抜きの 7 文字で測ると見切れる。
    class Row(BaseModel):
        qty: Annotated[int, Layout(header="数", width=Auto(), number_format="#,##0")]

    widths = resolve(Table(bind=Row), [Row(qty=1234567)], measure=char_measure)
    assert widths[0] == pytest.approx(column_for(len("1,234,567") * 11.0))


def test_numbers_in_a_wrap_column_are_not_wrapped_and_warn_when_they_do_not_fit() -> None:
    # Excel は数値を折り返さず「###」にする。行高を伸ばしても意味がないので警告する。
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        qty: Annotated[int, Layout(header="数", width=Auto(max=mm(10)), overflow=Wrap())]

    plan = solve(PAGE, Table(bind=Row), [Row(qty=123456789012)], measure=char_measure)
    cell = next(c for c in plan.cells if c.row == 2)
    assert cell.wrap is False
    assert plan.row_heights[2] == pytest.approx(11.0 * LINE_HEIGHT)  # 1 行のまま
    [warning] = plan.warnings
    assert (warning.kind, warning.row, warning.col) == ("overflow", 2, 1)
    assert warning.overage_pt == pytest.approx(12 * 11.0 - usable(mm(10).to_pt()))


def test_numbers_in_a_fill_column_without_overflow_warn_when_they_do_not_fit() -> None:
    # overflow 未宣言でも、数値は「###」になって値がまるごと読めなくなる。
    class Row(BaseModel):
        name: Annotated[str, Layout(header="n", width=Auto())]
        qty: Annotated[int, Layout(header="q", width=Fill(min=mm(5)))]

    from schemaxl.core.solver import solve

    rows = [{"name": "あ" * 42, "qty": 123456789}]
    plan = solve(A4(margin=mm(15)), Table(bind=Row), rows)
    assert [(w.kind, w.field_name, w.row) for w in plan.warnings] == [("overflow", "qty", 2)]


def test_text_in_a_fill_column_without_overflow_warns_when_it_does_not_fit() -> None:
    # 隣のセルに値があると、入らない文字を Excel は表示しない。
    class Row(BaseModel):
        note: Annotated[str, Layout(header="備考", width=Fill)]
        name: Annotated[str, Layout(header="名")]

    from schemaxl.core.solver import solve

    name = "あ" * 10
    width_pt = usable(PRINTABLE_WIDTH_PT - column_for(10 * 11.0))
    fits = int(width_pt // 11)
    rows = [{"note": "あ" * fits, "name": name}, {"note": "あ" * (fits + 1), "name": name}]
    plan = solve(PAGE, Table(bind=Row), rows, measure=char_measure)
    [warning] = plan.warnings  # ちょうど入る 1 件目は警告しない
    assert (warning.kind, warning.field_name) == ("overflow", "note")
    assert (warning.row, warning.col) == (3, 1)
    assert "overflow を指定していない" in warning.message
    assert warning.overage_pt == pytest.approx((fits + 1) * 11.0 - width_pt, abs=1e-4)
    # 値は変えずに 1 行で載せる(strict=False なら、これまでと同じものを書き出す)。
    cell = next(c for c in plan.cells if (c.row, c.col) == (3, 1))
    assert (cell.value, cell.font_pt, cell.wrap) == ("あ" * (fits + 1), 11.0, False)


def test_a_header_that_does_not_fit_a_fill_column_without_overflow_warns() -> None:
    class Row(BaseModel):
        ok: Annotated[str, Layout(header="とても長い見出し", width=Fill(min=mm(5)))]
        name: Annotated[str, Layout(header="名")]

    from schemaxl.core.solver import solve

    rows = [{"ok": "", "name": "あ" * 42}]
    plan = solve(PAGE, Table(bind=Row), rows, measure=char_measure)
    assert [(w.kind, w.field_name, w.row) for w in plan.warnings] == [("overflow", "ok", 1)]


def test_numbers_that_fit_in_a_wrap_column_do_not_warn() -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        qty: Annotated[int, Layout(header="数", width=Auto(max=mm(30)), overflow=Wrap())]

    plan = solve(PAGE, Table(bind=Row), [Row(qty=12)], measure=char_measure)
    assert plan.warnings == []


def test_plan_with_decimal_and_dates_is_json_serializable() -> None:
    import dataclasses
    import json

    restored = json.loads(json.dumps(dataclasses.asdict(_solve_typed())))
    cell = next(c for c in restored["cells"] if c["row"] == 2 and c["col"] == 3)
    assert (cell["value"], cell["value_kind"]) == ("2026-09-03", "date")


# --- Truncate(切り詰め) --------------------------------------------------


def test_truncated_cells_carry_the_shortened_text_and_a_truncated_warning() -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        name: Annotated[str, Layout(header="名", width=Auto(max=mm(10)), overflow=Truncate())]

    width_pt = usable(mm(10).to_pt())  # 22.5pt → 11pt の文字が 2 文字まで
    plan = solve(PAGE, Table(bind=Row), [Row(name="あいうえお")], measure=char_measure)

    cell = next(c for c in plan.cells if c.row == 2)
    assert cell.value == "あ…"
    assert cell.wrap is False
    assert plan.row_heights[2] == pytest.approx(11.0 * LINE_HEIGHT)  # 1 行のまま
    [warning] = plan.warnings
    assert (warning.kind, warning.field_name, warning.row, warning.col) == (
        "truncated",
        "name",
        2,
        1,
    )
    assert warning.overage_pt == pytest.approx(5 * 11.0 - width_pt)


def test_truncate_does_not_warn_when_the_text_fits() -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        name: Annotated[str, Layout(header="名", width=Auto(max=mm(30)), overflow=Truncate())]

    plan = solve(PAGE, Table(bind=Row), [Row(name="あい")], measure=char_measure)
    assert plan.warnings == []
    assert next(c for c in plan.cells if c.row == 2).value == "あい"


def test_numbers_in_a_truncate_column_are_never_truncated() -> None:
    # 切り詰めた数値("12345…")は別の値に見える。切らずに overflow 警告にする。
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        qty: Annotated[int, Layout(header="数", width=Auto(max=mm(10)), overflow=Truncate())]

    plan = solve(PAGE, Table(bind=Row), [Row(qty=123456789012)], measure=char_measure)
    cell = next(c for c in plan.cells if c.row == 2)
    assert (cell.value, cell.value_kind) == (123456789012, "number")
    [warning] = plan.warnings
    assert (warning.kind, warning.row, warning.col) == ("overflow", 2, 1)


# --- ヘルパ ---------------------------------------------------------------


def resolve(table, rows, *, measure):
    from schemaxl.core.solver import resolve_column_widths

    return resolve_column_widths(table, rows, PAGE, measure=measure)


# --- 丸め誤差とヘッダの高さ -----------------------------------------------


def test_fill_minimums_that_exactly_fill_the_page_are_accepted() -> None:
    # 13mm + 147mm = 160mm = 印字可能幅。pt へ直すと 1e-13 ほど超えるが、収まっている。
    from schemaxl.core.solver import resolve_column_widths

    class Row(BaseModel):
        a: Annotated[str, Layout(header="a", width=Fill(min=mm(13)))]
        b: Annotated[str, Layout(header="b", width=Fill(min=mm(147)))]

    widths = resolve_column_widths(Table(bind=Row), [], A4(margin=mm(25)))
    assert widths[0] == pytest.approx(mm(13).to_pt())
    assert widths[1] == pytest.approx(mm(147).to_pt())


@pytest.mark.parametrize("repeat_header", [True, False])
@pytest.mark.parametrize("rows", [[], [{"a": "x"}]])
def test_a_header_taller_than_the_page_is_a_layout_error(repeat_header, rows) -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        a: Annotated[str, Layout(header="あ" * 100, width=Auto(min=pt(11)), overflow=Wrap())]

    table = Table(bind=Row, repeat_header=repeat_header)
    with pytest.raises(LayoutError, match="ヘッダ"):
        solve(A4(margin=mm(15)), table, rows)


def test_a_number_that_exactly_fits_a_fill_column_does_not_warn() -> None:
    # 59mm + 121mm = 印字可能幅。換算の丸め誤差だけで「収まらない」と判定しない。
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        a: Annotated[str, Layout(header="a", width=Auto(min=mm(59)))]
        b: Annotated[int, Layout(header="b", width=Fill)]

    # 121 桁で、残りの列の文字を置ける幅をちょうど使い切る。
    char_pt = usable(mm(121).to_pt()) / 121

    def exact_measure(text: str, font_pt: float) -> float:
        return len(text) * char_pt * (font_pt / 11.0)

    rows = [{"a": "", "b": 10**120}]
    plan = solve(A4(margin=mm(15)), Table(bind=Row), rows, measure=exact_measure)
    assert plan.warnings == []


def test_a_full_width_table_uses_exactly_the_printable_width() -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        a: Annotated[str, Layout(header="a", width=Auto())]
        b: Annotated[str, Layout(header="b", width=Fill)]

    plan = solve(PAGE, Table(bind=Row), [{"a": "あいう", "b": "x"}])
    assert sum(plan.column_widths.values()) == pytest.approx(PRINTABLE_WIDTH_PT)


@pytest.mark.parametrize("strategy", [Wrap(), Shrink(min_pt=6), Truncate()])
def test_an_auto_column_leaves_room_for_the_cell_padding(strategy) -> None:
    """内容ぴったりの Auto 列で、余白のぶん足りずに戦略が発動しないこと。"""
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        a: Annotated[str, Layout(header="a", overflow=strategy)]

    plan = solve(PAGE, Table(bind=Row), [{"a": "あいうえお"}], measure=char_measure)
    cell = plan.cells[-1]
    assert (cell.value, cell.font_pt) == ("あいうえお", 11.0)
    assert plan.row_heights[2] == pytest.approx(11.0 * LINE_HEIGHT)
    # Excel の画面での幅(1 単位 = 7px)から余白 5px を引いても、内容が収まる。
    assert plan.column_widths[1] / _PRINTED_UNIT_PT * 7 * _PX - 5 * _PX >= 5 * 11.0 - 1e-6


def test_a_column_narrower_than_the_padding_warns_instead_of_failing() -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        a: Annotated[str, Layout(header="a", width=Auto(max=pt(2)), overflow=Shrink(min_pt=6))]

    plan = solve(PAGE, Table(bind=Row), [{"a": "あ"}], measure=char_measure)
    assert {w.kind for w in plan.warnings} == {"overflow"}


@pytest.mark.parametrize("width", [Auto(), Fill])
def test_a_value_that_cannot_be_written_is_located(width) -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        a: Annotated[str, Layout(header="a")]
        b: Annotated[str, Layout(header="b", width=width)]

    rows = [{"a": "", "b": "正常"}, {"a": "", "b": "秘密\x0bの値"}]
    with pytest.raises(ValueError, match=r"^行 3 / 列 2: b: ") as exc:
        solve(A4(margin=mm(15)), Table(bind=Row), rows)
    # 元の例外を連鎖させても、トレースバックに値は出ない。
    assert "秘密" not in "".join(traceback.format_exception(exc.type, exc.value, None))


@pytest.mark.parametrize(
    "declare",
    [
        lambda: Layout(header="備\x0b考"),
        lambda: Layout(header="備考", join="\x0b"),
        lambda: Truncate(marker="\x0b"),
    ],
)
def test_declared_text_excel_cannot_store_is_rejected(declare) -> None:
    with pytest.raises(ValueError, match=r"U\+000B"):
        declare()


def test_a_long_id_written_as_text_is_not_truncated() -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        code: Annotated[int, Layout(header="番", width=Auto(max=mm(10)), overflow=Truncate())]

    plan = solve(A4(margin=mm(15)), Table(bind=Row), [{"code": 12345678901234567}])
    assert plan.cells[-1].value == "12345678901234567"
    [warning] = plan.warnings
    assert warning.kind == "overflow"
    assert "切り詰めができず" in warning.message


def test_a_marker_that_does_not_fit_reports_its_own_overage() -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        v: Annotated[
            str, Layout(header="", width=Auto(max=pt(column_for(11.25))), overflow=Truncate("..."))
        ]

    plan = solve(
        A4(margin=mm(15)),
        Table(bind=Row),
        [{"v": "ab"}],
        measure=lambda text, font_pt: len(text) * font_pt,
    )
    overage = {w.kind: w.overage_pt for w in plan.warnings}
    assert overage == {
        "overflow": pytest.approx(33 - 11.25),
        "truncated": pytest.approx(22 - 11.25),
    }


def test_a_character_wider_than_a_wrap_column_is_reported() -> None:
    """1 文字ずつ折り返しても入らない列を、警告なしで通さないこと(ヘッダもデータも)。"""
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        v: Annotated[str, Layout(header="名", width=Auto(max=pt(15)), overflow=Wrap())]

    plan = solve(PAGE, Table(bind=Row), [{"v": "あい"}], measure=char_measure)
    assert [cell.value for cell in plan.cells] == ["名", "あい"]  # 文字は落とさない
    assert [(w.kind, w.row) for w in plan.warnings] == [("overflow", 1), ("overflow", 2)]
    assert plan.warnings[0].overage_pt == pytest.approx(11.0 - usable(15.0))


def test_a_single_line_row_is_as_tall_as_an_excel_default_row() -> None:
    # これより低いと、標準フォントに無い日本語の下端が欠ける。
    plan = _solve_allergy()
    assert plan.row_heights[1] == pytest.approx(15.0)


def test_line_height_scales_headers_rows_and_page_breaks() -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        a: Annotated[str, Layout(header="名", width=Auto(max=mm(10)), overflow=Wrap())]

    rows = [{"a": "あいう"}] * 40  # 1 行 2 文字で 2 行ずつ
    normal = solve(PAGE, Table(bind=Row), rows, measure=char_measure)
    tall = solve(PAGE, Table(bind=Row, line_height=2.0), rows, measure=char_measure)
    assert (tall.row_heights[1], tall.row_heights[2]) == pytest.approx((22.0, 44.0))
    # 高くなったぶん、早く改ページする。
    assert tall.page_breaks[0].before_row < normal.page_breaks[0].before_row


def test_resolve_page_breaks_reserves_one_header_line_of_the_declared_height() -> None:
    from schemaxl.core.solver import resolve_page_breaks

    table = _one_col_table(repeat_header=True)
    table.line_height = 3.0
    h = (PRINTABLE_HEIGHT_PT - 11.0 * 3.0) / 2
    assert resolve_page_breaks(table, {0: h, 1: h}, PAGE) == []
    assert resolve_page_breaks(table, {0: h, 1: h + 1}, PAGE) == [1]


def test_a_row_is_tall_enough_for_the_line_breaks_in_its_text() -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        a: Annotated[str, Layout(header="名", width=Auto(max=mm(50)), overflow=Wrap())]

    rows = [{"a": "一行目\n二\n三"}, {"a": "一行目"}]
    plan = solve(PAGE, Table(bind=Row), rows, measure=char_measure)
    assert plan.row_heights[2] == pytest.approx(3 * 11.0 * LINE_HEIGHT)
    assert plan.row_heights[3] == pytest.approx(11.0 * LINE_HEIGHT)
    # 列幅は全体の長さではなく、いちばん長い行で決まる。
    assert plan.column_widths[1] == pytest.approx(column_for(3 * 11.0))
    assert plan.warnings == []


def test_a_column_that_does_not_wrap_is_as_wide_as_the_whole_text() -> None:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        a: Annotated[str, Layout(header="名")]

    plan = solve(PAGE, Table(bind=Row), [{"a": "一\n二"}], measure=char_measure)
    assert plan.row_heights[2] == pytest.approx(11.0 * LINE_HEIGHT)
    assert plan.column_widths[1] == pytest.approx(column_for(3 * 11.0))


def _tall_rows(lines: int, **options: Any) -> list[int]:
    from schemaxl.core.solver import solve

    class Row(BaseModel):
        a: Annotated[str, Layout(header="名", width=Auto(max=mm(50)), overflow=Wrap())]

    rows = [{"a": "一"}, {"a": "\n".join("一" * lines)}]
    plan = solve(PAGE, Table(bind=Row, **options), rows, measure=char_measure)
    return [page_break.before_row for page_break in plan.page_breaks]


def test_a_row_taller_than_excel_allows_is_a_layout_error() -> None:
    # ページ(約 757pt)には収まるが、Excel の行は 409pt までしか高くできない。
    assert _tall_rows(27) == []  # 405pt
    with pytest.raises(LayoutError, match="Excel") as exc:
        _tall_rows(28)  # 420pt
    assert exc.value.row == 1
    assert exc.value.overage_pt == pytest.approx(11.0)
    assert _tall_rows(28, line_height=1.2) == []  # 369.6pt


def test_a_header_taller_than_excel_allows_is_a_layout_error() -> None:
    from schemaxl.core.solver import resolve_page_breaks

    with pytest.raises(LayoutError, match="Excel"):
        resolve_page_breaks(
            _one_col_table(repeat_header=True), {0: 15.0}, PAGE, header_height_pt=409.1
        )
