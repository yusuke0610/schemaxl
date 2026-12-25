"""実データの事前検査(`schemaxl.profile`)のテスト。ファイルは書かない。"""

import math
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

import pytest
from pydantic import (
    AfterValidator,
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)
from pydantic_core import PydanticCustomError

from schemaxl import (
    A4,
    Auto,
    Fill,
    KeyValue,
    Layout,
    Margin,
    Report,
    Shrink,
    Spacer,
    Table,
    Text,
    Truncate,
    Wrap,
    mm,
    profile,
    pt,
)
from schemaxl.core.errors import LayoutError
from schemaxl.core.profile import ProfileFinding


class Row(BaseModel):
    name: Annotated[
        str, Field(max_length=5), Layout(header="名", width=Auto(min=mm(20)), overflow=Wrap())
    ]
    note: Annotated[
        str | None, Layout(header="備考", width=Auto(max=mm(30)), overflow=Shrink(min_pt=8))
    ] = None
    amount: Annotated[float, Field(ge=0), Layout(header="額", width=Auto())] = 0


class Sample(Report[Row]):
    page = A4(margin=mm(15))
    body = Table()


def _report(model: type[BaseModel], body: Any = None, **page: Any) -> type[Report[Any]]:
    attrs = {"page": A4(**{"margin": mm(15), **page}), "body": body or Table(bind=model)}
    return type("Made", (Report,), attrs)


def _found(result: Any) -> dict[tuple[str, str | None], tuple[int, ...]]:
    return {(finding.kind, finding.field_name): finding.rows for finding in result.findings}


def test_clean_data_has_no_findings() -> None:
    result = profile(Sample, [{"name": "山田"}, ("佐藤", None, 3)])
    assert result.ok and result.findings == () and result.total == 2
    assert str(result) == "2 件に問題は見つからなかった"
    assert str(profile(Sample, [])) == "0 件に問題は見つからなかった"


def test_max_length_reports_the_longest_value_and_every_row() -> None:
    rows = [{"name": "あ" * n} for n in (3, 6, 5, 47, 8)]
    [finding] = profile(Sample, rows).findings
    assert finding.kind == "invalid" and finding.field_name == "name"
    assert finding.rows == (1, 3, 4)
    assert finding.message == "max_length=5 を超える(渡された値の最長は 47 文字)"
    assert finding.describe(5) == (
        "[invalid] name: max_length=5 を超える(渡された値の最長は 47 文字)"
        " — 5 件中 3 件(60.0%): 2, 4, 5 件目"
    )


def test_describe_shortens_long_lists_and_small_shares() -> None:
    many = ProfileFinding("長い", "overflow", "x", tuple(range(7)), 12.34)
    assert many.describe(1000) == (
        "[overflow] x: 長い(最大 12.3pt 超過) — 1,000 件中 7 件(0.7%): 1, 2, 3, 4, 5 件目 ほか"
    )
    assert "1 件(0.1% 未満)" in ProfileFinding("長い", "overflow", None, (0,)).describe(5000)


def test_every_problem_of_a_row_is_reported() -> None:
    result = profile(Sample, [{"name": "あ" * 6, "amount": -1}, {"amount": "x"}])
    assert [(f.field_name, f.message, f.rows) for f in result.findings] == [
        ("name", "max_length=5 を超える(渡された値の最長は 6 文字)", (0,)),
        ("name", "値が渡されていない", (1,)),
        ("amount", "greater_than_equal: Input should be greater than or equal to 0", (0,)),
        (
            "amount",
            "float_parsing: Input should be a valid number, unable to parse string as a number",
            (1,),
        ),
    ]


def test_messages_do_not_contain_the_values() -> None:
    def reject(value: str) -> str:
        raise ValueError(f"だめ: {value}")

    def custom(value: str) -> str:
        raise PydanticCustomError("custom", "だめ: {value}", {"value": value})

    def custom_static(value: str) -> str:
        raise PydanticCustomError("plain", f"だめ: {value}")  # type: ignore[arg-type]

    class Secret(BaseModel):
        a: Annotated[str, AfterValidator(reject), Layout(header="a")]
        b: Annotated[str, AfterValidator(custom), Layout(header="b")]
        c: Annotated[str, AfterValidator(custom_static), Layout(header="c")]
        d: Annotated[date, Layout(header="d")]
        e: Annotated[Literal["x", "y"], Layout(header="e")]
        f: Annotated[str, Field(pattern="^[a-z]+$"), Layout(header="f")]

    row = {name: "秘密" for name in "abcdef"}
    result = profile(_report(Secret), [row])
    assert len(result.findings) == 6
    assert "秘密" not in str(result) and "秘密" not in repr(result)
    messages = [finding.message for finding in result.findings]
    assert messages[:3] == ["行モデルの検証関数が受け付けない(value_error)", "custom", "plain"]
    assert messages[3] == "date_from_datetime_parsing"
    assert "'x' or 'y'" in messages[4] and "^[a-z]+$" in messages[5]


def test_lists_aliases_and_whole_row_errors() -> None:
    class Item(BaseModel):
        tags: Annotated[
            list[Annotated[str, Field(max_length=2)]],
            Field(max_length=2, alias="タグ"),
            Layout(header="タグ", overflow=Wrap()),
        ]
        low: Annotated[int, Layout(header="下")] = 0

        @model_validator(mode="after")
        def positive(self) -> "Item":
            if self.low < 0:
                raise ValueError("負")
            return self

    rows = [{"タグ": ["bbb", "cccc"]}, {"タグ": ["a"] * 4}, {"タグ": [], "low": -1}]
    result = profile(_report(Item), rows)
    assert [(f.field_name, f.message, f.rows) for f in result.findings] == [
        ("tags", "要素が max_length=2 を超える(渡された値の最長は 4 文字)", (0,)),
        ("tags", "max_length=2 を超える(渡された値の最長は 4 件)", (1,)),
        (None, "行モデルの検証関数が受け付けない(value_error)", (2,)),
    ]


def test_values_that_cannot_be_written() -> None:
    rows = [{"name": "a"}, {"name": "b\x0b"}, {"name": "c\x0b", "note": "\x01"}]
    result = profile(Sample, rows)
    assert _found(result) == {("unwritable", "name"): (1, 2), ("unwritable", "note"): (2,)}
    assert result.findings[0].message == "Excel に書けない文字(U+000B)を 2 文字目に含む"
    assert not result.ok


def test_errors_from_the_value_itself_are_not_shown() -> None:
    class Odd:
        def __str__(self) -> str:
            raise ValueError("秘密")

    class Holder(BaseModel):
        model_config = ConfigDict(arbitrary_types_allowed=True)
        value: Annotated[Any, Layout(header="値")]

    [finding] = profile(_report(Holder), [(Odd(),), ("a",)]).findings
    assert (finding.kind, finding.rows) == ("unwritable", (0,))
    assert finding.message == "値をセルに書く形へ変換できない"


def test_rows_of_the_wrong_length_do_not_stop_the_rest() -> None:
    result = profile(Sample, [("a",), ("a", None, 1), ("長すぎる名前", None, 1), ("b", None)])
    assert [(f.kind, f.field_name, f.rows) for f in result.findings] == [
        ("invalid", "name", (2,)),
        ("invalid", None, (0,)),
        ("invalid", None, (3,)),
    ]
    assert "要素数 1 が" in result.findings[1].message


def test_every_alias_is_resolved_to_the_field() -> None:
    class Aliased(BaseModel):
        value: Annotated[
            int,
            Field(validation_alias=AliasChoices("value", "other", AliasPath("data", 1))),
            Layout(header="値"),
        ]

    rows = [{"value": "x"}, {"other": "x"}, {"data": [1, "x"]}, {"other": 1}]
    [finding] = profile(_report(Aliased), rows).findings
    assert (finding.field_name, finding.rows) == ("value", (0, 1, 2))
    assert finding.message.startswith("int_parsing: ")


def test_unknown_keys_are_not_shown() -> None:
    class Closed(BaseModel):
        model_config = ConfigDict(extra="forbid")
        value: Annotated[int, Layout(header="値")]

    result = profile(_report(Closed), [{"value": 1, "秘密": 2}])
    [finding] = result.findings
    assert finding.field_name is None and finding.message.startswith("extra_forbidden")
    assert "秘密" not in repr(result)


def test_nan_is_reported() -> None:
    class Number(BaseModel):
        value: Annotated[float, Layout(header="値")]

    [finding] = profile(_report(Number), [(1.0,), (math.nan,), (math.inf,)]).findings
    assert finding.kind == "unwritable" and finding.rows == (1, 2)
    assert finding.message.startswith("NaN・無限大は")


def test_overflow_is_counted_per_column_and_keeps_the_original_index() -> None:
    rows: list[Any] = [{"name": "a", "note": "短い"} for _ in range(10)]
    rows[0] = {"name": "長すぎる名前", "note": "あ" * 50}  # 検証で落ちるので、見切れには数えない
    rows[4] = {"name": "a", "note": "あ" * 20}
    rows[7] = {"name": "a", "note": "あ" * 30}
    result = profile(Sample, rows)
    assert _found(result) == {("invalid", "name"): (0,), ("overflow", "note"): (4, 7)}
    assert not result.ok
    # 超過量は、最もはみ出した行のもの。
    alone = [profile(Sample, [rows[n]]).findings[0].overage_pt for n in (4, 7)]
    assert result.findings[1].overage_pt == max(alone)  # type: ignore[type-var]


def test_overage_and_message_come_from_the_worst_row() -> None:
    rows = [{"name": "a", "note": "あ" * n} for n in (30, 20)]
    [finding] = profile(Sample, rows).findings
    [worst] = profile(Sample, rows[:1]).findings
    assert finding.rows == (0, 1)
    assert finding.overage_pt == worst.overage_pt


def test_truncation_does_not_block() -> None:
    class Cut(BaseModel):
        text: Annotated[str, Layout(header="文", width=Auto(max=mm(20)), overflow=Truncate())]

    report = _report(Cut)
    result = profile(report, [("あ",), ("あ" * 30,)])
    assert _found(result) == {("truncated", "text"): (1,)}
    assert result.ok


def test_rows_that_are_too_wide_or_too_tall_are_all_found() -> None:
    class Wide(BaseModel):
        code: Annotated[str, Layout(header="番号", width=Auto())]
        text: Annotated[str, Layout(header="文", width=Fill, overflow=Wrap())]
        memo: Annotated[str, Layout(header="メモ", width=Auto(max=mm(20)), overflow=Wrap())] = ""

    rows = [
        ("1", "短い", ""),
        ("9" * 200, "", ""),
        ("2", "あ" * 3000, ""),
        ("9" * 300, "", ""),
        ("3", "", "あ" * 900),
        ("4", "あ" * 4000, ""),
    ]
    result = profile(_report(Wide), rows)
    assert [(f.kind, f.field_name, f.rows) for f in result.findings] == [
        ("layout_error", "code", (1, 3)),
        ("layout_error", "text", (2, 5)),
        ("layout_error", "memo", (4,)),
    ]
    assert "列幅の合計" in result.findings[0].message
    assert "行の高さ" in result.findings[1].message
    assert not result.ok


def test_the_growing_column_is_blamed_for_the_width() -> None:
    class Mixed(BaseModel):
        code: Annotated[str, Layout(header="番号", width=Auto())]
        kind: Annotated[str, Layout(header="種別", width=Auto())]
        note: Annotated[str, Layout(header="備考", width=Auto(max=mm(20)), overflow=Wrap())]

    # 備考のほうが長いが、折り返すので幅は広がらない。
    [finding] = profile(_report(Mixed), [("9" * 200, "短い", "あ" * 300)]).findings
    assert (finding.field_name, finding.rows) == ("code", (0,))


def test_the_column_that_grows_is_blamed_not_the_widest() -> None:
    class Heading(BaseModel):
        a: Annotated[str, Layout(header="あ" * 30, width=Auto())]
        b: Annotated[str, Layout(header="b", width=Auto())]
        c: Annotated[str, Layout(header="c", width=Auto(max=mm(100)), overflow=Wrap())] = ""

    # a の値はヘッダより短いので、列は広がらない。
    result = profile(_report(Heading), [("あ" * 25, "あ" * 20, ""), ("あ" * 25, "", "あ" * 40)])
    assert _found(result) == {("layout_error", "b"): (0,), ("layout_error", "c"): (1,)}


def test_numbers_do_not_count_as_wrapped_lines() -> None:
    class Both(BaseModel):
        number: Annotated[
            int,
            Layout(
                header="n", width=Auto(max=pt(12)), overflow=Wrap(), number_format="0." + "0" * 30
            ),
        ]
        text: Annotated[str, Layout(header="文", width=Fill, overflow=Wrap())]

    result = profile(_report(Both), [(123456789012345, "\n".join("あ" * 29))])
    assert _found(result) == {("layout_error", "text"): (0,)}


def test_repeated_header_leaves_less_room_for_a_row() -> None:
    class Low(BaseModel):
        text: Annotated[str, Layout(header="長い見出し" * 5, width=Fill, overflow=Wrap())]

    # 20 行の行は 1 ページに入るが、折り返したヘッダを毎ページ繰り返すと入らない。
    margin = Margin(top=mm(85), bottom=mm(85), left=mm(95), right=mm(95))
    rows = [("い",), ("\n".join("あ" * 20),)]
    assert _found(profile(_report(Low, margin=margin), rows)) == {("layout_error", "text"): (1,)}
    once = _report(Low, Table(bind=Low, repeat_header=False), margin=margin)
    assert profile(once, rows).ok


def test_narrow_margin_is_left_to_check() -> None:
    assert profile(_report(Row, margin=mm(3)), [{"name": "a"}]).findings == ()


def test_declaration_problems_are_not_blamed_on_rows() -> None:
    class Narrow(BaseModel):
        a: Annotated[str, Layout(header="a", width=Auto(min=mm(150)))]
        b: Annotated[str, Layout(header="b", width=Auto(min=mm(150)))]

    [finding] = profile(_report(Narrow), [("x", "y")] * 3).findings
    assert (finding.kind, finding.field_name, finding.rows) == ("layout_error", None, ())
    assert finding.overage_pt is not None

    class LongHeader(BaseModel):
        a: Annotated[str, Layout(header="あ" * 2000, width=Auto(max=mm(10)), overflow=Wrap())]

    [finding] = profile(_report(LongHeader), [("x",)] * 3).findings
    assert (finding.kind, finding.rows) == ("layout_error", ())


def test_columns_that_fit_alone_but_not_together() -> None:
    class Two(BaseModel):
        a: Annotated[str, Layout(header="a", width=Auto())]
        b: Annotated[str, Layout(header="b", width=Auto())]

    # どちらの行も単独なら収まる。列幅は列ごとの最大なので、2 行そろうと収まらない。
    [finding] = profile(_report(Two), [("あ" * 30, ""), ("", "あ" * 30)]).findings
    assert (finding.kind, finding.rows) == ("layout_error", ())
    assert "レイアウトが解けない: 列幅合計" in finding.message


def test_first_rows_that_do_not_fit_below_the_blocks() -> None:
    class Tall(BaseModel):
        text: Annotated[str, Layout(header="文", width=Fill, overflow=Wrap())]
        code: Annotated[str, Layout(header="番号", width=Auto(max=mm(20)), overflow=Shrink(8))] = ""

    # 20 行の行は、1 ページには入るが、表題の下の残りには入らない。
    body = [*(Text("表題", font_pt=60) for _ in range(6)), Table(bind=Tall)]
    tall = "\n".join("あ" * 20)
    rows = [("\x0b", ""), (tall, ""), (tall + "\nい", ""), ("い", ""), (tall, ""), ("う", "9" * 60)]
    result = profile(_report(Tall, body), rows)
    # 4 件目は入るので、同じ高さの 5 件目は 2 ページ目に置ける。その後の見切れも調べる。
    assert [(f.kind, f.field_name, f.rows) for f in result.findings] == [
        ("unwritable", "text", (0,)),
        ("layout_error", "text", (1, 2)),
        ("overflow", "code", (5,)),
    ]
    assert result.findings[1].message.startswith("最初の行として")
    [alone] = profile(_report(Tall, body), [(tall + "\nい", "")]).findings
    assert alone.overage_pt == pytest.approx(result.findings[1].overage_pt)


def test_blocks_that_leave_no_room_are_not_blamed_on_rows() -> None:
    class Small(BaseModel):
        text: Annotated[str, Layout(header="文", width=Fill, overflow=Wrap())]

    # A4 縦の余白 15mm は約 757pt。表の前のブロックとヘッダで、残りを 1 行ぶん未満にする。
    body = [Spacer(pt(370)), Spacer(pt(360)), Table(bind=Small)]
    [finding] = profile(_report(Small, body), [("い",), ("う",)]).findings
    assert (finding.kind, finding.field_name, finding.rows) == ("layout_error", None, ())
    assert finding.message == "表の前のブロックとヘッダの下に、1 行も置けない"


def test_problems_outside_the_data_rows_have_no_rows() -> None:
    class Money(BaseModel):
        label: Annotated[str, Layout(header="項目", width=Auto(min=mm(30)))]
        value: Annotated[int, Layout(header="値", width=Fill, total="sum")]

    class Info(BaseModel):
        code: Annotated[str, Layout(header="番号", overflow=Shrink(min_pt=10))]

    # 値の列は約 6 桁ぶん。1 行ずつは収まり、合計だけが収まらない。
    body = [KeyValue(bind=Info), Table(bind=Money, total_label="計")]
    report = _report(Money, body, margin=mm(82))
    result = profile(report, [("a", 999999), ("b", 999999)], info={"code": "A" * 60})
    assert [(f.kind, f.field_name, f.message.split(":")[0], f.rows) for f in result.findings] == [
        ("overflow", "value", "合計行または表の後のブロックで", ()),
        ("overflow", "code", "ヘッダまたは表の前のブロックで", ()),
    ]


def test_a_total_that_cannot_be_computed_is_reported() -> None:
    class Money(BaseModel):
        label: Annotated[str, Field(max_length=3), Layout(header="項目")]
        value: Annotated[Decimal, Layout(header="値", total="sum")]

    rows = [("a", Decimal("1E+20000")), ("bbbb", Decimal(1)), ("c", Decimal(1))]
    result = profile(_report(Money), rows)
    assert _found(result) == {("invalid", "label"): (1,), ("unwritable", "value"): ()}
    assert result.findings[1].message == "桁の差が大きすぎて、合計を正確に計算できない"

    # 数値でない列の合計は、データによらない宣言の誤り。
    class Wrong(BaseModel):
        value: Annotated[str, Layout(header="値", total="sum")]

    with pytest.raises(ValueError, match="total は数値の列だけ"):
        profile(_report(Wrong), [("a",)])


def test_info_is_validated_like_render() -> None:
    with pytest.raises(ValueError, match="KeyValue が無い"):
        profile(Sample, [], info={"x": 1})


def test_custom_measure_is_used() -> None:
    rows = [{"name": "a", "note": "abcdefgh"}]
    assert profile(Sample, rows).ok
    assert not profile(Sample, rows, measure=lambda text, size: len(text) * size * 5).ok


@pytest.mark.parametrize("strict_ok", [True, False])
def test_ok_agrees_with_render(tmp_path: Any, strict_ok: bool) -> None:
    rows: list[Any] = [
        {"name": "a"},
        {"name": "長すぎる名前"},
        {"name": "b\x0b"},
        {"name": "c", "note": "あ" * 40},
        {"name": "d", "note": "よい"},
    ]
    result = profile(Sample, rows)
    bad = {row for finding in result.findings for row in finding.rows}
    assert bad == {1, 2, 3}
    if strict_ok:
        rows = [row for n, row in enumerate(rows) if n not in bad]
        assert profile(Sample, rows).ok
        Sample.render(rows, tmp_path / "out.xlsx")
    else:
        for n in bad:
            with pytest.raises((ValueError, LayoutError)):
                Sample.render([rows[n]], tmp_path / "out.xlsx")
