"""仕様書(Markdown)の生成のテスト。I/O なし。"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Annotated, Literal

import pytest
from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from schemaxl import (
    A4,
    B5,
    Auto,
    Fill,
    HeaderStyle,
    Layout,
    Margin,
    Page,
    Report,
    Shrink,
    Table,
    Truncate,
    Wrap,
    check,
    docs,
    mm,
)


def _docs(model: type[BaseModel], page: Page | None = None, body: Table | None = None) -> str:
    class R(Report[model]):  # type: ignore[valid-type]
        pass

    R.page = page if page is not None else A4(margin=mm(15))
    R.body = body if body is not None else Table()
    return docs(R)


def _columns(text: str) -> list[dict[str, str]]:
    """列の表を、見出し → 値 の辞書のリストにする。"""
    lines = [line for line in text.splitlines() if line.startswith("| ")]
    headers, _, *rows = ([c.strip() for c in line[1:-1].split(" | ")] for line in lines)
    return [dict(zip(headers, row, strict=True)) for row in rows]


def test_slack_is_listed_only_when_declared() -> None:
    class Row(BaseModel):
        name: Annotated[str, Field(max_length=5), Layout(header="名", width=Fill)]

    # 1 ページの行数が減る理由が、仕様書から分かるようにする。
    text = _docs(Row, A4(margin=mm(15), slack=mm(6)))
    assert "- 余白: 15mm\n- 遊び: 幅・高さとも 6mm\n" in text
    assert "最大 48 行" in text
    assert "遊び" not in _docs(Row, A4(margin=mm(15)))


class Color(Enum):
    RED = "赤"
    BLUE = "青"


def test_the_whole_document() -> None:
    class Row(BaseModel):
        name: Annotated[
            str,
            Field(max_length=30),
            Layout(header="児童名", width=Auto(min=mm(30)), overflow=Wrap()),
        ]
        note: Annotated[str, Layout(header="備考", width=Fill, overflow=Shrink(min_pt=8))]

    class Roster(Report[Row]):
        """アレルギー対応児童一覧

        給食の配膳前に確認する。
        """

        page = Page(size=A4, margin=mm(15), footer="{page} / {pages}")
        body = Table(border="thin")

    assert docs(Roster) == (
        "# アレルギー対応児童一覧\n"
        "\n"
        "給食の配膳前に確認する。\n"
        "\n"
        "- 用紙: A4 縦\n"
        "- 余白: 15mm\n"
        "- フッタ: `{page} / {pages}`\n"
        "- 見出し行: 各ページで繰り返す\n"
        "- 罫線: 細線\n"
        "- 1 ページの行数: 最大 49 行(どの行も 1 行に収まる場合)\n"
        "\n"
        "## 列\n"
        "\n"
        "| # | 列 | フィールド | 型 | データの制約 | 幅 | 収まらないとき |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| 1 | 児童名 | `name` | str | 最大 30 文字 | 自動(下限 30mm) | 折り返す |\n"
        "| 2 | 備考 | `note` | str | — | 残り幅 | 8pt まで縮小 |\n"
        "\n"
        "## 確認事項\n"
        "\n"
        "- 確認: 列 2: note: max\\_length が無い str 列は上限が無く、収まるかを静的に検証できない"
        "(Field(max\\_length=...) を付けると検証できる)\n"
    )


def test_a_report_without_a_docstring_is_titled_by_its_class_name() -> None:
    class Row(BaseModel):
        a: Annotated[int, Layout(header="a")]

    assert _docs(Row).startswith("# R\n\n- 用紙")


def test_types_and_constraints_are_described() -> None:
    def check_name(value: str) -> str:
        return value

    class Row(BaseModel):
        a: Annotated[str | None, Field(min_length=1, max_length=5), Layout(header="a")]
        b: Annotated[int, Field(ge=0, lt=100, multiple_of=5), Layout(header="b")]
        c: Annotated[Decimal, Field(gt=0, le=9, max_digits=8, decimal_places=2), Layout(header="c")]
        e: Annotated[
            list[Annotated[str, Field(max_length=4)]], Field(max_length=3), Layout(header="e")
        ]
        f: Annotated[Literal["済", "未"], Layout(header="f")]
        g: Annotated[Color, Layout(header="g")]
        h: Annotated[str, StringConstraints(pattern=r"^A|B$"), Layout(header="h")]
        i: Annotated[str, AfterValidator(check_name), Layout(header="i")]
        j: Annotated[Annotated[str, Field(max_length=7)] | None, Layout(header="j")]
        k: Annotated[int | str, Layout(header="k")]
        m: Annotated[tuple[int, ...], Layout(header="m")]
        n: Annotated[list[str | None] | None, Layout(header="n")]
        o: Annotated[Annotated[str, Field(max_length=5)] | int | None, Layout(header="o")]
        p: Annotated[set[int], Field(max_length=2), Layout(header="p")]

    columns = _columns(_docs(Row).replace("\\|", "¦"))
    assert [(c["型"], c["データの制約"]) for c in columns] == [
        ("str", "最小 1 文字、最大 5 文字、空欄可"),
        ("int", "0 以上、100 未満、5 の倍数"),
        ("Decimal", "0 より大きい、9 以下、最大 8 桁、小数 2 桁まで"),
        ("list\\[str\\]", "最大 3 件、要素は最大 4 文字"),
        ("済 / 未", "—"),
        ("赤 / 青", "—"),
        ("str", "形式 `^A¦B$`"),
        ("str", "`AfterValidator`"),
        ("str", "最大 7 文字、空欄可"),
        ("int ¦ str", "—"),
        ("tuple\\[int, ...\\]", "—"),
        ("list\\[str ¦ None\\]", "空欄可"),
        ("str ¦ int", "str は最大 5 文字、空欄可"),
        ("set\\[int\\]", "最大 2 件"),
    ]


def test_layout_options_get_a_column_only_when_used() -> None:
    class Plain(BaseModel):
        a: Annotated[int, Layout(header="a")]

    class Styled(BaseModel):
        a: Annotated[
            int,
            Field(description="税込"),
            Layout(header="金額", number_format="#,##0", align="right", valign="center", bold=True),
        ]
        b: Annotated[list[str], Layout(header="b", width=Auto(max=mm(20)), overflow=Truncate())]
        c: Annotated[str, Layout(header="c", width=Fill(min=mm(12.5)), overflow=Truncate(""))]

    assert list(_columns(_docs(Plain))[0]) == [
        *("#", "列", "フィールド", "型", "データの制約", "幅", "収まらないとき"),
    ]
    a, b, c = _columns(_docs(Styled))
    assert (a["表示形式"], a["配置"], a["太字"], a["説明"]) == (
        *("`#,##0`", "横: 右、縦: 中央", "○", "税込"),
    )
    assert (a["区切り文字"], b["区切り文字"]) == ("—", "`、`")
    assert (b["幅"], b["収まらないとき"]) == ("自動(上限 20mm)", "切り詰めて `…` を付ける")
    assert (c["幅"], c["収まらないとき"]) == ("残り幅(下限 12.5mm)", "切り詰める")
    assert (c["配置"], c["太字"], c["説明"]) == ("—", "—", "—")


def test_page_and_table_options_are_listed() -> None:
    class Row(BaseModel):
        a: Annotated[int, Layout(header="a")]

    text = _docs(
        Row,
        Page(
            size=B5, orientation="landscape", margin=Margin(top=mm(20), left=mm(10)), header="秘|A"
        ),
        Table(
            repeat_header=False,
            header_style=HeaderStyle(align="center", valign="bottom", bold=True),
            font="游ゴシック",
            line_height=1.5,
        ),
    )
    for line in (
        "- 用紙: B5 横",
        "- 余白: 上 20mm、右 0mm、下 0mm、左 10mm",
        "- ヘッダ: `秘|A`",
        "- 見出し行: 最初のページだけ",
        "- 見出し行の書式: 横: 中央、縦: 下、太字",
        "- フォント: 游ゴシック",
        "- 行の高さ: 文字の大きさの 1.5 倍",
    ):
        assert line in text.splitlines()


def test_the_rows_of_a_page_match_the_page_breaks_of_the_plan() -> None:
    class Row(BaseModel):
        a: Annotated[str, Field(max_length=10), Layout(header="a", width=Auto(max=mm(25)))]
        b: Annotated[
            str, Field(max_length=20), Layout(header="b", width=Auto(max=mm(25)), overflow=Wrap())
        ]

    class R(Report[Row]):
        page = A4(margin=mm(15))
        body = Table()

    def rows_on_first_page(b: str) -> int:
        plan = R.plan([{"a": "あ", "b": b}] * 100)
        return plan.page_breaks[0].before_row - 2  # シートの 1 行目は見出し

    # 折り返しの行数は単語の長さで変わるので、いろいろな長さで区切って一番高くなるものを探す。
    texts = [(("あ" * n + " ") * 20)[:20] for n in range(1, 21)]
    most, fewest = rows_on_first_page("あ"), min(map(rows_on_first_page, texts))
    assert fewest < most
    assert (
        f"- 1 ページの行数: 最大 {most} 行(どの行も 1 行に収まる場合)、"
        f"最小 {fewest} 行(どの行も最も高くなる場合)"
    ) in docs(R).splitlines()


def test_a_header_that_wraps_takes_its_real_height() -> None:
    class Row(BaseModel):
        a: Annotated[int, Layout(header="あ" * 10, width=Auto(max=mm(25)), overflow=Wrap())]

    class R(Report[Row]):
        page = A4(margin=mm(15))
        body = Table()

    most = R.plan([{"a": 1}] * 100).page_breaks[0].before_row - 2
    assert most == 48
    assert f"- 1 ページの行数: 最大 {most} 行(どの行も 1 行に収まる場合)" in docs(R).splitlines()


def test_the_fewest_rows_are_omitted_when_a_column_was_not_analyzed() -> None:
    # 数値の列は最悪ケースを作らない。桁数が多いと Fill の列が狭まり、行はさらに高くなりうる。
    class Text(BaseModel):
        b: Annotated[str, Field(max_length=200), Layout(header="b", width=Fill, overflow=Wrap())]

    class WithNumber(Text):
        a: Annotated[int, Layout(header="a")]

    assert "最小" in _docs(Text)
    assert "最小" not in _docs(WithNumber)


@pytest.mark.parametrize("min_pt", [1e-12, 3e-306])
def test_a_tiny_shrink_limit_does_not_break_the_row_count(min_pt) -> None:
    class Row(BaseModel):
        a: Annotated[
            str,
            Field(max_length=5),
            Layout(header="", width=Auto(max=mm(10)), overflow=Shrink(min_pt=min_pt)),
        ]

    class R(Report[Row]):
        page = A4(margin=mm(15))
        body = Table(line_height=1)

    def measure(text: str, font_pt: float) -> float:
        return 1e308 if text else 0.0  # どれだけ縮めても入らない

    [finding] = check(R, measure=measure)
    assert f"min_pt={min_pt:g}pt でも" in finding.message
    text = docs(R, measure=measure)
    assert "最大 " in text and "最小" not in text


def test_a_dataclass_row_model_shows_its_types() -> None:
    @dataclass
    class Row:
        a: Annotated[str | None, Field(max_length=5, description="氏名"), Layout(header="a")]

    text = _docs(Row)
    [column] = _columns(text)
    assert (column["型"], column["データの制約"]) == ("str", "最大 5 文字、空欄可")
    assert column["説明"] == "氏名"
    assert "a: Pydantic のモデルではない行モデルの列は" in text


def test_only_joined_values_show_a_separator() -> None:
    # セルの値にするとき結合するのは list と tuple だけ。
    class Row(BaseModel):
        a: Annotated[str | list[str], Layout(header="a", join="/")]
        b: Annotated[set[str], Layout(header="b", join="/")]
        c: Annotated[Sequence[str] | None, Layout(header="c", join="/")]
        d: Annotated[tuple[int, int], Layout(header="d", join="/")]
        e: Annotated[str, Layout(header="e", join="/")]

    shown = [column["区切り文字"] for column in _columns(_docs(Row).replace("\\|", "¦"))]
    assert shown == ["`/`", "—", "`/`", "`/`", "—"]


def test_findings_that_would_stop_rendering_are_marked() -> None:
    class Row(BaseModel):
        a: Annotated[
            str,
            Field(max_length=30),
            Layout(header="a", width=Auto(max=mm(20)), overflow=Shrink(8)),
        ]
        b: str

    text = _docs(Row)
    assert "- **要修正**: 列 1: 最悪ケースで: min\\_pt=8pt でも" in text
    assert "- 確認: b: Layout が付いていない" in text


def test_an_unsolvable_layout_is_still_documented() -> None:
    class Row(BaseModel):
        a: Annotated[str, Field(max_length=5), Layout(header="a", width=Auto(min=mm(300)))]

    text = _docs(Row)
    assert "| 1 | a |" in text
    assert "**要修正**: 最悪ケースでレイアウトが解けない" in text
    assert "最小" not in text.split("## 列")[0]


@pytest.mark.parametrize(
    ("header", "shown"),
    [
        ("a|b", r"a\|b"),
        ("*重要*", r"\*重要\*"),
        ("一\n二", "一<br>二"),
        ("<b>", r"\<b\>"),
        ("&copy;", r"\&copy;"),
    ],
)
def test_text_does_not_break_the_markdown(header, shown) -> None:
    class Row(BaseModel):
        a: Annotated[int, Layout(header=header)]

    assert f"| 1 | {shown} | `a` |" in _docs(Row)


@pytest.mark.parametrize(
    ("join", "shown"),
    [
        (" / ", "`  /  `"),  # Markdown は両端の空白を 1 つずつ削る
        (" ", "` `"),
        ("`", "`` ` ``"),
        ("|", r"`\|`"),
        ("\n", r"`\n`"),
        ("", "なし"),
    ],
)
def test_separators_are_shown_exactly(join, shown) -> None:
    class Row(BaseModel):
        a: Annotated[list[int], Layout(header="a", join=join)]

    assert f"| — | {shown} |" in _docs(Row)
