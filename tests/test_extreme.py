"""極端な値を流しても紙に収まることと、配置計画が意図せず変わらないことのテスト。I/O なし。

(スナップショットの読み書きを除く。xlsx は書かない。)
"""

import json
from dataclasses import asdict, replace
from datetime import date
from decimal import Decimal
from enum import Enum
from itertools import pairwise, product
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest
from examples.allergy_report import AllergyReport, AllergyRow
from pydantic import BaseModel, Field

from schemaxl import (
    A4,
    Auto,
    Fill,
    KeyValue,
    Layout,
    PlacementPlan,
    Report,
    Shrink,
    Spacer,
    Table,
    Text,
    Truncate,
    Wrap,
    check,
    mm,
)
from schemaxl.core.check import is_error
from schemaxl.core.errors import LayoutError
from schemaxl.core.units import PT_PER_COLUMN_WIDTH_UNIT
from tests.extreme import extreme_rows, extreme_values
from tests.snapshot import assert_matches, dump_plan

SNAPSHOTS = Path(__file__).parent / "snapshots"
MAX_ROW_PT = 409.0  # Excel の行の高さの上限


def _assert_fits(plan: PlacementPlan) -> None:
    """計画どおりに書けば紙に収まることを、solver とは別の計算で確かめる。"""
    page = plan.page
    assert page is not None
    width = page.width_pt - page.margin_left_pt - page.margin_right_pt
    height = page.height_pt - page.margin_top_pt - page.margin_bottom_pt
    assert sum(plan.column_widths.values()) * PT_PER_COLUMN_WIDTH_UNIT <= width + 0.01

    last_row = max(plan.row_heights)
    assert set(plan.row_heights) == set(range(1, last_row + 1))
    assert max(plan.row_heights.values()) <= MAX_ROW_PT
    repeated = sum(plan.row_heights[plan.header_first_row + n] for n in range(plan.header_rows))
    starts = [1, *(page_break.before_row for page_break in plan.page_breaks), last_row + 1]
    for n, (start, end) in enumerate(pairwise(starts)):
        assert start < end  # 空のページを作らない
        used = sum(plan.row_heights[row] for row in range(start, end))
        assert used + (repeated if n > 0 else 0.0) <= height + 0.01

    area = plan.print_area
    assert area is not None
    assert (area.first_row, area.first_col, area.last_row) == (1, 1, last_row)
    for cell in plan.cells:
        assert 1 <= cell.row <= area.last_row
        assert 1 <= cell.col <= cell.col + cell.col_span - 1 <= area.last_col


class Kind(Enum):
    A = "あ"
    B = "とても長い選択肢の名前"


# 150 文字は、30mm の列で「隙間なく並べると収まるが、語の切れ目しだいで収まらない」長さ。
@pytest.mark.parametrize("max_length", [1, 5, 30, 150, 200])
@pytest.mark.parametrize("width", [Auto(), Auto(min=mm(30)), Auto(max=mm(30)), Fill], ids=repr)
def test_a_report_that_passes_the_check_fits_with_extreme_values(
    max_length: int, width: Any
) -> None:
    passed = 0
    overflows = (None, Wrap(), Shrink(min_pt=6), Truncate())
    for overflow, repeat_header, blocks in product(overflows, (True, False), (True, False)):
        table = Table(repeat_header=repeat_header)

        class Row(BaseModel):
            text: Annotated[
                str,
                Field(max_length=max_length),
                Layout(header="自由記述", width=width, overflow=overflow),
            ]
            day: Annotated[date | None, Layout(header="日付")]
            kind: Annotated[Kind, Layout(header="区分", overflow=Wrap())]

        class RowReport(Report[Row]):
            page = A4(margin=mm(15))
            body = (Text("表題", font_pt=40), table, Text("計 {count} 件")) if blocks else table

        if any(is_error(finding) for finding in check(RowReport)):
            continue
        passed += 1
        plan = RowReport.plan(extreme_rows(Row, newlines=False) * 5)
        # check が合格なら、render(strict=True) を止める警告は出ない。
        assert [warning for warning in plan.warnings if is_error(warning)] == []
        _assert_fits(plan)
    assert passed > 0


def test_a_text_of_newlines_is_stopped_instead_of_clipped() -> None:
    # check は改行を想定しない(README に記載)。その代わり、収まらない行は書かずに止める。
    with pytest.raises(LayoutError, match="上限 409pt"):
        AllergyReport.plan(extreme_rows(AllergyRow))


# --- スナップショット ---------------------------------------------------------------


class MealInfo(BaseModel):
    issued: Annotated[date, Layout(header="発行日", number_format="yyyy/m/d")]
    target: Annotated[str, Field(max_length=60), Layout(header="対象")]


class MealRow(BaseModel):
    name: Annotated[str, Field(max_length=12), Layout(header="児童名", overflow=Wrap())]
    meals: Annotated[int, Layout(header="食数", total="sum", number_format="#,##0")]
    fee: Annotated[Decimal | None, Layout(header="金額", total="sum")]
    note: Annotated[str, Field(max_length=25), Layout(header="備考", width=Fill, overflow=Wrap())]


class MealReport(Report[MealRow]):
    page = A4(margin=mm(15), header="給食", footer="{page} / {pages}")
    body = (
        Text("給食の一覧", font_pt=16, bold=True, align="center"),
        KeyValue(MealInfo),
        Spacer(mm(5)),
        Table(repeat_header=True, total_label="合計", border="thin"),
        Text("計 {count} 名"),
    )


class TypesRow(BaseModel):
    shrink: Annotated[
        str,
        Field(max_length=20),
        Layout(header="縮小", width=Auto(max=mm(30)), overflow=Shrink(min_pt=4)),
    ]
    truncate: Annotated[
        str,
        Field(max_length=20),
        Layout(header="切り詰め", width=Auto(max=mm(20)), overflow=Truncate()),
    ]
    day: Annotated[date, Layout(header="日付", align="right")]
    number: Annotated[float, Layout(header="数値")]
    flag: Annotated[bool, Layout(header="可否")]
    choice: Annotated[Literal["あ", "い"] | None, Layout(header="選択")]
    kind: Annotated[Kind, Layout(header="区分", width=Fill, overflow=Wrap(), valign="top")]


class TypesReport(Report[TypesRow]):
    page = A4(margin=mm(15), orientation="landscape")
    body = Table()


INFO = {"issued": date(2026, 9, 11), "target": "対象" * 30}
PLANS = {
    "allergy": lambda: AllergyReport.plan(extreme_rows(AllergyRow, newlines=False)),
    "meal": lambda: MealReport.plan(extreme_rows(MealRow) * 2, info=INFO),
    "types": lambda: TypesReport.plan(extreme_rows(TypesRow)),
}


@pytest.mark.parametrize("name", PLANS)
def test_the_plan_does_not_change_unnoticed(name: str, pytestconfig: pytest.Config) -> None:
    plan = PLANS[name]()
    _assert_fits(plan)
    update = pytestconfig.getoption("--update-snapshots")
    assert_matches(SNAPSHOTS / f"{name}.json", plan, update=update)


def test_every_snapshot_belongs_to_a_test() -> None:
    assert {path.stem for path in SNAPSHOTS.iterdir()} == set(PLANS)


# --- ヘルパ自身 ---------------------------------------------------------------------


def test_extreme_values_respect_the_field() -> None:
    class Row(BaseModel):
        code: Annotated[str, Field(max_length=4, pattern="^[A-Z]+$")]
        name: Annotated[str, Field(max_length=3)]
        note: str | None
        count: Annotated[int, Field(ge=0)]

    assert extreme_values(Row, "code") == ["WWWW"]
    names = extreme_values(Row, "name")
    assert {"あああ", "WWW", "", "   ", "あ\nあ"} <= set(names)
    assert max(map(len, names)) == 3
    assert None in extreme_values(Row, "note")
    assert min(extreme_values(Row, "count")) == 0
    rows = extreme_rows(Row, newlines=False)
    assert not any("\n" in row["name"] for row in rows)
    assert {row["name"] for row in rows} == {name for name in names if "\n" not in name}


def test_a_changed_plan_is_shown_as_a_diff_of_cells(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    plan = TypesReport.plan(extreme_rows(TypesRow))
    with pytest.raises(AssertionError, match=r"plan\.json が無い"):
        assert_matches(path, plan, update=False)
    assert_matches(path, plan, update=True)
    assert_matches(path, plan, update=False)

    widths = {**plan.column_widths, 1: plan.column_widths[1] + 3}
    cells = [replace(plan.cells[0], value="変更"), *plan.cells[1:]]
    with pytest.raises(AssertionError) as raised:
        assert_matches(path, replace(plan, cells=cells, column_widths=widths), update=False)
    changed = [line for line in str(raised.value).splitlines() if line[:2] in ("- ", "+ ")]
    assert len(changed) == 4  # 変えたセルと列幅の、前と後だけ
    assert "--update-snapshots" in str(raised.value)


def test_the_dump_is_json_that_keeps_every_cell() -> None:
    plan = TypesReport.plan(extreme_rows(TypesRow))
    dumped = json.loads(dump_plan(plan))
    assert len(dumped["cells"]) == len(plan.cells)
    first = asdict(plan.cells[0])
    assert dumped["cells"][0].items() <= first.items()
