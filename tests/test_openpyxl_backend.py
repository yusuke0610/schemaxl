"""openpyxl バックエンドの薄いテスト(第6段)。

固定の PlacementPlan を書き出し、生成された xlsx を openpyxl で読み戻して
「solver の決定がファイルへ反映されているか」だけを確認する。網羅は不要。

このテストは backend 層のものなので openpyxl を import してよい
(core 層のテストは純 Python に保つ、という制約の対象外)。
"""

from dataclasses import replace

import pytest
from openpyxl import load_workbook

from schemaxl.backends.openpyxl_backend import OpenpyxlBackend, write_xlsx
from schemaxl.core.plan import CellPlacement, CellRange, PageBreak, PageSetup, PlacementPlan
from schemaxl.core.units import mm


def _fixed_plan() -> PlacementPlan:
    return PlacementPlan(
        cells=[
            CellPlacement(row=1, col=1, value="児童名", font_pt=11),
            CellPlacement(row=1, col=2, value="アレルゲン", font_pt=11),
            CellPlacement(row=2, col=1, value="山田", font_pt=11, wrap=True),
            CellPlacement(row=2, col=2, value="卵、乳", font_pt=8),
            CellPlacement(row=3, col=1, value="佐藤", font_pt=11, wrap=True),
            CellPlacement(row=3, col=2, value="小麦", font_pt=8),
        ],
        page_breaks=[PageBreak(before_row=3)],
        column_widths={1: 66.9, 2: 111.5},
        row_heights={1: 14.0, 2: 13.2, 3: 13.2},
        header_rows=1,
        page=PageSetup(
            paper="A4",
            orientation="portrait",
            width_pt=mm(210).to_pt(),
            height_pt=mm(297).to_pt(),
            margin_top_pt=mm(15).to_pt(),
            margin_right_pt=mm(15).to_pt(),
            margin_bottom_pt=mm(15).to_pt(),
            margin_left_pt=mm(15).to_pt(),
        ),
        print_area=CellRange(first_row=1, first_col=1, last_row=3, last_col=2),
    )


def test_cell_values_are_written_and_read_back(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    write_xlsx(_fixed_plan(), str(path))

    ws = load_workbook(str(path)).active
    assert ws.cell(row=1, column=1).value == "児童名"
    assert ws.cell(row=1, column=2).value == "アレルゲン"
    assert ws.cell(row=2, column=2).value == "卵、乳"
    assert ws.cell(row=3, column=1).value == "佐藤"


def test_font_size_and_wrap_are_applied(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    write_xlsx(_fixed_plan(), str(path))

    ws = load_workbook(str(path)).active
    assert ws.cell(row=2, column=1).alignment.wrap_text is True  # Wrap セル
    assert ws.cell(row=2, column=2).font.size == 8  # Shrink 後のフォント


def test_repeat_header_becomes_print_title_rows(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    write_xlsx(_fixed_plan(), str(path))

    ws = load_workbook(str(path)).active
    # openpyxl は絶対参照へ正規化して読み戻す($1:$1)。
    assert ws.print_title_rows == "$1:$1"


def test_page_break_before_row_is_written_after_the_previous_row(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    write_xlsx(_fixed_plan(), str(path))

    ws = load_workbook(str(path)).active
    # before_row=3 → 行 2 の直後で改ページ(openpyxl の Break id=2)。
    break_ids = [brk.id for brk in ws.row_breaks.brk]
    assert 2 in break_ids


def test_column_widths_and_row_heights_are_written(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    write_xlsx(_fixed_plan(), str(path))

    ws = load_workbook(str(path)).active
    # Excel の列幅 1 単位は、標準フォント(Calibri 11pt)の数字 1 文字 = 1038/2048 em。
    assert ws.column_dimensions["A"].width == pytest.approx(66.9 / (11 * 1038 / 2048))
    assert ws.row_dimensions[2].height == 13.2


def test_paper_size_and_orientation_are_written(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    write_xlsx(_fixed_plan(), str(path))

    ws = load_workbook(str(path)).active
    assert ws.page_setup.paperSize == 9  # OOXML の A4
    assert ws.page_setup.orientation == "portrait"


def test_landscape_orientation_is_written(tmp_path) -> None:
    plan = _fixed_plan()
    assert plan.page is not None
    plan.page = replace(plan.page, orientation="landscape")
    path = tmp_path / "report.xlsx"
    write_xlsx(plan, str(path))

    ws = load_workbook(str(path)).active
    assert ws.page_setup.orientation == "landscape"


def test_margins_are_written_in_inches(tmp_path) -> None:
    """solver が pt で決めた余白が、OOXML の単位(インチ)へ変換されて載ること。"""
    path = tmp_path / "report.xlsx"
    write_xlsx(_fixed_plan(), str(path))

    ws = load_workbook(str(path)).active
    expected = 15 / 25.4  # 15mm をインチへ
    assert ws.page_margins.top == pytest.approx(expected)
    assert ws.page_margins.right == pytest.approx(expected)
    assert ws.page_margins.bottom == pytest.approx(expected)
    assert ws.page_margins.left == pytest.approx(expected)
    # ヘッダ / フッタ領域は明示的に 0(openpyxl 既定の 0.3 inch を残さない)。
    assert ws.page_margins.header == pytest.approx(0.0)
    assert ws.page_margins.footer == pytest.approx(0.0)


def test_print_area_is_written(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    write_xlsx(_fixed_plan(), str(path))

    ws = load_workbook(str(path)).active
    # ヘッダ 1 行 + データ 2 行 × 2 列。
    assert "$A$1:$B$3" in str(ws.print_area)


def test_plan_without_page_setup_leaves_defaults(tmp_path) -> None:
    """page が None の plan は書き出せる(ページ設定に触れない)。"""
    path = tmp_path / "report.xlsx"
    write_xlsx(PlacementPlan(cells=[CellPlacement(row=1, col=1, value="x")]), str(path))

    ws = load_workbook(str(path)).active
    assert ws.cell(row=1, column=1).value == "x"
    assert ws.print_area in ([], None, "")


def test_unknown_paper_is_rejected(tmp_path) -> None:
    plan = _fixed_plan()
    assert plan.page is not None
    plan.page = replace(plan.page, paper="Tabloid")
    with pytest.raises(ValueError, match="Tabloid"):
        write_xlsx(plan, str(tmp_path / "report.xlsx"))


def test_sheet_name_is_written(tmp_path) -> None:
    path = tmp_path / "out.xlsx"
    write_xlsx(replace(_fixed_plan(), sheet_name="児童一覧"), str(path))
    assert load_workbook(str(path)).active.title == "児童一覧"


def test_plan_without_sheet_name_keeps_the_default_title(tmp_path) -> None:
    path = tmp_path / "out.xlsx"
    write_xlsx(_fixed_plan(), str(path))
    assert load_workbook(str(path)).active.title == "Sheet"


@pytest.mark.parametrize("name", ["", "a" * 32, "2026/09", "[draft]", "a:b", "a*b", "a?b", "a\\b"])
def test_sheet_names_excel_rejects_are_refused(tmp_path, name: str) -> None:
    with pytest.raises(ValueError, match="シート名"):
        write_xlsx(replace(_fixed_plan(), sheet_name=name), str(tmp_path / "out.xlsx"))


def test_openpyxl_backend_writes_via_write_xlsx(tmp_path) -> None:
    path = tmp_path / "out.xlsx"
    OpenpyxlBackend().write(_fixed_plan(), path)
    assert load_workbook(str(path)).active.cell(row=1, column=1).value is not None


def test_typed_values_and_number_formats_are_read_back(tmp_path) -> None:
    from datetime import date, datetime
    from decimal import Decimal

    plan = PlacementPlan(
        cells=[
            CellPlacement(row=1, col=1, value=1234567, value_kind="number", number_format="#,##0"),
            CellPlacement(row=1, col=2, value="12.50", value_kind="decimal"),
            CellPlacement(
                row=1, col=3, value="2026-09-03", value_kind="date", number_format="yyyy/mm/dd"
            ),
            CellPlacement(
                row=1,
                col=4,
                value="2026-09-03T08:05:00",
                value_kind="datetime",
                number_format="yyyy-mm-dd hh:mm",
            ),
            CellPlacement(row=1, col=5, value=True, value_kind="bool"),
            CellPlacement(row=1, col=6, value=None),
        ]
    )
    path = tmp_path / "out.xlsx"
    write_xlsx(plan, str(path))

    ws = load_workbook(str(path)).active
    qty, price, served_on, served_at, ok, empty = (ws.cell(row=1, column=c) for c in range(1, 7))
    assert (qty.value, qty.number_format) == (1234567, "#,##0")
    # Excel は数値を倍精度で持つので、Decimal は数値として読み戻る。
    assert price.value == pytest.approx(float(Decimal("12.50")))
    assert isinstance(price.value, float)
    # openpyxl は日付セルを datetime として読み戻す。
    assert served_on.value == datetime.fromisoformat("2026-09-03T00:00")
    assert served_on.number_format == "yyyy/mm/dd"
    assert served_at.value == datetime.fromisoformat("2026-09-03T08:05")
    assert ok.value is True
    assert empty.value is None
    assert date(2026, 9, 3) == served_on.value.date()


@pytest.mark.parametrize("name", ["'Report", "Report'", "History", "history"])
def test_remaining_excel_invalid_sheet_names_are_rejected(tmp_path, name) -> None:
    path = tmp_path / "report.xlsx"
    with pytest.raises(ValueError, match="シート名"):
        write_xlsx(replace(_fixed_plan(), sheet_name=name), str(path))
    assert not path.exists()


def test_interior_apostrophe_in_a_sheet_name_is_allowed(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    write_xlsx(replace(_fixed_plan(), sheet_name="O'Brien"), str(path))
    assert load_workbook(str(path)).sheetnames == ["O'Brien"]


# --- 文字列を数式・エラー値として書かない(#29) -----------------------------


@pytest.mark.parametrize(
    "text",
    ["=1+1", '=HYPERLINK("https://example.com","x")', "==", "#N/A", "#REF!", "=", "+1", "普通"],
)
def test_text_is_never_written_as_a_formula_or_error(tmp_path, text) -> None:
    path = tmp_path / "report.xlsx"
    write_xlsx(PlacementPlan(cells=[CellPlacement(row=1, col=1, value=text, font_pt=8)]), path)

    cell = load_workbook(path).active["A1"]
    assert (cell.value, cell.data_type) == (text, "s")
    assert cell.font.size == 8


@pytest.mark.parametrize(("text", "quoted"), [("=1+1", True), ("#N/A", True), ("普通", False)])
def test_formula_like_text_stays_text_when_edited_in_excel(tmp_path, text, quoted) -> None:
    # quotePrefix が無いと、Excel でセルを編集して確定した時点で数式に変わってしまう。
    path = tmp_path / "report.xlsx"
    write_xlsx(PlacementPlan(cells=[CellPlacement(row=1, col=1, value=text)]), path)
    assert bool(load_workbook(path).active["A1"].quotePrefix) is quoted


@pytest.mark.parametrize("name", ["Report\x00", "a\x0bb", "a\nb", "a\tb", "a\uffff"])
def test_sheet_names_with_control_characters_are_refused(tmp_path, name) -> None:
    with pytest.raises(ValueError, match="シート名"):
        write_xlsx(replace(_fixed_plan(), sheet_name=name), tmp_path / "out.xlsx")


@pytest.mark.parametrize("name", ["山田/花子", "山田\t花子", "山田花子'", "山田花子" * 8])
def test_sheet_name_errors_do_not_leak_the_name(tmp_path, name) -> None:
    with pytest.raises(ValueError, match="シート名") as error:
        write_xlsx(replace(_fixed_plan(), sheet_name=name), tmp_path / "out.xlsx")
    assert "山田" not in str(error.value)


@pytest.mark.parametrize("char", ["\x01", "\ud800", "\uffff"])
def test_unstorable_text_in_a_hand_built_plan_is_refused_by_position(tmp_path, char) -> None:
    # Report を通さず PlacementPlan を直接組み立てた場合も、値を文面に出さずに止める。
    path = tmp_path / "out.xlsx"
    plan = PlacementPlan(cells=[CellPlacement(row=2, col=3, value=f"秘密{char}")])
    with pytest.raises(ValueError, match=r"セル C2: .*3 文字目") as error:
        write_xlsx(plan, path)
    assert "秘密" not in str(error.value)
    assert not path.exists()


def test_empty_text_is_written_as_text_but_reads_back_as_none(tmp_path) -> None:
    path = tmp_path / "out.xlsx"
    write_xlsx(PlacementPlan(cells=[CellPlacement(row=1, col=1, value="")]), path)
    assert load_workbook(path).active["A1"].value is None


def test_styles_are_written_and_read_back(tmp_path) -> None:
    path = tmp_path / "out.xlsx"
    styled = CellPlacement(
        row=1,
        col=1,
        value="金額",
        font_pt=9,
        wrap=True,
        bold=True,
        align="right",
        valign="center",
        background="#DDEBF7",
        border="thin",
    )
    write_xlsx(PlacementPlan(cells=[styled, CellPlacement(row=1, col=2, value="備考")]), path)

    sheet = load_workbook(path).active
    cell, plain = sheet["A1"], sheet["B1"]
    assert (cell.font.size, cell.font.bold) == (9, True)
    alignment = cell.alignment
    assert (alignment.horizontal, alignment.vertical, alignment.wrap_text) == (
        "right",
        "center",
        True,
    )
    assert (cell.fill.fill_type, cell.fill.fgColor.rgb[-6:]) == ("solid", "DDEBF7")
    sides = (cell.border.left, cell.border.right, cell.border.top, cell.border.bottom)
    assert [side.style for side in sides] == ["thin"] * 4

    assert (plain.font.bold, plain.fill.fill_type) == (False, None)
    assert (plain.alignment.horizontal, plain.alignment.vertical) == (None, "top")
    assert plain.border.left.style is None


@pytest.mark.parametrize(
    ("font_pt", "bold", "size"), [(None, True, 11), (8, False, 8), (8, True, 8)]
)
def test_only_the_declared_font_properties_change(tmp_path, font_pt, bold, size) -> None:
    path = tmp_path / "out.xlsx"
    cells = [CellPlacement(row=1, col=1, value="合計", font_pt=font_pt, bold=bold)]
    write_xlsx(PlacementPlan(cells=cells), path)
    sheet = load_workbook(path).active
    font, default = sheet["A1"].font, sheet["Z9"].font
    assert (font.bold, font.size) == (bold, size)
    assert font.name is not None
    assert (font.name, font.scheme) == (default.name, default.scheme)


def test_border_surrounds_the_whole_merged_range(tmp_path) -> None:
    path = tmp_path / "out.xlsx"
    cells = [CellPlacement(row=1, col=1, col_span=3, value="表題", border="thin")]
    write_xlsx(PlacementPlan(cells=cells), path)
    sheet = load_workbook(path).active
    assert sheet["A1"].border.left.style == "thin"
    assert sheet["B1"].border.top.style == "thin"
    assert sheet["C1"].border.right.style == "thin"


def test_a_font_name_replaces_the_theme_font(tmp_path) -> None:
    path = tmp_path / "out.xlsx"
    cells = [CellPlacement(row=1, col=1, value="合計", font_name="游ゴシック")]
    write_xlsx(PlacementPlan(cells=cells), path)
    font = load_workbook(path).active["A1"].font
    # scheme が残っていると、Excel は名前よりテーマのフォントを優先する。
    assert (font.name, font.scheme, font.size) == ("游ゴシック", None, 11)


@pytest.mark.parametrize("name", ["A\x0bB", "", "あ" * 32])
def test_a_font_name_excel_cannot_store_is_rejected(tmp_path, name) -> None:
    # Table を通さずに組み立てた plan も、開けないファイルにしない。
    path = tmp_path / "out.xlsx"
    with pytest.raises(ValueError, match="font"):
        write_xlsx(PlacementPlan(cells=[CellPlacement(row=1, col=1, font_name=name)]), path)
    assert not path.exists()


@pytest.mark.parametrize(("paper", "code"), [("A3", 8), ("B5", 13), ("Letter", 1)])
def test_other_paper_sizes_are_written(tmp_path, paper, code) -> None:
    plan = _fixed_plan()
    assert plan.page is not None
    plan.page = replace(plan.page, paper=paper)
    path = tmp_path / "report.xlsx"
    write_xlsx(plan, path)
    assert load_workbook(path).active.page_setup.paperSize == code


def _write_footer(path, text: str):
    plan = _fixed_plan()
    assert plan.page is not None
    plan.page = replace(plan.page, footer=text, footer_margin_pt=9.0)
    write_xlsx(plan, path)
    return load_workbook(path).active


def test_page_numbers_become_excel_codes(tmp_path) -> None:
    ws = _write_footer(tmp_path / "out.xlsx", "R&D {{社外秘}} {page} / {pages}")
    # 文字としての "&" は "&&"。そのままだと Excel が "&D" を日付と解釈する。
    assert ws.oddFooter.center.text == "R&&D {社外秘} &P / &N"
    assert ws.oddHeader.center.text is None
    assert ws.page_margins.footer == pytest.approx(9.0 / 72)


@pytest.mark.parametrize("text", ["{page}-1", "{page}+10", "{pages}-1", "{page} / {pages}+1"])
def test_a_page_number_excel_would_calculate_is_rejected(tmp_path, text) -> None:
    # Excel は "&P-1" を「ページ番号 - 1」として印字する。
    with pytest.raises(ValueError, match="footer"):
        _write_footer(tmp_path / "out.xlsx", text)


def test_a_dash_between_page_and_total_is_allowed(tmp_path) -> None:
    assert _write_footer(tmp_path / "out.xlsx", "{page}-{pages}").oddFooter.center.text == "&P-&N"


@pytest.mark.parametrize(
    "name", ["Page", "Pages", "Date", "Time", "File", "Path", "Tab", "Picture"]
)
def test_text_openpyxl_would_turn_into_a_code_is_rejected(tmp_path, name) -> None:
    # openpyxl は保存時に "&[Date]" を "&D" へ置き換えるので、文字のまま残せない。
    with pytest.raises(ValueError, match=r"footer: .*&\["):
        _write_footer(tmp_path / "out.xlsx", f"社外秘 &[{name}]")


@pytest.mark.parametrize("text", ["& [Page]", "[Page]", "&[page]", "&[Other]"])
def test_other_brackets_are_kept_as_text(tmp_path, text) -> None:
    ws = _write_footer(tmp_path / "out.xlsx", text)
    assert ws.oddFooter.center.text == text.replace("&", "&&")


def test_a_footer_longer_than_excel_can_store_is_rejected(tmp_path) -> None:
    assert _write_footer(tmp_path / "ok.xlsx", "あ" * 253).oddFooter.center.text == "あ" * 253
    with pytest.raises(ValueError, match="255"):
        _write_footer(tmp_path / "long.xlsx", "あ" * 254)


def test_footer_text_excel_cannot_store_is_rejected(tmp_path) -> None:
    with pytest.raises(ValueError, match=r"U\+000B"):
        _write_footer(tmp_path / "out.xlsx", "社外\x0b秘")
