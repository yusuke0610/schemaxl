"""書式の宣言(配置・太字・背景色・罫線・フォント名)のテスト。

宣言の検査と、solver が書式を plan へ写すところまでを I/O なしで確かめる。
xlsx への反映は tests/test_openpyxl_backend.py が受け持つ。
"""

import json
from dataclasses import asdict
from typing import Annotated

import pytest
from pydantic import BaseModel

from schemaxl.core.model import Layout, Table
from schemaxl.core.page import A4
from schemaxl.core.solver import solve
from schemaxl.core.style import HeaderStyle
from schemaxl.core.units import mm

PAGE = A4(margin=mm(15))


class OrderRow(BaseModel):
    item: Annotated[str, Layout(header="品名")]
    amount: Annotated[int, Layout(header="金額", align="right", valign="center", bold=True)]


ROWS = [OrderRow(item="卵", amount=1200), OrderRow(item="乳", amount=300)]


def _cells(table: Table, row: int):
    return [cell for cell in solve(PAGE, table, ROWS).cells if cell.row == row]


def test_nothing_is_styled_unless_declared() -> None:
    header, _ = _cells(Table(bind=OrderRow), 1)
    data, _ = _cells(Table(bind=OrderRow), 2)
    for cell in (header, data):
        assert (cell.align, cell.valign, cell.bold) == (None, "top", False)
        assert (cell.background, cell.border) == (None, None)


def test_column_style_applies_to_its_data_cells_only() -> None:
    for row in (2, 3):
        item, amount = _cells(Table(bind=OrderRow), row)
        assert (amount.align, amount.valign, amount.bold) == ("right", "center", True)
        assert (item.align, item.valign, item.bold) == (None, "top", False)


def test_header_follows_the_column_position_but_not_its_weight() -> None:
    _, amount = _cells(Table(bind=OrderRow), 1)
    assert (amount.align, amount.valign, amount.bold) == ("right", "center", False)


def test_header_style_applies_to_every_header_and_no_data_cell() -> None:
    style = HeaderStyle(align="center", valign="bottom", bold=True, background="#DDEBF7")
    table = Table(bind=OrderRow, header_style=style)
    for cell in _cells(table, 1):
        assert (cell.align, cell.valign, cell.bold) == ("center", "bottom", True)
        assert cell.background == "#DDEBF7"
    assert all(cell.background is None for cell in _cells(table, 2))


def test_border_surrounds_headers_data_and_empty_cells() -> None:
    class Row(BaseModel):
        note: Annotated[str | None, Layout(header="備考")] = None

    plan = solve(PAGE, Table(bind=Row, border="thin"), [Row(), Row(note="有")])
    assert [cell.border for cell in plan.cells] == ["thin"] * 3


def test_font_applies_to_headers_and_data() -> None:
    plan = solve(PAGE, Table(bind=OrderRow, font="游ゴシック"), ROWS)
    assert {cell.font_name for cell in plan.cells} == {"游ゴシック"}
    assert {cell.font_name for cell in solve(PAGE, Table(bind=OrderRow), ROWS).cells} == {None}


def test_style_does_not_change_the_layout() -> None:
    plain = solve(PAGE, Table(bind=OrderRow), ROWS)
    styled = solve(
        PAGE, Table(bind=OrderRow, border="medium", header_style=HeaderStyle(bold=True)), ROWS
    )
    assert styled.column_widths == plain.column_widths
    assert styled.row_heights == plain.row_heights


def test_styled_plan_is_json_serializable() -> None:
    table = Table(bind=OrderRow, border="thin", header_style=HeaderStyle(background="#ddebf7"))
    restored = json.loads(json.dumps(asdict(solve(PAGE, table, ROWS))))
    assert restored["cells"][0]["background"] == "#ddebf7"
    assert restored["cells"][0]["border"] == "thin"


@pytest.mark.parametrize(
    ("declare", "message"),
    [
        (lambda: Layout(header="名", align="middle"), "align"),
        (lambda: Layout(header="名", valign="middle"), "valign"),
        (lambda: HeaderStyle(align="justify"), "align"),
        (lambda: HeaderStyle(background="blue"), "#RRGGBB"),
        (lambda: HeaderStyle(background="#DDEBF7\n"), "#RRGGBB"),
        (lambda: HeaderStyle(background=0xDDEBF7), "#RRGGBB"),
        (lambda: Table(border="dotted"), "border"),
        (lambda: Table(font=""), "font"),
        (lambda: Table(line_height=0.9), "line_height"),
        (lambda: Table(line_height=float("inf")), "line_height"),
        (lambda: Table(line_height=float("nan")), "line_height"),
        (lambda: Table(line_height=10**400), "line_height"),
        (lambda: Table(font="あ" * 32), "font"),
        (lambda: Table(font="游\x0bゴシック"), "font"),
    ],
)
def test_unknown_styles_are_rejected_when_declared(declare, message) -> None:
    with pytest.raises(ValueError, match=message):
        declare()


@pytest.mark.parametrize(
    ("declare", "message"),
    [
        (lambda: HeaderStyle(bold="false"), "bold"),
        (lambda: Layout(header="名", bold=1), "bold"),
        (lambda: Table(header_style={"bold": True}), "header_style"),
        (lambda: Table(font=11), "font"),
        (lambda: Table(line_height="1.7"), "line_height"),
        (lambda: Table(line_height=True), "line_height"),
    ],
)
def test_styles_of_the_wrong_type_are_rejected_when_declared(declare, message) -> None:
    with pytest.raises(TypeError, match=message):
        declare()


@pytest.mark.parametrize(
    ("name", "value", "error"),
    [
        ("header_style", {"bold": True}, TypeError),
        ("border", "dotted", ValueError),
        ("font", "", ValueError),
        ("line_height", 0, ValueError),
    ],
)
def test_styles_changed_after_construction_are_checked_by_the_solver(name, value, error) -> None:
    table = Table(bind=OrderRow)
    setattr(table, name, value)
    with pytest.raises(error, match=name):
        solve(PAGE, table, ROWS)
