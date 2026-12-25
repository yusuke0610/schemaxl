"""表の前後のブロック(Text / KeyValue / Spacer)と合計行のテスト。I/O なし。"""

import json
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

import pytest
from pydantic import BaseModel, Field, ValidationError

from schemaxl import (
    A4,
    Auto,
    Fill,
    KeyValue,
    Layout,
    Report,
    Shrink,
    Spacer,
    Table,
    Text,
    Wrap,
    check,
    docs,
    mm,
    pt,
)
from schemaxl.core.block import Block
from schemaxl.core.errors import LayoutError
from schemaxl.core.model import parse_body
from schemaxl.core.solver import resolve_page_breaks
from schemaxl.core.values import total_of

LINE_PT = 15.0  # 既定のフォント(11pt)の 1 行


class Row(BaseModel):
    name: Annotated[str, Layout(header="児童名")]
    meals: Annotated[int | None, Layout(header="食数", total="sum", number_format="#,##0")]
    note: Annotated[str, Layout(header="備考", width=Fill, overflow=Wrap())] = ""


class Info(BaseModel):
    issued: Annotated[date, Layout(header="発行日", number_format="yyyy/m/d")]
    target: Annotated[str | None, Layout(header="対象")] = None


INFO: dict[str, Any] = {"issued": date(2026, 9, 11), "target": "3年生"}


def _report(body: Any, model: type[BaseModel] = Row) -> type[Report[Any]]:
    class R(Report[model]):  # type: ignore[valid-type]
        page = A4(margin=mm(15))

    R.body = body
    return R


def _rows(count: int) -> list[Any]:
    return [{"name": f"児童{n}", "meals": 1} for n in range(count)]


def _values(plan: Any) -> dict[tuple[int, int], Any]:
    return {(cell.row, cell.col): cell.value for cell in plan.cells}


# --- 積み方 ---------------------------------------------------------------


def test_blocks_are_stacked_from_top_to_bottom() -> None:
    body = [
        Text("一覧", font_pt=22, bold=True, align="center"),
        KeyValue(Info),
        Spacer(pt(20)),
        Table(total_label="合計"),
        Text("計 {count} 名"),
    ]
    plan = _report(body).plan([{"name": "A", "meals": 1200}, {"name": "B", "meals": 34}], info=INFO)

    values = _values(plan)
    assert values[1, 1] == "一覧"
    assert (values[2, 1], values[2, 2]) == ("発行日", "2026-09-11")
    assert (values[3, 1], values[3, 2]) == ("対象", "3年生")
    assert not any(row == 4 for row, _ in values)
    assert [values[5, col] for col in (1, 2, 3)] == ["児童名", "食数", "備考"]
    assert (values[6, 1], values[7, 1]) == ("A", "B")
    assert [values[8, col] for col in (1, 2, 3)] == ["合計", 1234, None]
    assert values[9, 1] == "計 2 名"

    assert plan.row_heights[1] == pytest.approx(2 * LINE_PT)  # 文字の大きさに比例する
    assert plan.row_heights[4] == pytest.approx(20)
    assert (plan.header_first_row, plan.header_rows) == (5, 1)
    assert plan.print_area is not None
    assert (plan.print_area.first_row, plan.print_area.last_row) == (1, 9)
    assert plan.warnings == []
    json.dumps(asdict(plan))


def test_text_and_values_span_the_columns_of_the_table() -> None:
    body = [Text("一覧", align="center"), KeyValue(Info), Table(font="游ゴシック")]
    plan = _report(body).plan(_rows(1), info=INFO)
    cells = {(cell.row, cell.col): cell for cell in plan.cells}
    assert (cells[1, 1].col_span, cells[1, 1].align) == (3, "center")
    assert (cells[2, 1].col_span, cells[2, 2].col_span) == (1, 2)
    # 日付も項目名のすぐ隣に書く。
    assert (cells[2, 2].align, cells[2, 2].number_format) == ("left", "yyyy/m/d")
    assert {cell.font_name for cell in plan.cells} == {"游ゴシック"}


def test_blocks_wider_than_the_table_use_the_room_to_its_right() -> None:
    class Narrow(BaseModel):
        name: Annotated[str, Layout(header="名前")]
        meals: Annotated[int, Layout(header="食数")]

    body = [Text("一覧"), Text("給食の一覧", font_pt=16), KeyValue(Info), Table(), Text("あ" * 60)]
    info = {**INFO, "target": "1年"}
    plan = _report(body, Narrow).plan([{"name": "A", "meals": 1}], info=info)
    spans = {(cell.row, cell.col): cell.col_span for cell in plan.cells if cell.col_span > 1}
    # 表に入る「一覧」と「1年」は表の幅のまま。表題・日付・注記だけが 3 列目まで使う。
    assert spans == {(1, 1): 2, (2, 1): 3, (3, 2): 2, (7, 1): 3}
    assert plan.warnings == []
    assert plan.row_heights[7] == pytest.approx(2 * LINE_PT)
    assert plan.print_area is not None
    assert plan.print_area.last_col == 3
    plain = _report(Table(), Narrow).plan([{"name": "A", "meals": 1}])
    assert plan.column_widths[2] == plain.column_widths[2]  # 表の列は広げない
    printable = A4(margin=mm(15)).printable_size_pt()[0]
    assert sum(plan.column_widths.values()) == pytest.approx(printable)


def test_long_text_wraps_at_the_full_width_of_the_table() -> None:
    plan = _report([Text("あ" * 100), Table()]).plan(_rows(1))
    # 印字幅 180mm = 510pt。11pt の文字は 1 行に 46 文字入る。
    assert plan.row_heights[1] == pytest.approx(3 * LINE_PT)


def test_a_table_alone_gives_the_same_plan_as_a_list_of_one() -> None:
    assert _report(Table()).plan(_rows(60)) == _report([Table()]).plan(_rows(60))


def test_key_value_labels_widen_an_auto_first_column() -> None:
    class Numbered(BaseModel):
        no: Annotated[int, Layout(header="No")]
        name: Annotated[str, Layout(header="名", width=Fill)]

    class Long(BaseModel):
        a: Annotated[str, Layout(header="発行年月日")]

    rows = [{"no": 1, "name": "A"}]
    plain = _report(Table(), Numbered).plan(rows)
    plan = _report([KeyValue(Long), Table()], Numbered).plan(rows, info={"a": "x"})
    assert plan.column_widths[1] > plain.column_widths[1]
    assert plan.row_heights[1] == pytest.approx(LINE_PT)


def test_a_label_wraps_when_the_first_column_is_capped() -> None:
    class Capped(BaseModel):
        a: Annotated[str, Layout(header="a", width=Auto(max=mm(15)), overflow=Shrink(8))]
        b: Annotated[str, Layout(header="b", width=Fill)]

    class Long(BaseModel):
        a: Annotated[str, Layout(header="あ" * 6)]

    plan = _report([KeyValue(Long), Table()], Capped).plan([], info={"a": "x"})
    assert plan.row_heights[1] == pytest.approx(2 * LINE_PT)
    assert _values(plan)[1, 1] == "あ" * 6


def test_a_value_uses_its_own_overflow_strategy() -> None:
    class Shrunk(BaseModel):
        a: Annotated[str, Layout(header="a", overflow=Shrink(min_pt=10))]

    plan = _report([KeyValue(Shrunk), Table()]).plan(_rows(1), info={"a": "あ" * 200})
    [warning] = plan.warnings
    assert (warning.field_name, warning.row, warning.col) == ("a", 1, 2)


def test_a_text_whose_letters_do_not_fit_is_reported() -> None:
    class Narrow(BaseModel):
        a: Annotated[str, Layout(header="a")]

    report = _report([Text("題", font_pt=100), Table()], Narrow)
    report.page = A4(margin=mm(90))  # 印字幅は 30mm = 85pt
    plan = report.plan([])
    [warning] = plan.warnings
    assert (warning.kind, warning.field_name, warning.row, warning.col) == ("overflow", None, 1, 1)


# --- 改ページ -------------------------------------------------------------


def test_blocks_before_the_table_take_room_on_the_first_page_only() -> None:
    plain = _report(Table()).plan(_rows(200))
    plan = _report([Text("題"), Spacer(pt(2 * LINE_PT)), Table()]).plan(_rows(200))
    first, second = (b.before_row for b in plan.page_breaks[:2])
    plain_first, plain_second = (b.before_row for b in plain.page_breaks[:2])
    # 3 行ぶんの高さを使うので、1 ページ目のデータは 3 行減る(ヘッダは 3 行目)。
    assert first - 4 == plain_first - 2 - 3
    assert second - first == plain_second - plain_first


def test_blocks_after_the_table_can_move_to_the_next_page() -> None:
    fits = _report(Table()).plan(_rows(200)).page_breaks[0].before_row - 2
    body = [Table(), Text("注記")]

    class NoTotal(BaseModel):
        name: Annotated[str, Layout(header="児童名")]

    rows = [{"name": "A"}] * fits
    assert _report([Table()], NoTotal).plan(rows).page_breaks == []
    [page_break] = _report(body, NoTotal).plan(rows).page_breaks
    assert page_break.before_row == fits + 2
    # 改ページの後に残る注記のページにも、見出しが繰り返される。
    assert _report(body, NoTotal).plan(rows[1:]).page_breaks == []


@pytest.mark.parametrize("repeat_header", [True, False])
def test_the_first_row_stays_on_the_page_of_the_blocks_before_it(repeat_header) -> None:
    printable = A4(margin=mm(15)).printable_size_pt()[1]
    room = printable - 2 * LINE_PT  # ヘッダとデータ 1 行
    table = Table(repeat_header=repeat_header)
    heights = {0: LINE_PT, 1: LINE_PT}
    page = A4(margin=mm(15))
    assert resolve_page_breaks(table, heights, page, before_pt=room - 0.1) == [1]
    with pytest.raises(LayoutError, match="同じページに置く") as caught:
        resolve_page_breaks(table, heights, page, before_pt=room + 1)
    assert caught.value.overage_pt == pytest.approx(1)
    assert caught.value.row == 0
    with pytest.raises(LayoutError, match="表の前のブロックとヘッダの高さ"):
        resolve_page_breaks(table, heights, page, before_pt=printable)


def test_rows_outside_the_data_are_named_by_their_sheet_row() -> None:
    with pytest.raises(LayoutError, match="シートの 5 行目 の高さ") as caught:
        _report([Table(), Text("あ\n" * 60)]).plan(_rows(2))
    assert caught.value.row is None
    with pytest.raises(LayoutError, match="シートの 1 行目"):
        _report([Text("あ\n" * 30), Table()]).plan(_rows(2))


# --- 合計行 ---------------------------------------------------------------


def _total(annotation: Any, values: list[Any], **layout: Any) -> Any:
    class Totaled(BaseModel):
        name: Annotated[str, Layout(header="名")] = ""
        value: Annotated[annotation, Layout(header="値", total="sum", **layout)]

    plan = _report(Table(), Totaled).plan([{"value": value} for value in values])
    return next(c for c in plan.cells if (c.row, c.col) == (len(values) + 2, 2))


@pytest.mark.parametrize(
    ("annotation", "values", "total", "kind"),
    [
        (int, [1, 2, 3], 6, "number"),
        (int | None, [1, None], 1, "number"),
        (int, [], 0, "number"),
        (float, [0.1, 0.2], 0.3, "number"),
        (float, [1e300, 1e-300], 1e300, "number"),
        (Decimal, ["0.10", "0.20"], "0.30", "decimal"),
        (Decimal | float, [Decimal("0.1"), 0.2], "0.3", "decimal"),
        (int, [999_999_999_999_999, 2], "1000000000000001", "text"),  # Excel の数値では桁が落ちる
    ],
)
def test_totals_keep_the_type_of_the_column(annotation, values, total, kind) -> None:
    cell = _total(annotation, values)
    assert (cell.value, cell.value_kind) == (total, kind)


def test_the_column_is_wide_enough_for_its_total() -> None:
    values = [900_000] * 9
    cell = _total(int, values, number_format="#,##0")
    assert (cell.value, cell.number_format) == (8_100_000, "#,##0")
    plan = _report(Table()).plan([{"name": "A", "meals": value} for value in values])
    narrow = _report(Table()).plan([{"name": "A", "meals": 900_000}])
    assert plan.column_widths[2] > narrow.column_widths[2]
    assert plan.warnings == []


@pytest.mark.parametrize("annotation", [bool, str, date])
def test_only_numbers_can_be_totaled(annotation) -> None:
    value = {bool: True, str: "1", date: "2026-01-01"}[annotation]
    with pytest.raises(ValueError, match="total は数値の列だけ"):
        _total(annotation, [value])


def test_the_total_label_needs_a_place() -> None:
    class First(BaseModel):
        a: Annotated[int, Layout(header="a", total="sum")]

    class NoTotal(BaseModel):
        a: Annotated[int, Layout(header="a")]

    assert _values(_report(Table(), First).plan([{"a": 1}]))[3, 1] == 1
    with pytest.raises(ValueError, match="total_label を書く場所が無い"):
        _report(Table(total_label="計"), First).plan([])
    with pytest.raises(ValueError, match="付けた列が要る"):
        _report(Table(total_label="計"), NoTotal).plan([])


def test_a_total_label_that_does_not_fit_warns() -> None:
    class Narrow(BaseModel):
        ok: Annotated[str, Layout(header="可", width=Fill(min=mm(5)))]
        name: Annotated[str, Layout(header="名")]
        n: Annotated[int, Layout(header="数", total="sum")]

    rows = [{"ok": "", "name": "あ" * 38, "n": 1}]
    assert _report(Table(total_label="計"), Narrow).plan(rows).warnings == []
    [warning] = _report(Table(total_label="とても長い合計の見出し"), Narrow).plan(rows).warnings
    assert (warning.kind, warning.row, warning.col) == ("overflow", 3, 1)


# --- 宣言と入力の検査 -----------------------------------------------------


@pytest.mark.parametrize(
    ("declare", "error"),
    [
        (lambda: Text(1), TypeError),
        (lambda: Text("{name}"), ValueError),
        (lambda: Text("{"), ValueError),
        (lambda: Text("\x0b"), ValueError),
        (lambda: Text("a", font_pt="16"), TypeError),
        (lambda: Text("a", font_pt=0.5), ValueError),
        (lambda: Text("a", font_pt=float("nan")), ValueError),
        (lambda: Text("a", bold="yes"), TypeError),
        (lambda: Text("a", align="middle"), ValueError),
        (lambda: Spacer(5), TypeError),
        (lambda: Spacer(mm(0)), ValueError),
        (lambda: Spacer(pt(410)), ValueError),
        (lambda: KeyValue({"a": 1}), TypeError),
        (lambda: Layout(header="a", total="avg"), ValueError),
        (lambda: Table(total_label="\x0b"), ValueError),
        (lambda: parse_body(None), TypeError),
        (lambda: parse_body("表"), TypeError),
        (lambda: parse_body([Table(), "注記"]), TypeError),
        (lambda: parse_body([Table]), TypeError),
        (lambda: parse_body([]), ValueError),
        (lambda: parse_body([Table(), Table()]), ValueError),
        (lambda: parse_body([KeyValue(Info), Table(), KeyValue(Info)]), ValueError),
    ],
)
def test_wrong_declarations_are_rejected(declare, error) -> None:
    with pytest.raises(error):
        declare()


def test_braces_can_be_written_as_text() -> None:
    assert Text("{{{count}}}").shown(3) == "{3}"


def test_info_must_match_the_body() -> None:
    with_info, without = _report([KeyValue(Info), Table()]), _report(Table())
    with pytest.raises(ValueError, match="info に値を渡す"):
        with_info.plan([])
    with pytest.raises(ValueError, match="info は使われない"):
        without.plan([], info=INFO)
    with pytest.raises(ValidationError):
        with_info.plan([], info={"issued": "いつか"})
    # 行と同じく、宣言順の並びでも渡せる。
    by_position = with_info.plan([], info=(date(2026, 9, 11), "3年生"))
    assert by_position == with_info.plan([], info=INFO)


@pytest.mark.parametrize("extra", [{"width": Fill}, {"total": "sum"}])
def test_layouts_that_mean_nothing_in_key_value_are_rejected(extra) -> None:
    class Item(BaseModel):
        a: Annotated[int, Layout(header="a", **extra)]

    with pytest.raises(ValueError, match="KeyValue の項目に"):
        _report([KeyValue(Item), Table()]).plan([], info={"a": 1})


def test_blocks_need_a_table_that_is_wide_enough() -> None:
    class One(BaseModel):
        a: Annotated[int, Layout(header="a")]

    class Full(BaseModel):
        a: Annotated[int, Layout(header="a", width=Fill)]

    class NoColumn(BaseModel):
        a: int

    # 1 列の表でも、右に空きがあれば値はそこに書ける。
    assert _values(_report([KeyValue(Info), Table()], One).plan([], info=INFO))[1, 2]
    with pytest.raises(LayoutError, match="2 列以上"):
        _report([KeyValue(Info), Table()], Full).plan([], info=INFO)
    with pytest.raises(LayoutError, match="列が無く"):
        _report([Text("a"), Table()], NoColumn).plan([])


def test_unknown_blocks_are_rejected() -> None:
    class Chart(Block):
        pass

    with pytest.raises(TypeError, match="未知のブロック"):
        _report([Chart(), Table()]).plan([])


def test_a_value_that_cannot_be_written_is_located_below_the_blocks() -> None:
    class Number(BaseModel):
        a: Annotated[float, Layout(header="a")]

    class Totaled(BaseModel):
        a: Annotated[float, Layout(header="a", total="sum")]

    report = _report([Text("題"), Table()], Totaled)
    with pytest.raises(ValueError, match="行 4 / 列 1"):
        report.plan([{"a": 1.0}, {"a": float("nan")}])
    with pytest.raises(ValueError, match="行 2 / 列 2"):
        _report([Text("題"), KeyValue(Number), Table()]).plan([], info={"a": float("nan")})


# --- 静的検証と仕様書 -----------------------------------------------------


class Bounded(BaseModel):
    a: Annotated[str, Field(max_length=5), Layout(header="a")]
    b: Annotated[str, Field(max_length=200), Layout(header="b", width=Fill, overflow=Wrap())]


def test_check_finds_items_that_do_not_fit() -> None:
    class Item(BaseModel):
        ok: Annotated[str, Field(max_length=10), Layout(header="ok")]
        long: Annotated[str, Field(max_length=200), Layout(header="long", overflow=Shrink(10))]
        free: Annotated[str, Layout(header="free")]
        hidden: str = ""

    findings = check(_report([KeyValue(Item), Table()], Bounded))
    assert {(f.field_name, f.kind, f.col) for f in findings} == {
        ("long", "overflow", 2),
        ("free", "unbounded", 2),
        ("hidden", "no_layout", None),
    }


def test_check_tries_every_value_of_an_item() -> None:
    class Item(BaseModel):
        a: Annotated[
            Literal["短い", "とても長いので縮めても入りきらない" * 6],
            Layout(header="a", overflow=Shrink(10)),
        ]

    [finding] = check(_report([KeyValue(Item), Table()], Bounded))
    assert (finding.kind, finding.field_name) == ("overflow", "a")


def test_check_puts_the_tallest_row_next_to_the_blocks() -> None:
    printable = A4(margin=mm(15)).printable_size_pt()[1]
    # b の 200 文字は折り返すと 5 行以上になる。1 行なら入る高さだけを残す。
    used = printable - 4 * LINE_PT
    body = [Spacer(pt(used / 2)), Spacer(pt(used / 2)), Table()]
    [finding] = check(_report(body, Bounded))
    assert finding.kind == "layout_error"
    assert "折り返した行の高さ" in finding.message


def test_check_combines_the_tallest_value_of_each_item() -> None:
    class Item(BaseModel):
        # 1 件目の候補では a だけ、2 件目では b だけが高くなる。
        a: Annotated[Literal["あ" * 400, "短"], Layout(header="a")]
        b: Annotated[Literal["短", "あ" * 400], Layout(header="b")]

    class Short(BaseModel):
        a: Annotated[str, Field(max_length=5), Layout(header="a")]
        b: Annotated[str, Field(max_length=5), Layout(header="b", width=Fill)]

    printable = A4(margin=mm(15)).printable_size_pt()[1]
    report = _report([KeyValue(Item), Table()], Short)
    assert check(report) == []
    one = max(report.plan([], info={"a": "あ" * 400, "b": "短"}).row_heights.values())
    # 高い項目が 1 つなら入り、2 つなら入らない高さだけを残す。
    used = printable - 2 * LINE_PT - 1.5 * one
    report = _report([KeyValue(Item), *[Spacer(pt(used / 3))] * 3, Table()], Short)
    assert [finding.kind for finding in check(report)] == ["layout_error"]


@pytest.mark.parametrize("choices", [("a", "b"), (True, False)])
def test_check_rejects_a_total_of_values_that_are_not_numbers(choices) -> None:
    class Bad(BaseModel):
        a: Annotated[str, Field(max_length=5), Layout(header="a")]
        b: Annotated[Literal[choices], Layout(header="b", total="sum")]  # type: ignore[valid-type]

    [finding] = check(_report(Table(), Bad))
    assert (finding.kind, finding.field_name) == ("layout_error", "b")


def test_docs_describe_the_blocks() -> None:
    body = [
        Text("一覧|表", font_pt=16, bold=True, align="center"),
        KeyValue(Info),
        Spacer(mm(5)),
        Table(total_label="合計"),
        Text("計 {count} 名"),
    ]
    text = docs(_report(body))
    assert (
        "## 構成(上から順)\n\n"
        "1. 文字: `一覧|表`(16pt、太字、横: 中央)\n"
        "2. 項目(項目名と値を 1 行ずつ)\n"
        "3. 空き: 5mm\n"
        "4. 表\n"
        "5. 文字: `計 {count} 名`\n"
    ) in text
    assert "| 項目 | フィールド | 型 | データの制約 | 収まらないとき |" in text
    assert "| 発行日 | `issued` | date | — | 折り返す |" in text
    assert "- 合計行の見出し: 合計\n" in text
    assert "| 合計行 |" in text
    assert "- 1 ページの行数(2 ページ目以降): 最大 49 行" in text


@pytest.mark.parametrize("repeat_header", [True, False])
def test_docs_count_the_rows_of_the_pages_after_the_first(repeat_header) -> None:
    class NoTotal(BaseModel):
        a: Annotated[str, Field(max_length=5), Layout(header="a")]

    report = _report([Text("題"), Table(repeat_header=repeat_header)], NoTotal)
    first, second = report.plan([{"a": "あ"}] * 200).page_breaks[:2]
    rows = second.before_row - first.before_row
    assert f"- 1 ページの行数(2 ページ目以降): 最大 {rows} 行" in docs(report)


def _narrow(width_pt: float) -> type[BaseModel]:
    """印字幅から `width_pt` だけ狭い 1 列の表。"""
    width = A4(margin=mm(15)).printable_size_pt()[0] - width_pt

    class Narrow(BaseModel):
        a: Annotated[int, Layout(header="a", width=Auto(min=pt(width)))]

    return Narrow


class Memo(BaseModel):
    memo: Annotated[str, Field(max_length=3), Layout(header="x", align="right")]


def test_a_small_room_beside_the_table_is_used_when_the_value_fits() -> None:
    plan = _report([KeyValue(Memo), Table()], _narrow(11)).plan([], info={"memo": "x"})
    assert _values(plan)[1, 2] == "x"
    assert plan.warnings == []
    with pytest.raises(LayoutError, match="2 列以上"):  # 余白だけで埋まる空き
        _report([KeyValue(Memo), Table()], _narrow(2)).plan([], info={"memo": "x"})


def test_a_wrapped_value_is_measured_line_by_line() -> None:
    class Two(BaseModel):
        a: Annotated[int, Layout(header="a")]
        b: Annotated[int, Layout(header="b")]

    report = _report([KeyValue(Memo), Table()], Two)
    for memo in ("x", "x\nx"):
        plan = report.plan([], info={"memo": memo})
        # どの行も 2 列目に入るので、表の右には広げない。
        assert {cell.col_span for cell in plan.cells} == {1}
        assert plan.print_area is not None
        assert plan.print_area.last_col == 2


def test_check_reports_a_total_on_a_wrapped_text_column() -> None:
    class Wrong(BaseModel):
        a: Annotated[str, Field(max_length=5), Layout(header="a", total="sum", overflow=Wrap())]

    assert "layout_error" in {finding.kind for finding in check(_report(Table(), Wrong))}


def test_check_accepts_a_key_value_without_items() -> None:
    class Empty(BaseModel):
        pass

    class Full(BaseModel):
        a: Annotated[int, Layout(header="a", width=Fill)]

    report = _report([KeyValue(Empty), Table()], Full)
    assert report.plan([], info={}).warnings == []
    assert check(report) == []


def test_docs_count_rows_with_the_header_height_of_the_report() -> None:
    class Labels(BaseModel):
        x: Annotated[str, Field(max_length=3), Layout(header="長" * 25)]

    class Item(BaseModel):
        a: Annotated[int, Layout(header="a")]
        b: Annotated[
            str, Field(max_length=2), Layout(header="見" * 20, width=Fill, overflow=Wrap())
        ]

    report = _report([KeyValue(Labels), Table(repeat_header=True)], Item)
    plan = report.plan([{"a": 1, "b": "x"}] * 150, info={"x": "x"})
    assert plan.row_heights[2] == pytest.approx(
        2 * LINE_PT
    )  # 項目名が 1 列目を広げ、見出しが折れる
    second, third = (page_break.before_row for page_break in plan.page_breaks[:2])
    assert f"最大 {third - second} 行" in docs(report)


def test_totals_keep_every_digit() -> None:
    huge = Decimal("1e1000")
    assert total_of([huge, Decimal(1), -huge], "a") == 1
    assert total_of([9e307, 9e307], "a") == Decimal("1.8e308")  # 無限大にしない
    with pytest.raises(ValueError, match="a: 桁の差が大きすぎて"):
        total_of([Decimal("1e20000"), Decimal(1)], "a")


def test_a_total_beyond_the_float_range_is_written_as_text() -> None:
    class Big(BaseModel):
        a: Annotated[float, Layout(header="a", total="sum")]

    plan = _report(Table(), Big).plan([{"a": 9e307}] * 2)
    assert plan.cells[-1].value == "1.8E+308"
