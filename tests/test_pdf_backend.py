"""PDF バックエンドのテスト。書き出した PDF を pypdf で読み戻し、文字と位置を確かめる。

フォントは幅の分かっているものをその場で作る(全角 1em、半角 0.5em)。
"""

import builtins
import json
import re
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Annotated, Any, NamedTuple

import pytest
from examples.allergy_report import AllergyReport
from fontTools.ttLib import TTCollection, TTFont
from pydantic import BaseModel, Field
from pypdf import PdfReader

from schemaxl import (
    A4,
    Auto,
    Fill,
    HeaderStyle,
    KeyValue,
    Layout,
    PdfBackend,
    Report,
    Shrink,
    Table,
    Text,
    Truncate,
    Wrap,
    mm,
)
from schemaxl.core.errors import WARNING_OVERFLOW, LayoutError, LayoutWarning, SchemaxlWarning
from schemaxl.core.overflow import default_measure
from schemaxl.core.plan import CellPlacement, CellRange, PageBreak, PageSetup, PlacementPlan
from schemaxl.testing import extreme_rows
from schemaxl.testing._snapshot import dump_plan
from tests.fontfile import build_font
from tests.test_extreme import INFO, MealReport, TypesReport

HALF = [chr(code) for code in range(0x20, 0x7F)]
FULL = [chr(code) for code in range(0x3041, 0x30FF)] + list(
    "、。漢字見出表題備考数合計名前日付\ufa19\u795e"
)
MARGIN = mm(15).to_pt()
PADDING = 1.5  # Excel の 2px


@pytest.fixture(scope="module")
def font(tmp_path_factory) -> str:
    widths = dict.fromkeys(HALF, 500) | dict.fromkeys(FULL, 1000)
    return build_font(tmp_path_factory.mktemp("fonts") / "Even.ttf", widths)


@pytest.fixture(scope="module")
def pdf(font) -> PdfBackend:
    return PdfBackend(font)


class Drawn(NamedTuple):
    text: str
    x: float
    y: float  # 用紙の上端から基準線まで
    font_pt: float


def _drawn(path: Path) -> list[list[Drawn]]:
    """ページごとの、描かれた文字列とその位置。"""
    pages = []
    for page in PdfReader(path).pages:
        found: list[Drawn] = []
        height = float(page.mediabox.height)

        def visit(text: str, cm: Any, tm: Any, _font: Any, size: float, found=found, height=height):
            if text.strip():
                found.append(Drawn(text.strip(), tm[4], height - tm[5], size))

        page.extract_text(visitor_text=visit)
        pages.append(found)
    return pages


def _plan(*cells: CellPlacement, **changes: Any) -> PlacementPlan:
    page = PageSetup("A4", "portrait", 595.0, 842.0, MARGIN, MARGIN, MARGIN, MARGIN)
    plan = PlacementPlan(
        cells=list(cells), column_widths={1: 100.0, 2: 60.0}, row_heights={1: 40.0, 2: 20.0}
    )
    return replace(plan, page=page, **changes)


def _write(pdf: PdfBackend, plan: PlacementPlan, tmp_path: Path) -> list[list[Drawn]]:
    path = tmp_path / "report.pdf"
    pdf.write(plan, path)
    return _drawn(path)


class Row(BaseModel):
    name: Annotated[str, Field(max_length=10), Layout(header="名前", overflow=Wrap())]
    count: Annotated[int, Layout(header="数", number_format="#,##0", total="sum")]
    day: Annotated[date | None, Layout(header="日付")]
    note: Annotated[str, Layout(header="備考", width=Fill, overflow=Wrap())]


class Info(BaseModel):
    title: Annotated[str, Layout(header="表題")]


class RowReport(Report[Row]):
    page = A4(margin=mm(15), header="見出し", footer="{page} / {pages}")
    body = (KeyValue(bind=Info), Table(border="thin", total_label="合計"), Text("{count} 名"))


ROWS = [
    {"name": f"ひと{n}", "count": 1000 + n, "day": date(2026, 1, 2), "note": "あ" * (n % 60)}
    for n in range(80)
]


def test_a_report_is_drawn_page_by_page_as_planned(pdf, tmp_path) -> None:
    path = tmp_path / "report.pdf"
    info = {"title": "あいう"}
    RowReport.render(ROWS, path, backend=pdf, measure=pdf.measure, info=info, sheet_name="表")
    plan = RowReport.plan(ROWS, measure=pdf.measure, info=info)

    reader = PdfReader(path)
    assert reader.metadata is not None
    assert reader.metadata.title == "表"
    pages = _drawn(path)
    assert len(pages) == len(plan.page_breaks) + 1 == 3
    starts = [1, *(page_break.before_row for page_break in plan.page_breaks), 1000]
    for number, (page, start, end) in enumerate(zip(pages, starts, starts[1:]), start=1):
        size = reader.pages[number - 1].mediabox
        assert (float(size.width), float(size.height)) == pytest.approx((595.276, 841.89), abs=0.01)
        rows = list(range(start, end))
        if number > 1:
            rows.insert(0, plan.header_first_row)  # 見出しを各ページで繰り返す
        expected = [
            line
            for row in rows
            for cell in plan.cells
            if cell.row == row
            for line in (cell.lines or ([str(cell.value)] if cell.value else []))
        ]
        texts = [drawn.text for drawn in page]
        assert texts == [*expected, "見出し", f"{number} / 3"]
        # 本文は余白の内側に収まる。
        body = page[:-2]
        assert min(drawn.y for drawn in body) > MARGIN
        assert max(drawn.y for drawn in body) < 841.89 - MARGIN
    # 数値と日付は表示書式を適用した文字で描く。
    assert {"1,000", "2026-01-02"} <= {drawn.text for drawn in pages[0]}


def test_the_page_texts_are_centered_in_the_margins(pdf, tmp_path) -> None:
    path = tmp_path / "report.pdf"
    RowReport.render([], path, backend=pdf, info={"title": ""})
    *_, header, footer = _drawn(path)[0]
    for drawn, width in ((header, 33.0), (footer, 5 * 5.5)):
        assert drawn.x + width / 2 == pytest.approx(595.276 / 2, abs=0.01)
    middle = 0.38 * 11  # 文字の中央から基準線まで
    assert header.y - middle == pytest.approx(MARGIN / 2, abs=0.01)
    assert footer.y - middle == pytest.approx(841.89 - MARGIN / 2, abs=0.01)


# --- 1 セルの描き方 ---------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "shift"),
    [
        ({}, 0.0),
        ({"align": "center"}, 0.5),
        ({"align": "right"}, 1.0),
        ({"value": 12, "value_kind": "number"}, 1.0),
        ({"value": "12", "value_kind": "decimal"}, 1.0),
        ({"value": True, "value_kind": "bool", "lines": ("AB",)}, 0.5),
        ({"value": 12, "value_kind": "number", "align": "left"}, 0.0),
    ],
)
def test_text_is_aligned_inside_the_cell(pdf, tmp_path, changes, shift) -> None:
    cell = replace(CellPlacement(row=1, col=2, value="ab", font_pt=10.0), **changes)
    [[drawn]] = _write(pdf, _plan(cell), tmp_path)
    room = 60.0 - 2 * PADDING - 10.0
    assert drawn.x == pytest.approx(MARGIN + 100.0 + PADDING + room * shift, abs=0.01)


@pytest.mark.parametrize(("valign", "shift"), [("top", 0.0), ("center", 0.5), ("bottom", 1.0)])
def test_lines_are_stacked_from_the_vertical_position(pdf, tmp_path, valign, shift) -> None:
    cell = CellPlacement(1, 1, value="ab", lines=("a", "b"), font_pt=10.0, wrap=True, valign=valign)
    [[first, second]] = _write(pdf, _plan(cell, line_height=1.5), tmp_path)
    assert (first.text, second.text, first.font_pt) == ("a", "b", 10.0)
    assert second.y - first.y == pytest.approx(15.0, abs=0.01)
    top = MARGIN + (40.0 - 30.0) * shift
    assert first.y == pytest.approx(top + 7.5 + 3.8, abs=0.01)


def test_a_merged_cell_uses_the_width_of_all_its_columns(pdf, tmp_path) -> None:
    cell = CellPlacement(1, 1, col_span=2, row_span=2, value="ab", font_pt=10.0, align="right")
    [[drawn]] = _write(pdf, _plan(cell), tmp_path)
    assert drawn.x == pytest.approx(MARGIN + 160.0 - PADDING - 10.0, abs=0.01)


def _operators(path: Path) -> str:
    contents = PdfReader(path).pages[0].get_contents()
    assert contents is not None
    return contents.get_data().decode("latin-1")


def test_borders_and_backgrounds_are_drawn(pdf, tmp_path) -> None:
    path = tmp_path / "report.pdf"
    cell = CellPlacement(1, 1, value="a", background="#FF0000", border="medium", bold=True)
    pdf.write(_plan(cell), path)
    operators = _operators(path)
    box = r"42\.5\d+ 759\.4\d+ 100 40 re"
    fill = re.search(rf"1 0 0 rg.*?{box} f", operators, re.DOTALL)
    text = operators.index("Tj")
    border = re.search(rf"1\.5 w.*?{box} S", operators, re.DOTALL)
    assert fill is not None
    assert border is not None
    # 背景が文字を、文字が罫線を隠さない順。文字は黒で描く。
    assert fill.end() < text < border.start()
    assert "0 0 0 rg" in operators[fill.end() : text]
    assert "2 Tr" in operators  # 太字は輪郭も描く


def test_pages_without_a_repeated_header_start_with_their_own_rows(pdf, tmp_path) -> None:
    cells = [CellPlacement(row, 1, value=str(row)) for row in (1, 2)]
    pages = _write(pdf, _plan(*cells, page_breaks=[PageBreak(2)]), tmp_path)
    assert [[drawn.text for drawn in page] for page in pages] == [["1"], ["2"]]
    assert pages[0][0].y == pages[1][0].y


def test_only_the_print_area_is_drawn(pdf, tmp_path) -> None:
    cells = [CellPlacement(row, col, value=f"{row}-{col}") for row in (1, 2, 3) for col in (1, 2)]
    plan = _plan(*cells, row_heights={1: 20.0, 2: 20.0, 3: 20.0}, page_breaks=[PageBreak(3)])

    def texts(*area: int, **changes: Any) -> list[list[str]]:
        changed = replace(plan, print_area=CellRange(*area), **changes)
        return [[drawn.text for drawn in page] for page in _write(pdf, changed, tmp_path)]

    assert texts(1, 1, 3, 2) == [["1-1", "1-2", "2-1", "2-2"], ["3-1", "3-2"]]
    assert texts(1, 1, 2, 1) == [["1-1", "2-1"]]
    assert texts(2, 2, 3, 2) == [["2-2"], ["3-2"]]
    assert texts(2, 2, 3, 2, header_rows=1) == [["1-2", "2-2"], ["1-2", "3-2"]]
    [[first, *_]] = _write(pdf, replace(plan, print_area=CellRange(2, 2, 2, 2)), tmp_path)
    assert first.x == pytest.approx(MARGIN + PADDING, abs=0.01)  # 範囲の左上から詰める


# --- 文字とフォント ---------------------------------------------------------


def test_each_character_uses_the_first_font_that_has_it(font, tmp_path) -> None:
    narrow = build_font(tmp_path / "Narrow.ttf", {"a": 250})
    pdf = PdfBackend(narrow, (font, 0))
    assert pdf.measure("aあa", 10) == pytest.approx(2.5 + 10 + 2.5)
    [drawn] = _write(pdf, _plan(CellPlacement(1, 1, value="aあa", font_pt=10.0)), tmp_path)
    assert [d.text for d in drawn] == ["a", "あ", "a"]
    assert [d.x - drawn[0].x for d in drawn] == pytest.approx([0.0, 2.5, 12.5], abs=0.01)


def test_only_the_given_fonts_are_used_and_embedded(pdf, tmp_path) -> None:
    path = tmp_path / "report.pdf"
    pdf.write(_plan(CellPlacement(1, 1, value="aあ")), path)
    fonts = PdfReader(path).pages[0]["/Resources"]["/Font"].values()
    assert fonts
    for item in fonts:
        assert "/FontFile2" in item.get_object()["/FontDescriptor"]


@pytest.mark.parametrize("collection", [False, True])
def test_fonts_with_the_same_name_are_not_mixed_up(tmp_path, collection) -> None:
    # 書体名もファイル名も同じで、中身の違うフォント。
    first: Any = build_font(tmp_path / "Same.ttf", {"a": 600, "c": 400 + collection})
    if collection:
        fonts = TTCollection()
        fonts.fonts = [TTFont(first)]
        fonts.fonts.append(TTFont(build_font(tmp_path / "Same.ttf", {"a": 200, "b": 300})))
        fonts.save(tmp_path / "Same.ttc")
        backends = [PdfBackend((tmp_path / "Same.ttc", number)) for number in (0, 1)]
    else:
        backends = [PdfBackend(first)]
        backends.append(PdfBackend(build_font(tmp_path / "Same.ttf", {"a": 200, "b": 300})))
    for pdf, text, widths in zip(backends, ("aa", "ab"), ((600, 600), (200, 300))):
        path = tmp_path / "report.pdf"
        cell = CellPlacement(1, 1, value=text, font_pt=10.0, align="right")
        [[drawn]] = _write(pdf, _plan(cell), tmp_path)
        assert drawn.text == text
        right = MARGIN + 100.0 - PADDING
        assert drawn.x == pytest.approx(right - sum(widths) / 100, abs=0.01)
        [font] = PdfReader(path).pages[0]["/Resources"]["/Font"].values()
        assert font.get_object()["/Widths"][ord("a")] == widths[0]


def test_a_character_without_a_glyph_is_an_error_and_nothing_is_written(pdf, tmp_path) -> None:
    path = tmp_path / "report.pdf"
    with pytest.raises(ValueError, match=r"行 2 / 列 1: フォントに無い文字 U\+1F600") as raised:
        pdf.write(_plan(CellPlacement(2, 1, value="ひみつ😀")), path)
    assert "ひみつ" not in str(raised.value)  # 値は文面に載せない
    assert not path.exists()
    # 列幅を決める段階では止めず、近似で測る。
    assert pdf.measure("あ😀", 10) == pytest.approx(10 + default_measure("😀", 10))


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("a\tb", "a b"),
        ("a\nb", "ab"),
        ("漢\U000e0100字", "漢字"),  # 異体字セレクタ
        ("か\u3099は\u309a", "がぱ"),  # 分かれた濁点・半濁点
        ("\ufa19", "\ufa19"),  # 人名の異体字は、別の字に変えない
    ],
)
def test_characters_that_are_not_drawn_as_they_are(pdf, tmp_path, value, shown) -> None:
    [drawn] = _write(pdf, _plan(CellPlacement(1, 1, value=value)), tmp_path)
    assert "".join(d.text for d in drawn) == shown
    assert pdf.measure(value, 10) == pdf.measure(shown, 10)


def test_a_font_that_cannot_be_embedded_is_rejected(tmp_path) -> None:
    broken = tmp_path / "broken.ttf"
    broken.write_bytes(b"OTTO" + bytes(100))
    with pytest.raises(ValueError, match=r"broken\.ttf"):
        PdfBackend(broken)
    with pytest.raises(FileNotFoundError):
        PdfBackend(tmp_path / "missing.ttf")
    with pytest.raises(ValueError, match="1 つ以上"):
        PdfBackend()


def test_reportlab_is_only_needed_for_pdf(font, monkeypatch) -> None:
    original = builtins.__import__

    def without_reportlab(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("reportlab"):
            raise ImportError(name)
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_reportlab)
    with pytest.raises(ImportError, match=r"schemaxl\[pdf\]"):
        PdfBackend(font)


def test_a_plan_without_a_page_is_rejected(pdf, tmp_path) -> None:
    with pytest.raises(ValueError, match="用紙の設定"):
        pdf.write(PlacementPlan(), tmp_path / "report.pdf")


# --- 入りきらない文字 -------------------------------------------------------


KNOWN_OVERFLOW = LayoutWarning("", kind=WARNING_OVERFLOW, row=2, col=1)


def test_text_the_planner_thought_would_fit_is_an_error(pdf, tmp_path) -> None:
    path = tmp_path / "report.pdf"
    fits = CellPlacement(1, 1, value="あ" * 9, font_pt=10.0)  # 100 - 余白 3 = 97pt
    wide = CellPlacement(2, 1, value="あ" * 10, font_pt=10.0)
    pdf.write(_plan(fits), path)
    assert "W*" not in _operators(path)
    path.unlink()
    with pytest.raises(LayoutError, match="行 2 / 列 1: .*measure") as raised:
        pdf.write(_plan(fits, wide), path)
    assert "あ" not in str(raised.value)
    assert not path.exists()


def test_text_known_not_to_fit_is_clipped_to_the_cell(pdf, tmp_path) -> None:
    path = tmp_path / "report.pdf"
    wide = CellPlacement(2, 1, value="あ" * 10, font_pt=10.0)
    pdf.write(_plan(wide, warnings=[KNOWN_OVERFLOW]), path)
    assert re.search(r"100 20 re W\* n", _operators(path))


def test_a_number_that_does_not_fit_is_not_cut_into_another_number(pdf, tmp_path) -> None:
    number = CellPlacement(2, 1, value=12345678901234567890, value_kind="number", font_pt=10.0)
    [[drawn]] = _write(pdf, _plan(number, warnings=[KNOWN_OVERFLOW]), tmp_path)
    assert drawn.text == "#" * 19  # 97pt に入るだけ
    # 「#」で置き換えるときも、フォントに無い文字は見逃さない。
    missing = replace(number, lines=("１" * 20,))
    with pytest.raises(ValueError, match=r"U\+FF11"):
        _write(pdf, _plan(missing, warnings=[KNOWN_OVERFLOW]), tmp_path)


@pytest.mark.parametrize("report", [MealReport, TypesReport, AllergyReport])
@pytest.mark.filterwarnings("ignore::schemaxl.core.errors.SchemaxlWarning")
def test_extreme_values_fit_when_planned_with_the_same_font(report, tmp_path) -> None:
    rows = extreme_rows(report._row_model(), newlines=report is not AllergyReport)
    info = INFO if report is MealReport else None
    chars = set(dump_plan(report.plan(rows, info=info)))
    # 既定の近似とは違う幅にする(広げると、行の高さの上限を超えるデータがある)。
    widths = {
        ch: int(default_measure(ch, 1000)) - ord(ch) % 3 * 100 * (ch < "\u0300")
        for ch in chars
        if ch >= " "
    }
    pdf = PdfBackend(build_font(tmp_path / f"{report.__name__}.ttf", widths))
    report.render(
        rows, tmp_path / "a.pdf", backend=pdf, measure=pdf.measure, info=info, strict=False
    )


def test_overflow_known_to_the_solver_is_not_reported_twice(pdf, tmp_path) -> None:
    class Tight(BaseModel):
        name: Annotated[str, Layout(header="名", width=Auto(max=mm(20)), overflow=Shrink(min_pt=9))]

    class TightReport(Report[Tight]):
        page = A4(margin=mm(15))
        body = Table()

    path = tmp_path / "report.pdf"
    rows = [{"name": "あ" * 30}]
    with pytest.raises(LayoutError):
        TightReport.render(rows, path, backend=pdf)
    assert not path.exists()
    with pytest.warns(SchemaxlWarning) as caught:
        TightReport.render(rows, path, backend=pdf, strict=False)
    assert len(caught) == 1


# --- solver が plan に載せる行 ----------------------------------------------


def test_the_plan_carries_the_lines_to_draw() -> None:
    class Lines(BaseModel):
        wrap: Annotated[str, Layout(header="あ", width=Auto(max=mm(10)), overflow=Wrap())]
        cut: Annotated[str, Layout(header="い", width=Auto(max=mm(10)), overflow=Truncate())]
        plain: Annotated[str, Layout(header="う")]
        number: Annotated[int | None, Layout(header="え", number_format="#,##0")]
        flag: Annotated[bool, Layout(header="お")]

    class LinesReport(Report[Lines]):
        page = A4(margin=mm(15))
        body = Table(line_height=1.5, header_style=HeaderStyle(bold=True))

    rows = [("あいう", "あいう", "あ\nい", 1234, True), ("あ", "い", "う", None, False)]
    plan = LinesReport.plan(rows)
    assert plan.line_height == 1.5
    lines = {(cell.row, cell.col): cell.lines for cell in plan.cells}
    assert [lines[2, col] for col in range(1, 6)] == [
        ("あい", "う"),
        None,  # 切り詰めた文字は value に入っている
        ("あい",),  # 折り返さないセルでは、Excel は改行を無視する
        ("1,234",),
        ("TRUE",),
    ]
    # value をそのまま描けばよいセルには載せない。
    assert [lines[3, col] for col in range(1, 5)] == [None] * 4
    assert {lines[1, col] for col in range(1, 6)} == {None}
    json.dumps([cell.lines for cell in plan.cells])


def test_the_blocks_carry_the_lines_to_draw() -> None:
    class Long(BaseModel):
        item: Annotated[str, Layout(header="項目名" * 20, overflow=Wrap())]

    class Narrow(BaseModel):
        name: Annotated[str, Layout(header="名", width=Fill)]
        note: Annotated[str, Layout(header="備考", width=Auto(min=mm(90)))]

    class BlockReport(Report[Narrow]):
        page = A4(margin=mm(15))
        body = (Text("見出し" * 40), KeyValue(bind=Long), Table())

    plan = BlockReport.plan([], info={"item": "あ" * 200})
    for row, col, value in ((1, 1, "見出し" * 40), (2, 1, "項目名" * 20), (2, 2, "あ" * 200)):
        [cell] = [cell for cell in plan.cells if (cell.row, cell.col) == (row, col)]
        assert cell.lines is not None
        assert len(cell.lines) > 1
        assert "".join(cell.lines) == cell.value == value
