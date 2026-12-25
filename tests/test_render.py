"""Report.render の E2E テスト(第7段)。

モデル → solver → PlacementPlan → openpyxl backend のパイプライン全体を
render 経由で通し、xlsx を読み戻して確認する。レイアウト計算の網羅は
test_solver.py が担うので、ここでは入力契約(dict / Sequence / 検証)と
配線の正しさだけを見る。
"""

import warnings
from datetime import date, datetime
from typing import Annotated

import pytest
from openpyxl import load_workbook
from pydantic import BaseModel, Field, ValidationError, create_model

from schemaxl import KeyValue, PlacementPlan, Text
from schemaxl.core.errors import LayoutError, SchemaxlWarning
from schemaxl.core.model import Auto, Fill, Layout, Report, Table
from schemaxl.core.overflow import Shrink, Truncate, Wrap
from schemaxl.core.page import A4
from schemaxl.core.units import mm


class AllergyRow(BaseModel):
    child_name: Annotated[str, Field(max_length=5), Layout(header="児童名")]
    allergens: Annotated[list[str], Layout(header="アレルゲン")]


class AllergyReport(Report[AllergyRow]):
    page = A4(orientation="portrait", margin=mm(15))
    body = Table()  # bind はジェネリクスから推論される


def test_render_writes_dict_rows_to_xlsx(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    AllergyReport.render(
        [
            {"child_name": "山田", "allergens": ["卵", "乳"]},
            {"child_name": "佐藤", "allergens": ["小麦"]},
        ],
        str(path),
    )

    ws = load_workbook(str(path)).active
    assert ws.cell(row=1, column=1).value == "児童名"
    assert ws.cell(row=1, column=2).value == "アレルゲン"
    assert ws.cell(row=2, column=1).value == "山田"
    assert ws.cell(row=2, column=2).value == "卵、乳"  # list は join で 1 セルへ
    assert ws.cell(row=3, column=1).value == "佐藤"


def test_a_full_width_table_fits_the_page_at_the_printed_column_width(tmp_path) -> None:
    """印刷時の列幅(1 単位 = 5.575pt)で足しても、合計が印字可能幅を超えないこと。

    画面の 5.25pt で換算すると約 6% はみ出し、右端の列が別のページへ押し出される。
    """

    class Row(BaseModel):
        a: Annotated[str, Layout(header="a", width=Auto())]
        b: Annotated[str, Layout(header="b", width=Fill)]

    class WideReport(Report[Row]):
        page = A4(margin=mm(15))
        body = Table()

    path = tmp_path / "report.xlsx"
    WideReport.render([{"a": "あいう", "b": "x"}], path)
    columns = load_workbook(path).active.column_dimensions
    printed_pt = sum(columns[name].width for name in "AB") * 11 * 1038 / 2048
    assert printed_pt == pytest.approx(mm(210 - 15 * 2).to_pt())


def test_render_accepts_sequence_rows_in_field_declaration_order(tmp_path) -> None:
    # duckdb.fetchall() 由来のタプル列を想定(フィールド宣言順で位置マップ)。
    path = tmp_path / "report.xlsx"
    AllergyReport.render([("山田", ["卵", "乳"])], str(path))

    ws = load_workbook(str(path)).active
    assert ws.cell(row=2, column=1).value == "山田"
    assert ws.cell(row=2, column=2).value == "卵、乳"


def test_render_validates_rows_with_pydantic(tmp_path) -> None:
    # max_length=5 のデータ制約違反は書き出し前に ValidationError で止まる。
    with pytest.raises(ValidationError):
        AllergyReport.render(
            [{"child_name": "あいうえおかき", "allergens": []}],
            str(tmp_path / "report.xlsx"),
        )


def test_sequence_row_with_wrong_arity_is_rejected(tmp_path) -> None:
    with pytest.raises(ValueError, match="フィールド数"):
        AllergyReport.render([("山田",)], str(tmp_path / "report.xlsx"))


def test_explicit_bind_is_respected(tmp_path) -> None:
    class BoundReport(Report):  # ジェネリクスを書かず bind で明示するスタイル
        page = A4(margin=mm(15))
        body = Table(bind=AllergyRow)

    path = tmp_path / "report.xlsx"
    BoundReport.render([{"child_name": "山田", "allergens": []}], str(path))

    ws = load_workbook(str(path)).active
    assert ws.cell(row=2, column=1).value == "山田"


def test_render_without_bind_or_generic_raises_layout_error(tmp_path) -> None:
    class UnboundReport(Report):
        page = A4(margin=mm(15))
        body = Table()

    with pytest.raises(LayoutError):
        UnboundReport.render([], str(tmp_path / "report.xlsx"))


# --- 見切れ警告の扱い(strict) --------------------------------------------


class TightRow(BaseModel):
    label: Annotated[
        str,
        Layout(header="ラベル", width=Auto(min=mm(20)), overflow=Shrink(min_pt=8)),
    ]


class TightReport(Report[TightRow]):
    page = A4(orientation="portrait", margin=mm(15))
    body = Table()


CLIPPED = [{"label": "あ" * 30}]


def test_strict_render_refuses_to_write_a_clipped_report(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    with pytest.raises(LayoutError, match="strict=False"):
        TightReport.render(CLIPPED, str(path))
    # 見切れた帳票は書き出さない。
    assert not path.exists()


def test_non_strict_render_warns_and_still_writes(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    with pytest.warns(SchemaxlWarning, match="収まらない"):
        TightReport.render(CLIPPED, str(path), strict=False)
    assert path.exists()


def test_render_does_not_warn_when_everything_fits(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    with warnings.catch_warnings():
        warnings.simplefilter("error", SchemaxlWarning)
        AllergyReport.render([{"child_name": "山田", "allergens": ["卵"]}], str(path))
    assert path.exists()


# --- 拡張点(plan / measure / backend / sheet_name) -------------------------


class RecordingBackend:
    """受け取った plan と path を記録するだけの Backend。ファイルは書かない。"""

    def __init__(self) -> None:
        self.calls: list[tuple[PlacementPlan, object]] = []

    def write(self, plan: PlacementPlan, path: object) -> None:
        self.calls.append((plan, path))


def test_plan_returns_the_placement_plan_without_writing() -> None:
    plan = AllergyReport.plan([{"child_name": "山田", "allergens": ["卵", "乳"]}])
    assert isinstance(plan, PlacementPlan)
    values = {(c.row, c.col): c.value for c in plan.cells}
    assert values[(2, 1)] == "山田"
    assert values[(2, 2)] == "卵、乳"


def test_plan_keeps_warnings_instead_of_raising() -> None:
    # strict の判定は render の責務。plan は警告を載せて返すだけ。
    plan = TightReport.plan(CLIPPED)
    assert [w.kind for w in plan.warnings] == ["overflow"]


def test_render_hands_the_plan_to_the_given_backend(tmp_path) -> None:
    backend = RecordingBackend()
    path = tmp_path / "report.xlsx"
    AllergyReport.render([{"child_name": "山田", "allergens": []}], path, backend=backend)

    assert len(backend.calls) == 1
    plan, received_path = backend.calls[0]
    assert received_path == path
    assert plan == AllergyReport.plan([{"child_name": "山田", "allergens": []}])
    # 既定の openpyxl バックエンドは使われていない。
    assert not path.exists()


def test_strict_render_does_not_call_the_backend_on_warnings(tmp_path) -> None:
    backend = RecordingBackend()
    with pytest.raises(LayoutError):
        TightReport.render(CLIPPED, tmp_path / "report.xlsx", backend=backend)
    assert backend.calls == []


def test_injected_measure_drives_column_widths() -> None:
    rows = [{"child_name": "山田", "allergens": ["卵"]}]

    def wide(text: str, font_pt: float) -> float:
        return len(text) * font_pt * 3  # 既定の計測より 3 倍以上広く見積もる

    default_plan = AllergyReport.plan(rows)
    wide_plan = AllergyReport.plan(rows, measure=wide)
    assert wide_plan.column_widths[1] > default_plan.column_widths[1]


def test_sheet_name_is_carried_by_the_plan_and_written(tmp_path) -> None:
    rows = [{"child_name": "山田", "allergens": []}]
    assert AllergyReport.plan(rows, sheet_name="3年生").sheet_name == "3年生"

    path = tmp_path / "report.xlsx"
    AllergyReport.render(rows, path, sheet_name="3年生")
    assert load_workbook(str(path)).active.title == "3年生"


def test_render_accepts_pathlike(tmp_path) -> None:
    path = tmp_path / "report.xlsx"  # pathlib.Path のまま渡す
    AllergyReport.render([{"child_name": "山田", "allergens": []}], path)
    assert path.exists()


# --- セル値の型(数値を文字列にしない) --------------------------------------


class OrderRow(BaseModel):
    item: Annotated[str, Layout(header="品目")]
    qty: Annotated[int, Layout(header="数量", number_format="#,##0")]


class OrderReport(Report[OrderRow]):
    page = A4(margin=mm(15))
    body = Table()


def test_render_writes_numbers_as_numbers(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    OrderReport.render([{"item": "牛乳", "qty": 12}, ("卵", 1500)], path)

    ws = load_workbook(str(path)).active
    assert ws.cell(row=2, column=2).value == 12  # "12" ではない
    assert ws.cell(row=3, column=2).value == 1500
    assert ws.cell(row=3, column=2).number_format == "#,##0"


# --- Truncate の切り詰めは strict でも止めない(宣言どおりの結果) ------------


class NoteRow(BaseModel):
    note: Annotated[str, Layout(header="備考", width=Auto(max=mm(20)), overflow=Truncate())]


class NoteReport(Report[NoteRow]):
    page = A4(margin=mm(15))
    body = Table()


def test_truncation_is_reported_but_does_not_block_a_strict_render(tmp_path) -> None:
    path = tmp_path / "report.xlsx"
    with pytest.warns(SchemaxlWarning, match="切り詰めた"):
        NoteReport.render([{"note": "あ" * 30}], str(path))  # strict=True(既定)

    ws = load_workbook(str(path)).active
    assert ws.cell(row=2, column=1).value.endswith("…")


def test_narrow_margins_are_reported_but_do_not_block_a_strict_render(tmp_path) -> None:
    class NoMargin(Report[AllergyRow]):
        page = A4()
        body = Table()

    path = tmp_path / "report.xlsx"
    with pytest.warns(SchemaxlWarning, match="余白"):
        NoMargin.render([("山田", ["卵"])], str(path))  # strict=True(既定)
    assert path.exists()


def test_overflow_still_blocks_a_strict_render_alongside_truncation(tmp_path) -> None:
    # 切り詰めは許しても、意図しない見切れ(Shrink の下限割れ)は従来どおり止める。
    class MixedRow(BaseModel):
        note: Annotated[str, Layout(header="備考", width=Auto(max=mm(20)), overflow=Truncate())]
        label: Annotated[
            str, Layout(header="ラベル", width=Auto(min=mm(20)), overflow=Shrink(min_pt=8))
        ]

    class MixedReport(Report[MixedRow]):
        page = A4(margin=mm(15))
        body = Table()

    path = tmp_path / "report.xlsx"
    with pytest.raises(LayoutError, match="収まらない"):
        MixedReport.render([{"note": "あ" * 30, "label": "あ" * 30}], str(path))
    assert not path.exists()


# --- 警告・例外の文面にセルの値を載せない ----------------------------------

SECRET = "小麦アレルギーあり重症"


def _secret_report(layout: Layout, kind: type = str) -> type[Report]:
    model = create_model("Row", note=(Annotated[kind, layout], ...))

    class One(Report[model]):  # type: ignore[valid-type]
        page = A4(margin=mm(15))
        body = Table()

    return One


@pytest.mark.parametrize(
    ("overflow", "kind", "value"),
    [
        (Shrink(min_pt=10), str, SECRET),
        (Truncate(), str, SECRET),
        (Truncate(marker="（以下省略）"), str, SECRET),  # marker さえ入らない
        (Wrap(), int, 123456789),
    ],
)
def test_diagnostics_locate_the_cell_without_revealing_its_value(
    tmp_path, overflow, kind, value
) -> None:
    # 例外や警告はログに残りやすい。帳票の個人情報をそこへ漏らさない。
    report = _secret_report(Layout(header="備", width=Auto(max=mm(10)), overflow=overflow), kind)
    rows = [{"note": value}]
    with pytest.warns(SchemaxlWarning) as caught:
        report.render(rows, tmp_path / "out.xlsx", strict=False)

    messages = [str(w.message) for w in caught] + [w.message for w in report.plan(rows).warnings]
    assert not any(str(value)[:3] in message for message in messages)
    for warning in caught:
        text = str(warning.message)
        assert "行 2 / 列 1(note)" in text  # 値の代わりに場所と超過量で特定できる
        assert "pt 超過" in text


def test_layout_error_does_not_reveal_the_cell_value(tmp_path) -> None:
    report = _secret_report(Layout(header="備", width=Auto(max=mm(10)), overflow=Shrink(min_pt=10)))
    with pytest.raises(LayoutError) as exc:
        report.render([{"note": SECRET}], tmp_path / "out.xlsx")
    assert SECRET[:3] not in str(exc.value)
    assert "行 2 / 列 1(note)" in str(exc.value)


def test_formula_like_input_is_rendered_as_text_in_header_and_body(tmp_path) -> None:
    class Row(BaseModel):
        note: Annotated[str, Layout(header="=1+1", width=Auto())]
        amount: Annotated[int, Layout(header="金額", width=Auto())]

    class FormulaReport(Report[Row]):
        page = A4(margin=mm(15))
        body = Table()

    path = tmp_path / "report.xlsx"
    FormulaReport.render([{"note": "=2+2", "amount": 5}], path)
    ws = load_workbook(path).active
    assert [(c.value, c.data_type) for c in (ws["A1"], ws["A2"], ws["B2"])] == [
        ("=1+1", "s"),
        ("=2+2", "s"),
        (5, "n"),
    ]


def test_render_stacks_the_blocks_around_the_table(tmp_path) -> None:
    class Info(BaseModel):
        issued: Annotated[date, Layout(header="発行日")]

    class Meal(BaseModel):
        name: Annotated[str, Layout(header="児童名")]
        meals: Annotated[int, Layout(header="食数", total="sum")]

    class MealReport(Report[Meal]):
        page = A4(margin=mm(15))
        body = (
            Text("給食の一覧", bold=True),
            KeyValue(Info),
            Table(total_label="合計"),
            Text("計 {count} 名"),
        )

    path = tmp_path / "report.xlsx"
    MealReport.render([("山田", 2), ("佐藤", 3)], path, info={"issued": date(2026, 9, 11)})

    ws = load_workbook(path).active
    assert [[cell.value for cell in row] for row in ws.iter_rows(max_col=2)] == [
        ["給食の一覧", None],
        ["発行日", datetime.fromisoformat("2026-09-11T00:00:00")],
        ["児童名", "食数"],
        ["山田", 2],
        ["佐藤", 3],
        ["合計", 5],
        ["計 2 名", None],
    ]
    assert {str(merged) for merged in ws.merged_cells.ranges} == {"A1:B1", "B2:C2", "A7:B7"}
    assert ws["A1"].font.bold
    assert ws.print_title_rows == "$3:$3"  # 表題ではなく、表の見出しを繰り返す
