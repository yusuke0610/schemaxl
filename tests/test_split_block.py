"""`SplitBlock`(1 ページに入らない行を次のページに続ける)のテスト。

plan の内容は solver だけで確かめる。ファイルに書くのは、最後の 2 つだけ。
"""

import math
import random
import re
from typing import Annotated, Any

import openpyxl
import pytest
from pydantic import BaseModel, Field, create_model
from pypdf import PdfReader

from schemaxl import (
    A4,
    Auto,
    KeyValue,
    Layout,
    PdfBackend,
    Report,
    Shrink,
    Spacer,
    SplitBlock,
    Table,
    Text,
    Wrap,
    check,
    mm,
    profile,
    pt,
)
from schemaxl.core.docs import docs
from schemaxl.core.errors import LayoutError
from schemaxl.core.overflow import fit, paragraphs
from schemaxl.core.plan import PlacementPlan
from schemaxl.core.solver import solve, solve_rows, usable_width_pt
from tests.fontfile import build_font

PAGE = A4(margin=mm(15))
LINE_PT = 11 * Table(bind=None).line_height
NAME, MEMO, AGE = 1, 2, 3


class Row(BaseModel):
    name: Annotated[str, Layout(header="氏名")] = "見本"
    memo: Annotated[
        str, Layout(header="所見", width=Auto(min=mm(40), max=mm(40)), overflow=SplitBlock)
    ] = ""
    age: Annotated[int, Layout(header="年齢")] = 5


class Wrapped(Row):
    memo: Annotated[
        str, Layout(header="所見", width=Auto(min=mm(40), max=mm(40)), overflow=Wrap)
    ] = ""


def lines(count: int) -> str:
    """`count` 行の文字列。どの行にも番号があり、抜けや重なりが分かる。"""
    return "\n".join(f"{n} 行目" for n in range(count))


def table(bind: type[BaseModel] = Row, **options: Any) -> Table:
    return Table(bind=bind, border="thin", **{"repeat_header": True, **options})


def column(plan: PlacementPlan, col: int) -> list[Any]:
    """ヘッダより下の、列 `col` のセルの値。"""
    return [c.value for c in plan.cells if c.col == col and c.row > plan.header_first_row]


def page_heights(plan: PlacementPlan) -> list[float]:
    """ページごとの、使った高さ(繰り返すヘッダを含む)。"""
    starts = {page_break.before_row for page_break in plan.page_breaks}
    pages = [0.0]
    for row, height in plan.row_heights.items():
        if row in starts:
            pages.append(plan.row_heights[plan.header_first_row] if plan.header_rows else 0.0)
        pages[-1] += height
    return pages


def assert_sound(plan: PlacementPlan) -> None:
    """どのページも紙に収まり、結合セルはページをまたがず、行に隙間も重なりも無い。"""
    assert plan.page is not None and plan.print_area is not None
    printable = plan.page.height_pt - plan.page.margin_top_pt - plan.page.margin_bottom_pt
    assert max(page_heights(plan)) <= printable + 1e-6
    assert max(plan.row_heights.values()) <= 409.0
    assert list(plan.row_heights) == list(range(1, plan.print_area.last_row + 1))
    starts = {page_break.before_row for page_break in plan.page_breaks}
    # 表題などのブロックは列をまたぐので、表の列だけを見る。
    for col in [c.col for c in plan.cells if c.row == plan.header_first_row]:
        covered = [
            row
            for cell in plan.cells
            if cell.col == col and cell.row >= plan.header_first_row
            for row in range(cell.row, cell.row + cell.row_span)
        ]
        assert covered == list(range(plan.header_first_row, len(plan.row_heights) + 1))
    for cell in plan.cells:
        assert not starts & set(range(cell.row + 1, cell.row + cell.row_span))
        height = sum(plan.row_heights[cell.row + n] for n in range(cell.row_span))
        count = len(cell.lines) if cell.lines is not None else 1
        assert count * (cell.font_pt or 11) * plan.line_height <= height + 1e-6


@pytest.mark.parametrize("counts", [[1], [2, 1, 27], [20] * 12, []])
def test_rows_that_wrap_can_write_are_not_changed(counts: list[int]) -> None:
    rows = [{"memo": lines(count)} for count in counts]
    assert solve(PAGE, table(), rows) == solve(PAGE, table(Wrapped), rows)


def test_a_row_over_the_excel_limit_is_merged_but_not_divided() -> None:
    rows = [Row(memo=lines(35)), Row(memo="次")]
    with pytest.raises(LayoutError, match="409pt"):
        solve(PAGE, table(Wrapped), rows)
    plan = solve(PAGE, table(), rows)
    assert_sound(plan)
    assert plan.page_breaks == []
    assert column(plan, MEMO) == [lines(35), "次"]
    assert [(c.row, c.row_span) for c in plan.cells if c.col == NAME] == [(1, 1), (2, 2), (4, 1)]
    assert plan.row_heights[2] == plan.row_heights[3] == pytest.approx(35 * LINE_PT / 2)


@pytest.mark.parametrize("repeat_header", [True, False])
def test_a_row_longer_than_a_page_continues_with_the_other_values_repeated(
    repeat_header: bool,
) -> None:
    text = lines(130)
    rows = [Row(name="前"), Row(memo=text, age=6), Row(name="後")]
    plan = solve(PAGE, table(repeat_header=repeat_header), rows)
    assert_sound(plan)
    assert column(plan, NAME) == ["前", "見本", "見本", "見本", "後"]
    assert column(plan, AGE) == [5, 6, 6, 6, 5]
    pieces = column(plan, MEMO)[1:-1]
    assert "\n".join(pieces) == text
    # 前の行の下の残りから書き始め、最後の部分の下に次の行を置く。
    assert len(plan.page_breaks) == 2
    printable = PAGE.printable_size_pt()[1]
    assert all(printable - height < LINE_PT for height in page_heights(plan)[:-1])
    assert plan.warnings == []


def test_a_row_is_not_started_where_only_one_line_fits() -> None:
    room = math.floor(PAGE.printable_size_pt()[1] / LINE_PT) - 1  # ヘッダを除く
    for left in (1, 2):
        plan = solve(PAGE, table(), [*[Row()] * (room - left), Row(memo=lines(room + 5))])
        assert_sound(plan)
        first = column(plan, MEMO)[room - left]
        assert len(paragraphs(first)) == (room if left == 1 else 2)


@pytest.mark.parametrize("repeat_header", [True, False])
def test_a_row_that_fits_a_page_is_moved_rather_than_divided(repeat_header: bool) -> None:
    # 見出しを繰り返さなければ、2 ページ目以降は見出しのぶんも使える。
    fits = math.floor(PAGE.printable_size_pt()[1] / LINE_PT) - repeat_header
    for count, pages in ((fits, 2), (fits + 1, 2)):
        rows = [Row(memo=lines(20)), Row(memo=lines(count))]
        plan = solve(PAGE, table(repeat_header=repeat_header), rows)
        assert_sound(plan)
        pieces = column(plan, MEMO)
        assert (pieces == [lines(20), lines(count)]) is (count == fits)
        assert "\n".join(pieces[1:]) == lines(count)
        assert len(plan.page_breaks) == pages - 1


def test_the_first_row_is_divided_to_stay_below_the_title() -> None:
    body = (Text("表題", font_pt=100), table())
    plan = solve(PAGE, body, [Row(memo=lines(44))])
    assert_sound(plan)
    assert len(plan.page_breaks) == 1
    assert len(column(plan, MEMO)) == 2
    with pytest.raises(LayoutError, match="書き始めるのに要る高さ .*同じページに置く"):
        solve(PAGE, (Spacer(pt(400)), Spacer(pt(330)), table()), [Row(memo=lines(44))])


def test_a_finished_column_is_blank_while_another_continues() -> None:
    model = create_model(
        "Two",
        short=(Annotated[str | None, Layout(header="短", overflow=SplitBlock())], None),
        long=(Annotated[str, Layout(header="長", overflow=SplitBlock())], ...),
    )
    plan = solve(PAGE, table(model), [{"short": "済", "long": lines(60)}, {"long": lines(60)}])
    assert_sound(plan)
    assert column(plan, 1) == ["済", None, None, None]


def test_the_other_columns_must_fit_a_page() -> None:
    model = create_model(
        "Both",
        fixed=(Annotated[str, Layout(header="固定", overflow=Wrap())], ...),
        memo=(Annotated[str, Layout(header="所見", overflow=SplitBlock())], ...),
    )
    # 折り返すだけの列も、1 ページに入れば、続きのページにもう一度書く。
    plan = solve(PAGE, table(model), [{"fixed": lines(32), "memo": lines(80)}])
    assert_sound(plan)
    assert column(plan, 1) == [lines(32)] * 2
    with pytest.raises(LayoutError) as caught:
        solve(PAGE, table(model), [{"fixed": lines(70), "memo": lines(80)}])
    assert caught.value.row == 0


def test_warnings_point_at_every_place_the_value_is_written() -> None:
    model = create_model(
        "Narrow",
        name=(
            Annotated[str, Layout(header="名", width=Auto(max=mm(10)), overflow=Shrink(min_pt=9))],
            ...,
        ),
        memo=(Annotated[str, Layout(header="所見", overflow=SplitBlock())], ...),
    )
    rows = [{"name": "可", "memo": ""}, {"name": "長い名前です", "memo": lines(80)}]
    plan, sources = solve_rows(PAGE, table(model), rows)
    cells = [cell.row for cell in plan.cells if cell.value == "長い名前です"]
    assert len(cells) == 2
    assert [warning.row for warning in plan.warnings] == cells
    assert [sources[row] for row in cells] == [1, 1]


def test_only_the_part_with_a_wide_character_is_warned() -> None:
    model = create_model(
        "Wide",
        memo=(
            Annotated[
                str,
                Layout(header="h", width=Auto(min=pt(12), max=pt(12)), overflow=SplitBlock()),
            ],
            ...,
        ),
    )
    text = "\n".join(["a"] * 59 + ["漢"])
    plan = solve(PAGE, table(model), [{"memo": text}, {"memo": "漢"}, {"memo": "a"}])
    first, second, third, _ = (cell.row for cell in plan.cells[1:])
    assert [(w.row, w.col, w.kind) for w in plan.warnings] == [
        (second, 1, "overflow"),
        (third, 1, "overflow"),
    ]
    assert first == 2
    assert plan.warnings[0].overage_pt == plan.warnings[1].overage_pt


def test_the_total_is_not_affected() -> None:
    class Counted(Row):
        age: Annotated[int, Layout(header="年齢", total="sum")] = 5

    plan = solve(PAGE, (table(Counted, total_label="計"), Text("以上")), [Row(memo=lines(80))] * 2)
    assert column(plan, AGE)[-1] == 10
    assert plan.cells[-1].value == "以上"
    assert plan.cells[-1].row == max(plan.row_heights)


def test_random_texts_are_written_completely() -> None:
    rng = random.Random(0)
    words = ["あいうえお", "a", "long-word" * 5, " ", "  ", "\n", "\r\n", "が", "👨‍👩‍👧", "、"]
    for _ in range(15):
        rows = [
            Row(memo="".join(rng.choices(words, k=rng.choice([3, 60, 900]))))
            for _ in range(rng.randint(1, 5))
        ]
        declared = table(line_height=rng.choice([1.2, 1.5]), repeat_header=rng.random() < 0.5)
        plan, sources = solve_rows(PAGE, declared, rows)
        assert_sound(plan)
        width_pt = usable_width_pt(plan.column_widths[MEMO])
        for n, row in enumerate(rows):
            cells = [c for c in plan.cells if c.col == MEMO and sources.get(c.row) == n]
            whole = fit(row.memo, width_pt, Wrap()).lines
            shown = [c.lines if c.lines is not None else (str(c.value),) for c in cells]
            assert tuple(line for part in shown for line in part) == whole
            # Excel は value を自分で折り返す。ページの境目で切れて短くなった語が前の行に入ることは
            # あるが、行数が増えて見切れることはない。
            for cell, part in zip(cells, shown):
                again = fit(str(cell.value), width_pt, Wrap()).lines
                assert len(again) <= len(part)
                assert "".join("".join(again).split()) == "".join("".join(part).split())


def test_key_value_does_not_accept_it() -> None:
    class Info(BaseModel):
        note: Annotated[str, Layout(header="備考", overflow=SplitBlock())] = ""

    with pytest.raises(ValueError, match="note: KeyValue の項目に SplitBlock"):
        solve(PAGE, (KeyValue(bind=Info), table()), [Row()], info=Info())


class Declared(BaseModel):
    name: Annotated[str, Field(max_length=5), Layout(header="氏名")]
    memo: Annotated[
        str,
        Field(max_length=2000),
        Layout(header="所見", width=Auto(max=mm(40)), overflow=SplitBlock()),
    ]


class SplitReport(Report[Declared]):
    page = PAGE
    body = Table(repeat_header=True)


def test_check_and_docs_accept_long_values() -> None:
    assert check(SplitReport) == []
    text = docs(SplitReport)
    assert "次のページに続ける)" in text
    assert "1 ページに入らない行は、次のページに続ける" in text


def test_profile_counts_data_rows() -> None:
    class Narrow(BaseModel):
        name: Annotated[str, Layout(header="名", width=Auto(max=mm(10)), overflow=Shrink(min_pt=9))]
        fixed: Annotated[str, Layout(header="固定", overflow=Wrap())] = ""
        memo: Annotated[str, Layout(header="所見", overflow=SplitBlock())] = ""

    class NarrowReport(Report[Narrow]):
        page = PAGE
        body = Table(repeat_header=True)

    rows = [
        {"name": "可", "memo": lines(200)},
        {"name": "長い名前です", "memo": lines(100)},
        {"name": "可", "fixed": lines(70), "memo": lines(100)},
        {"name": "長い名前です"},
    ]
    found = {(f.kind, f.field_name): f.rows for f in profile(NarrowReport, rows).findings}
    assert found == {("overflow", "name"): (1, 3), ("layout_error", "fixed"): (2,)}


def test_profile_names_the_column_that_needs_two_lines_to_start() -> None:
    class Titled(Report[Row]):
        page = PAGE
        body = (Spacer(pt(400)), Spacer(pt(325)), Table(repeat_header=True))

    [finding] = profile(Titled, [{"memo": lines(3)}, {"memo": "可"}]).findings
    assert (finding.kind, finding.field_name, finding.rows) == ("layout_error", "memo", (0,))


def test_the_excel_file_has_merged_cells_within_pages(tmp_path) -> None:
    path = tmp_path / "split.xlsx"
    SplitReport().render([{"name": "見本", "memo": lines(90)}], path)
    sheet = openpyxl.load_workbook(path).active
    breaks = [item.id for item in sheet.row_breaks.brk]
    assert len(breaks) == 1
    merged = [cells for cells in sheet.merged_cells.ranges if cells.min_col == 2]
    assert merged
    assert not any(cells.min_row <= breaks[0] < cells.max_row for cells in merged)
    texts = [sheet.cell(row, 2).value for row in (2, breaks[0] + 1)]
    assert "\n".join(texts) == lines(90)
    assert [sheet.cell(row, 1).value for row in (2, breaks[0] + 1)] == ["見本", "見本"]


def test_the_pdf_has_every_line(tmp_path) -> None:
    text = "\n".join(f"{n:03}" for n in range(130))
    pdf = PdfBackend(
        build_font(tmp_path / "Even.ttf", dict.fromkeys("0123456789AB見本氏名所", 500))
    )
    path = tmp_path / "split.pdf"
    SplitReport().render([{"name": "AB", "memo": text}], path, backend=pdf, measure=pdf.measure)
    pages = [page.extract_text() for page in PdfReader(path).pages]
    assert len(pages) == 3
    assert all("AB" in page for page in pages)
    shown = [number for page in pages for number in re.findall(r"\d{3}", page)]
    assert shown == text.split()
