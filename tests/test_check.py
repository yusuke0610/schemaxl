"""静的検証(`schemaxl.check`)のテスト。

check はデータを使わず、宣言から合成した最悪ケースの行を solver に通すだけの純粋関数。
openpyxl / ファイル I/O なしで検証できる。
"""

from datetime import date, datetime
from enum import Enum
from itertools import product
from typing import Annotated, Literal
from uuid import UUID

import pytest
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, create_model

from schemaxl import A4, Auto, Fill, Layout, Report, Shrink, Table, Truncate, Wrap, check, mm
from schemaxl.core.check import _FreeText, _most_lines, is_error
from schemaxl.core.errors import LayoutError
from schemaxl.core.model import Column
from schemaxl.core.overflow import default_measure, fit
from schemaxl.core.units import pt

PAGE = A4(orientation="portrait", margin=mm(15))


def kinds(report) -> list[str]:
    return [finding.kind for finding in check(report)]


def test_a_report_that_always_fits_has_no_findings() -> None:
    class Row(BaseModel):
        name: Annotated[
            str, Field(max_length=10), Layout(header="名", width=Auto(min=mm(40)), overflow=Wrap())
        ]
        note: Annotated[
            str, Field(max_length=100), Layout(header="備考", width=Fill, overflow=Wrap())
        ]

    class Ok(Report[Row]):
        page = PAGE
        body = Table()

    assert check(Ok) == []


def test_a_fill_column_without_overflow_is_an_error_when_max_length_does_not_fit() -> None:
    def findings(max_length: int):
        class Row(BaseModel):
            note: Annotated[str, Field(max_length=max_length), Layout(header="備考", width=Fill)]

        class Plain(Report[Row]):
            page = PAGE
            body = Table()

        return check(Plain)

    assert findings(40) == []
    [finding] = findings(50)  # 印字幅 180mm に入る全角は 46 文字
    assert (finding.kind, finding.field_name, finding.col) == ("overflow", "note", 1)


def test_narrow_margins_are_a_warning_even_when_the_layout_cannot_be_solved() -> None:
    class Row(BaseModel):
        name: Annotated[str, Field(max_length=10), Layout(header="名", width=Fill, overflow=Wrap())]

    class TooWide(BaseModel):
        name: Annotated[str, Field(max_length=100), Layout(header="名")]

    class NoMargin(Report[Row]):
        page = A4()
        body = Table()

    class Unsolvable(Report[TooWide]):
        page = A4()
        body = Table()

    [finding] = check(NoMargin)
    assert finding.kind == "narrow_margin"
    assert not finding.message.startswith("最悪ケース")  # 行データによらない
    assert not is_error(finding)
    assert kinds(Unsolvable) == ["narrow_margin", "layout_error"]


def test_shrink_that_cannot_fit_max_length_is_an_error() -> None:
    # 全角 30 文字は min_pt=8 まで縮めても 20mm に収まらない(データ不要で確定する)。
    class Row(BaseModel):
        name: Annotated[
            str,
            Field(max_length=30),
            Layout(header="名", width=Auto(max=mm(20)), overflow=Shrink(min_pt=8)),
        ]

    class Tight(Report[Row]):
        page = PAGE
        body = Table()

    [finding] = check(Tight)
    assert (finding.kind, finding.field_name, finding.col) == ("overflow", "name", 1)
    assert finding.row is None  # 最悪ケースの行はデータではない
    assert finding.overage_pt is not None and finding.overage_pt > 0
    assert is_error(finding)


def test_the_same_shrink_passes_when_max_length_fits() -> None:
    class Row(BaseModel):
        name: Annotated[
            str,
            Field(max_length=5),
            Layout(header="名", width=Auto(max=mm(20)), overflow=Shrink(min_pt=8)),
        ]

    class Fits(Report[Row]):
        page = PAGE
        body = Table()

    assert check(Fits) == []


def test_wrap_taller_than_a_page_is_a_layout_error() -> None:
    # 5mm 幅に全角 3000 文字を折り返すと、1 行でページ印字可能高を超える。
    class Row(BaseModel):
        body: Annotated[
            str,
            Field(max_length=3000),
            Layout(header="本文", width=Auto(max=mm(5)), overflow=Wrap()),
        ]

    class TooTall(Report[Row]):
        page = PAGE
        body = Table()

    [finding] = check(TooTall)
    assert finding.kind == "layout_error"
    assert "ページ印字可能高" in finding.message
    assert is_error(finding)


def test_a_row_taller_than_excel_allows_is_found_before_rendering() -> None:
    class Row(BaseModel):
        # 1 行に 2 文字ずつで 30 行(450pt)。ページには収まるが、Excel の上限は 409pt。
        a: Annotated[
            str, Field(max_length=60), Layout(header="名", width=Auto(max=mm(10)), overflow=Wrap())
        ]

    class R(Report[Row]):
        page = PAGE
        body = Table()

    finding = check(R)[0]
    assert finding.kind == "layout_error"
    assert "折り返した行の高さ 450.0pt が Excel の行の高さの上限 409pt" in finding.message


def test_auto_minimums_wider_than_the_page_are_a_layout_error() -> None:
    class Row(BaseModel):
        a: Annotated[str, Field(max_length=1), Layout(header="A", width=Auto(min=mm(100)))]
        b: Annotated[str, Field(max_length=1), Layout(header="B", width=Auto(min=mm(100)))]

    class TooWide(Report[Row]):
        page = PAGE
        body = Table()

    assert kinds(TooWide) == ["layout_error"]


def test_fill_without_room_is_a_layout_error() -> None:
    class Row(BaseModel):
        a: Annotated[str, Field(max_length=1), Layout(header="A", width=Auto(min=mm(180)))]
        b: Annotated[str, Field(max_length=1), Layout(header="B", width=Fill(min=mm(20)))]

    class NoRoom(Report[Row]):
        page = PAGE
        body = Table()

    assert kinds(NoRoom) == ["layout_error"]


def test_truncation_is_a_warning_not_an_error() -> None:
    class Row(BaseModel):
        note: Annotated[
            str,
            Field(max_length=50),
            Layout(header="備考", width=Auto(max=mm(20)), overflow=Truncate()),
        ]

    class Truncating(Report[Row]):
        page = PAGE
        body = Table()

    [finding] = check(Truncating)
    assert finding.kind == "truncated"
    assert not is_error(finding)


def test_unbounded_text_and_lists_cannot_be_verified() -> None:
    class Row(BaseModel):
        name: Annotated[str, Layout(header="名", width=Fill, overflow=Wrap())]
        maybe: Annotated[str | None, Layout(header="任意", width=Fill, overflow=Wrap())] = None
        tags: Annotated[list[str], Layout(header="タグ", width=Fill, overflow=Wrap())]

    class Unbounded(Report[Row]):
        page = PAGE
        body = Table()

    findings = check(Unbounded)
    assert [(f.kind, f.field_name) for f in findings] == [
        ("unbounded", "name"),
        ("unbounded", "maybe"),
        ("unbounded", "tags"),
    ]
    assert not any(is_error(f) for f in findings)


def test_optional_text_with_max_length_is_verified() -> None:
    class Row(BaseModel):
        name: Annotated[
            str | None,
            Field(max_length=30),
            Layout(header="名", width=Auto(max=mm(20)), overflow=Shrink(min_pt=8)),
        ] = None

    class Tight(Report[Row]):
        page = PAGE
        body = Table()

    assert kinds(Tight) == ["overflow"]


def test_fields_without_layout_are_reported() -> None:
    class Row(BaseModel):
        name: Annotated[str, Field(max_length=5), Layout(header="名")]
        internal_id: int

    class Partial(Report[Row]):
        page = PAGE
        body = Table()

    [finding] = check(Partial)
    assert (finding.kind, finding.field_name) == ("no_layout", "internal_id")
    assert not is_error(finding)


def test_non_text_columns_are_not_worst_cased() -> None:
    class Row(BaseModel):
        qty: Annotated[int, Layout(header="数量", width=Auto(max=mm(8)), overflow=Wrap())]

    class Numbers(Report[Row]):
        page = PAGE
        body = Table()

    assert check(Numbers) == []


def test_the_injected_measure_decides_the_worst_case() -> None:
    # 既定の計測器では収まる宣言でも、文字を 3 倍広く測る計測器では収まらない。
    class Row(BaseModel):
        name: Annotated[
            str,
            Field(max_length=5),
            Layout(header="名", width=Auto(max=mm(20)), overflow=Shrink(min_pt=8)),
        ]

    class Fits(Report[Row]):
        page = PAGE
        body = Table()

    def wide(text: str, font_pt: float) -> float:
        return len(text) * font_pt * 3

    assert check(Fits) == []
    assert [f.kind for f in check(Fits, measure=wide)] == ["overflow"]


# --- 文字列以外の最悪ケース ------------------------------------------------


def _report(annotation) -> type[Report]:
    """1 列だけの帳票を作る。"""
    model = create_model("Row", value=(annotation, ...))

    class One(Report[model]):  # type: ignore[valid-type]
        page = PAGE
        body = Table()

    return One


def test_date_columns_take_up_their_displayed_width() -> None:
    # 日付列の幅を数えないと、check は通るのに render が LayoutError になる。
    class Row(BaseModel):
        day: Annotated[date, Layout(header="日", width=Auto())]
        name: Annotated[str, Field(max_length=44), Layout(header="名", width=Auto())]

    class DateAndText(Report[Row]):
        page = PAGE
        body = Table()

    with pytest.raises(LayoutError):
        DateAndText.plan([{"day": date(2026, 1, 1), "name": "あ" * 44}])
    assert kinds(DateAndText) == ["layout_error"]


@pytest.mark.parametrize("kind", [date, datetime, date | None])
def test_a_date_that_cannot_fit_is_an_error(kind) -> None:
    layout = Layout(header="日", width=Auto(max=mm(10)), overflow=Wrap())
    assert kinds(_report(Annotated[kind, layout])) == ["overflow"]


def test_number_format_on_a_date_column_is_a_layout_error_not_a_crash() -> None:
    [finding] = check(_report(Annotated[date, Layout(header="日", number_format="#,##0")]))
    assert (finding.kind, finding.col) == ("layout_error", 1)
    assert "数値書式" in finding.message


class Size(Enum):
    S = "S"
    LONG = "とても長い選択肢の名前"


@pytest.mark.parametrize("kind", [Literal["S", "とても長い選択肢の名前"], Size])
def test_the_widest_choice_is_the_worst_case(kind) -> None:
    layout = Layout(header="選", width=Auto(max=mm(10)), overflow=Shrink(min_pt=8))
    assert kinds(_report(Annotated[kind, layout])) == ["overflow"]


def test_max_length_inside_optional_is_found() -> None:
    layout = Layout(header="名", width=Auto(max=mm(20)), overflow=Shrink(min_pt=8))
    long = Annotated[Annotated[str, Field(max_length=30)] | None, layout]
    short = Annotated[Annotated[str, Field(max_length=5)] | None, layout]
    assert kinds(_report(long)) == ["overflow"]
    assert kinds(_report(short)) == []


@pytest.mark.parametrize("kind", [UUID, str | int, list])
def test_types_without_a_known_bound_are_reported(kind) -> None:
    # 検証していない列を「問題なし」に見せない。
    assert kinds(_report(Annotated[kind, Layout(header="値")])) == ["unbounded"]


# --- 「最悪」を 1 つに決めつけない -----------------------------------------


def test_word_breaks_can_need_more_lines_than_solid_text() -> None:
    # 隙間なく並べた 400 文字は 1 ページに収まるが、空白を含む文章は収まらないことがある。
    report = _report(
        Annotated[
            str,
            Field(max_length=400),
            Layout(header="本文", width=Auto(max=pt(110)), overflow=Wrap()),
        ]
    )
    with pytest.raises(LayoutError):
        report.plan([{"value": ("あ" * 6 + " ") * 57}])
    assert kinds(report) == ["layout_error"]


@pytest.mark.parametrize("half_chars", range(2, 13))
def test_the_line_count_bound_is_exact(half_chars: int) -> None:
    # 全角と空白のあらゆる並びを試し、候補が本当に最大の行数を出すことを確かめる。
    column = Column(0, "a", "a", Auto(), Wrap(), None)
    width = half_chars * 5.5

    def lines(text: str) -> int:
        return fit(text, width, Wrap()).line_count

    for length in range(1, 11):
        solid = "あ" * length
        free = _FreeText("あ", length, solid, str)
        candidates = [solid, *_most_lines(column, free, width, default_measure)]
        assert all(len(text) == length for text in candidates)
        most = max(lines("".join(chars)) for chars in product("あ ", repeat=length))
        assert max(map(lines, candidates)) == most


def test_a_fixed_choice_is_not_replaced_by_other_text() -> None:
    # Literal は値が決まっているので、空白入りの文章を仮定して誤検出しない。
    choice = Literal["ああああああああああ"]  # type: ignore[valid-type]
    layout = Layout(header="選", width=Auto(max=pt(33)), overflow=Wrap())
    report = _report(Annotated[choice, layout])
    assert kinds(report) == []


def test_a_narrower_number_is_not_hidden_by_wider_text() -> None:
    # 文字列は切り詰められるが、数値は切り詰められず render が失敗する。
    layout = Layout(header="値", width=Auto(max=pt(20)), overflow=Truncate())
    assert kinds(_report(Annotated[Literal[1234, "あああ"], layout])) == ["overflow", "truncated"]


@pytest.mark.parametrize(("first", "last", "expected"), [(5, 30, ["overflow"]), (30, 5, [])])
def test_the_last_max_length_wins_like_pydantic(first, last, expected) -> None:
    layout = Layout(header="名", width=Auto(max=mm(20)), overflow=Shrink(min_pt=8))
    kind = Annotated[str, Field(max_length=first), Field(max_length=last), layout]
    assert kinds(_report(kind)) == expected


def test_enum_values_are_used_when_the_model_stores_them() -> None:
    class Choice(Enum):
        A = "あ" * 30

    class Row(BaseModel):
        model_config = ConfigDict(use_enum_values=True)
        value: Annotated[
            Choice, Layout(header="選", width=Auto(max=pt(60)), overflow=Shrink(min_pt=8))
        ]

    class Report_(Report[Row]):
        page = PAGE
        body = Table()

    assert kinds(Report_) == ["overflow"]


@pytest.mark.parametrize("kind", [date, datetime])
def test_dates_use_the_widest_digit_of_the_measurer(kind) -> None:
    def wide_eight(text: str, font_pt: float) -> float:
        return sum(2 if char == "8" else 1 for char in text) * font_pt

    limit = pt(120) if kind is date else pt(230)
    report = _report(Annotated[kind, Layout(header="日", width=Auto(max=limit), overflow=Wrap())])
    assert [f.kind for f in check(report, measure=wide_eight)] == ["overflow"]


# --- フィールドが受け付ける値だけで判定する --------------------------------

NARROW = Layout(header="値", width=Auto(max=pt(50)), overflow=Shrink(min_pt=8))


def test_text_the_pattern_rejects_is_not_assumed() -> None:
    # 半角英字 10 文字は縮小すれば収まる。全角 10 文字は収まらないが、pattern が拒否する。
    assert kinds(_report(Annotated[str, Field(max_length=10, pattern="^[A-Z]+$"), NARROW])) == []
    assert kinds(_report(Annotated[str, Field(max_length=10), NARROW])) == ["overflow"]
    assert kinds(_report(Annotated[str, Field(max_length=20, pattern="^[0-9]+$"), NARROW])) == [
        "overflow"
    ]


def _lookup(value: str) -> str:
    return {"A": "a"}[value]  # 知らない値では KeyError(ValidationError にならない)


@pytest.mark.parametrize(
    "constraint", [Field(pattern=r"^[0-9]{3}-[0-9]{4}$"), AfterValidator(_lookup)]
)
def test_a_constraint_no_sample_satisfies_is_reported_as_unverified(constraint) -> None:
    report = _report(Annotated[str, Field(max_length=8), constraint, NARROW])
    (finding,) = check(report)
    assert finding.kind == "unbounded"
    assert "pattern" in finding.message


def test_text_that_grows_when_uppercased_is_considered() -> None:
    # 合字 "ﬃ" は大文字化で "FFI" になり、max_length を超えて伸びる。
    class Row(BaseModel):
        model_config = ConfigDict(str_to_upper=True)
        value: Annotated[
            str,
            Field(max_length=10),
            Layout(header="値", width=Auto(max=pt(100)), overflow=Shrink(min_pt=8)),
        ]

    class Report_(Report[Row]):
        page = PAGE
        body = Table()

    assert kinds(Report_) == ["overflow"]
    assert [w.kind for w in Report_.plan([{"value": "ﬃ" * 10}]).warnings] == ["overflow"]


def test_a_pattern_without_spaces_does_not_assume_word_breaks() -> None:
    layout = Layout(header="本文", width=Auto(max=pt(110)), overflow=Wrap())
    assert kinds(_report(Annotated[str, Field(max_length=240, pattern="^[ぁ-ん]+$"), layout])) == []
    assert kinds(_report(Annotated[str, Field(max_length=240, pattern="^[ぁ-ん ]+$"), layout])) == [
        "layout_error"
    ]
