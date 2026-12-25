"""ページ設定(用紙・向き・余白・ヘッダ / フッタ)のテスト。

宣言の検査と、solver が plan へ写すところまでを I/O なしで確かめる。
"""

import json
from dataclasses import asdict
from typing import Annotated

import pytest
from pydantic import BaseModel

from schemaxl import A3, A4, B5, Fill, Layout, Letter, Margin, Page, Table, mm, pt
from schemaxl.core.errors import LayoutError
from schemaxl.core.page import parse_page_text
from schemaxl.core.solver import solve


class Row(BaseModel):
    note: Annotated[str, Layout(header="備考", width=Fill)]


def _solve(page: Page, rows: int = 1):
    return solve(page, Table(bind=Row), [{"note": "有"}] * rows)


def test_a4_is_shorthand_for_a_page() -> None:
    assert A4(orientation="landscape", margin=mm(15)) == Page(
        size=A4, orientation="landscape", margin=mm(15)
    )
    assert A4("landscape", mm(15)) == A4(orientation="landscape", margin=mm(15))
    assert Page() == A4()


@pytest.mark.parametrize(
    ("paper", "width_mm", "height_mm"),
    [(A3, 297, 420), (A4, 210, 297), (B5, 182, 257), (Letter, 215.9, 279.4)],
)
def test_the_paper_decides_the_printable_area(paper, width_mm, height_mm) -> None:
    portrait, landscape = paper(margin=mm(10)), paper("landscape", mm(10))
    width, height = mm(width_mm - 20).to_pt(), mm(height_mm - 20).to_pt()
    assert portrait.printable_size_pt() == pytest.approx((width, height))
    assert landscape.printable_size_pt() == pytest.approx((height, width))
    setup = _solve(portrait).page
    assert setup is not None
    assert (setup.paper, setup.width_pt) == (paper.name, pytest.approx(mm(width_mm).to_pt()))


def test_each_margin_is_applied_to_its_own_side() -> None:
    page = Page(margin=Margin(top=mm(30), right=mm(5), bottom=mm(10), left=mm(20)))
    assert page.printable_size_pt() == pytest.approx((mm(185).to_pt(), mm(257).to_pt()))
    setup = _solve(page).page
    assert setup is not None
    assert (
        setup.margin_top_pt,
        setup.margin_right_pt,
        setup.margin_bottom_pt,
        setup.margin_left_pt,
    ) == pytest.approx((mm(30).to_pt(), mm(5).to_pt(), mm(10).to_pt(), mm(20).to_pt()))


def test_omitted_margins_are_zero() -> None:
    assert Page(margin=Margin(left=mm(10))).printable_size_pt() == pytest.approx(
        (mm(200).to_pt(), mm(297).to_pt())
    )


def test_a_taller_page_holds_more_rows() -> None:
    first_break = [
        _solve(paper(margin=mm(15)), rows=100).page_breaks[0].before_row for paper in (B5, A4, A3)
    ]
    assert first_break == sorted(set(first_break))


def test_header_and_footer_sit_in_the_middle_of_their_margins() -> None:
    page = Page(
        margin=Margin(top=pt(45), right=mm(10), bottom=pt(35), left=mm(10)),
        header="名簿",
        footer="{page} / {pages}",
    )
    setup = _solve(page).page
    assert setup is not None
    assert (setup.header, setup.footer) == ("名簿", "{page} / {pages}")
    # 11pt の文字 1 行は 15pt。上下に同じだけ空ける。
    assert (setup.header_margin_pt, setup.footer_margin_pt) == pytest.approx((15.0, 10.0))


def test_header_and_footer_leave_a_gap_before_the_body() -> None:
    # LibreOffice が本文から取る高さ。控えないと最後の行が次のページへ出る。
    _, plain = A4(margin=mm(15)).printable_size_pt()
    _, footer = A4(margin=mm(15), footer="{page}").printable_size_pt()
    _, both = A4(margin=mm(15), header="名簿", footer="{page}").printable_size_pt()
    assert (plain - footer, plain - both) == pytest.approx((mm(1).to_pt(), mm(2).to_pt()))


def test_a_page_without_header_and_footer_keeps_zero_distances() -> None:
    setup = _solve(A4(margin=mm(15))).page
    assert setup is not None
    assert (setup.header, setup.footer) == (None, None)
    assert (setup.header_margin_pt, setup.footer_margin_pt) == (0.0, 0.0)


@pytest.mark.parametrize(
    "page",
    [
        A4(margin=mm(5), footer="{page}"),  # 余白 14.2pt に 15pt の文字は入らない
        A4(footer="{page}"),  # 余白なし
        A4(margin=mm(5), header="名簿"),
    ],
)
def test_text_that_would_overlap_the_body_is_a_layout_error(page) -> None:
    with pytest.raises(LayoutError, match="余白"):
        _solve(page)


def test_text_wider_than_the_page_is_a_layout_error_without_its_content() -> None:
    with pytest.raises(LayoutError, match="header の幅") as exc:
        _solve(A4(margin=mm(15), header="秘密" * 30))
    assert "秘密" not in str(exc.value)
    assert exc.value.overage_pt == pytest.approx(60 * 11.0 - mm(180).to_pt())


def test_page_text_is_split_into_literals_and_fields() -> None:
    assert parse_page_text("{page} / {pages} 頁") == [
        ("", "page"),
        (" / ", "pages"),
        (" 頁", None),
    ]
    assert "".join(literal for literal, _ in parse_page_text("{{社外秘}}")) == "{社外秘}"


def test_the_plan_with_page_text_is_json_serializable() -> None:
    plan = _solve(A4(margin=mm(15), footer="{page} / {pages}"))
    assert json.loads(json.dumps(asdict(plan)))["page"]["footer"] == "{page} / {pages}"


@pytest.mark.parametrize(
    ("declare", "error", "message"),
    [
        (lambda: Page(size="A4"), TypeError, "size"),
        (lambda: A4(orientation="vertical"), ValueError, "orientation"),
        (lambda: A4(margin=15), TypeError, "margin"),
        (lambda: Margin(top=15), TypeError, "top"),
        (lambda: A4(margin=mm(105)), ValueError, "余白"),
        (lambda: Page(margin=Margin(top=mm(200), bottom=mm(100))), ValueError, "余白"),
        (lambda: A4(footer=1), TypeError, "footer"),
        (lambda: A4(header="1 行目\n2 行目"), ValueError, "header: 改行"),
        (lambda: A4(footer="{date}"), ValueError, "footer"),
        (lambda: A4(footer="{}"), ValueError, "footer"),
        (lambda: A4(footer="{page:03}"), ValueError, "footer"),
        (lambda: A4(footer="{page!r}"), ValueError, "footer"),
        (lambda: A4(header="{page"), ValueError, "header"),
        (lambda: A4(header="社外\x0b秘"), ValueError, r"U\+000B"),
    ],
)
def test_invalid_pages_are_rejected_when_declared(declare, error, message) -> None:
    with pytest.raises(error, match=message):
        declare()
