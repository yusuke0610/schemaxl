"""極端な値を流しても紙に収まることと、配置計画が意図せず変わらないことのテスト。I/O なし。

(スナップショットの読み書きを除く。xlsx は書かない。)
"""

import re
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
from schemaxl.core.overflow import default_measure
from schemaxl.core.units import column_to_content_width
from schemaxl.testing import PlanSnapshot, extreme_rows

SNAPSHOTS = Path(__file__).parent / "snapshots" / "test_extreme"
MAX_ROW_PT = 409.0  # Excel の行の高さの上限


def _fewest_lines(text: str, width_pt: float, font_pt: float) -> int:
    """`text` を幅 `width_pt` に折り返すのに、最低限要る行数。

    空白を除き、どの文字の間でも折れるとして数える。語の途中で折らないぶん、実際の行数は
    これより多くなりうる(区切りの無い文字列では一致する)。
    """
    lines = 0
    for paragraph in text.split("\n"):
        lines += 1
        used = 0.0
        for char in paragraph.replace(" ", ""):
            char_pt = default_measure(char, font_pt)
            if used > 0.0 and used + char_pt > width_pt + 0.01:
                lines += 1
                used = 0.0
            used += char_pt
    return lines


def _assert_fits(plan: PlacementPlan, line_height: float = Table().line_height) -> None:
    """計画どおりに書けば紙に収まることを、solver とは別の計算で確かめる。"""
    page = plan.page
    assert page is not None
    width = page.width_pt - page.margin_left_pt - page.margin_right_pt
    height = page.height_pt - page.margin_top_pt - page.margin_bottom_pt
    # 余白に置くヘッダ / フッタと本文の間は、それぞれ 1mm 空ける。
    height -= sum(mm(1).to_pt() for text in (page.header, page.footer) if text)
    assert sum(plan.column_widths.values()) <= width + 0.01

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
        lines = 1
        if cell.wrap and isinstance(cell.value, str):
            covered = range(cell.col, cell.col + cell.col_span)
            widths = [plan.column_widths[col] for col in covered]
            width_pt = column_to_content_width(*widths)
            lines = _fewest_lines(cell.value, width_pt, cell.font_pt)
            # 計画に載せた行は、行の高さを決めた行数と同じで、文字を落とさない。
            drawn = cell.lines if cell.lines is not None else (cell.value,)
            assert lines <= len(drawn)
            assert len(drawn) * cell.font_pt * line_height <= plan.row_heights[cell.row] + 0.01
            assert re.sub(r"\s", "", "".join(drawn)) == re.sub(r"\s", "", cell.value)
        assert lines * cell.font_pt * line_height <= plan.row_heights[cell.row] + 0.01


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
            # 余白 13mm は、ヘッダ / フッタとの空きを数え忘れると 1 行多く入ってしまう高さになる。
            page = A4(margin=mm(13), header="帳票", footer="{page} / {pages}")
            body = (Text("表題", font_pt=40), table, Text("計 {count} 件")) if blocks else table

        if any(is_error(finding) for finding in check(RowReport)):
            continue
        passed += 1
        plan = RowReport.plan(extreme_rows(Row) * 5)
        # check が合格なら、render(strict=True) を止める警告は出ない。
        assert [warning for warning in plan.warnings if is_error(warning)] == []
        _assert_fits(plan)
        for cell in plan.cells:
            if not cell.wrap and cell.col_span == 1 and isinstance(cell.value, str):
                width_pt = column_to_content_width(plan.column_widths[cell.col])
                assert default_measure(cell.value, cell.font_pt) <= width_pt + 0.01
    assert passed > 0


def test_a_text_of_newlines_is_stopped_instead_of_clipped() -> None:
    # check は改行を想定しない(README に記載)。その代わり、収まらない行は書かずに止める。
    with pytest.raises(LayoutError, match="上限 409pt"):
        AllergyReport.plan(extreme_rows(AllergyRow, newlines=True))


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
    "allergy": lambda: AllergyReport.plan(extreme_rows(AllergyRow)),
    "meal": lambda: MealReport.plan(extreme_rows(MealRow, newlines=True) * 2, info=INFO),
    "types": lambda: TypesReport.plan(extreme_rows(TypesRow, newlines=True)),
}


@pytest.mark.parametrize("name", PLANS)
def test_the_plan_does_not_change_unnoticed(name: str, plan_snapshot: PlanSnapshot) -> None:
    plan = PLANS[name]()
    _assert_fits(plan)
    plan_snapshot(plan, name)


def test_every_snapshot_belongs_to_a_test() -> None:
    assert {path.stem for path in SNAPSHOTS.iterdir()} == set(PLANS)
