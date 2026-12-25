"""セル値の型と表示文字列のテスト。

`to_cell_value` は純粋関数なので、openpyxl / ファイル I/O なしで検証できる。
表示文字列は幅計測の入力になるため、「Excel が実際に表示する文字列」と一致
(少なくとも短く見積もらない)することをここで固定する。
"""

# Excel の日時はタイムゾーンを持たないので、テストでも naive な datetime を使う
# (fromisoformat で組み立てる)。
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext

import pytest

from schemaxl.core.model import Layout
from schemaxl.core.values import check_number_format, to_cell_value


def cv(raw, number_format=None, join="、"):
    return to_cell_value(raw, join=join, number_format=number_format, field_name="f")


# --- 型の保持 -------------------------------------------------------------


def test_int_stays_a_number_not_a_string() -> None:
    value = cv(12)
    assert (value.value, value.kind, value.display) == (12, "number", "12")


def test_float_stays_a_number() -> None:
    value = cv(1234.5)
    assert (value.value, value.kind, value.display) == (1234.5, "number", "1234.5")


def test_bool_is_a_logical_value_displayed_like_excel() -> None:
    # bool は int の派生なので、数値として扱われないこと。
    assert (cv(True).value, cv(True).kind, cv(True).display) == (True, "bool", "TRUE")
    assert cv(False).display == "FALSE"


def test_decimal_is_encoded_as_a_string_to_stay_json_safe() -> None:
    value = cv(Decimal("1234.50"))
    # 値は元の書き方のまま。表示(幅の計測)は、書式未指定の Excel と同じく末尾の 0 を出さない。
    assert (value.value, value.kind, value.display) == ("1234.50", "decimal", "1234.5")


def test_date_gets_a_default_format_and_iso_encoding() -> None:
    value = cv(date(2026, 9, 3))
    assert (value.value, value.kind) == ("2026-09-03", "date")
    assert (value.number_format, value.display) == ("yyyy-mm-dd", "2026-09-03")


def test_datetime_gets_a_default_format_and_iso_encoding() -> None:
    value = cv(datetime.fromisoformat("2026-09-03T08:05:07"))
    assert (value.value, value.kind) == ("2026-09-03T08:05:07", "datetime")
    assert (value.number_format, value.display) == ("yyyy-mm-dd hh:mm:ss", "2026-09-03 08:05:07")


def test_timezone_aware_datetime_is_rejected() -> None:
    with pytest.raises(ValueError, match="タイムゾーン") as exc:
        cv(datetime(2026, 9, 3, tzinfo=timezone.utc))
    assert "2026" not in str(exc.value)  # 値(生年月日等)を文面に載せない


def test_none_is_an_empty_cell() -> None:
    value = cv(None)
    assert (value.value, value.display) == (None, "")


def test_list_is_joined_into_text() -> None:
    value = cv(["卵", "乳"], join="/")
    assert (value.value, value.kind, value.display) == ("卵/乳", "text", "卵/乳")


def test_only_text_is_wrappable() -> None:
    assert cv("あ").wrappable
    assert not cv(1).wrappable
    assert not cv(date(2026, 1, 1)).wrappable


# --- number_format と表示文字列 -------------------------------------------


@pytest.mark.parametrize(
    ("raw", "number_format", "display"),
    [
        (1234567, "#,##0", "1,234,567"),
        (1234.5, "#,##0.00", "1,234.50"),
        (Decimal("1234.5"), "#,##0.00", "1,234.50"),
        (-1234567, "#,##0", "-1,234,567"),
        (3.14159, "0.00", "3.14"),
        (42, "0", "42"),
        (0.125, "0.0%", "12.5%"),
        (1, "0%", "100%"),
    ],
)
def test_number_format_drives_the_display_string(raw, number_format, display) -> None:
    value = cv(raw, number_format)
    assert value.display == display
    assert value.number_format == number_format
    assert value.value == (str(raw) if isinstance(raw, Decimal) else raw)


@pytest.mark.parametrize(
    ("raw", "number_format", "display"),
    [
        (date(2026, 9, 3), "yyyy/mm/dd", "2026/09/03"),
        (date(2026, 9, 3), "yyyy/m/d", "2026/9/3"),
        (datetime.fromisoformat("2026-09-03T08:05"), "yyyy/mm/dd hh:mm", "2026/09/03 08:05"),
        (datetime.fromisoformat("2026-09-03T08:05:07"), "hh:mm:ss", "08:05:07"),
    ],
)
def test_date_format_drives_the_display_string(raw, number_format, display) -> None:
    assert cv(raw, number_format).display == display


def test_number_format_does_not_apply_to_text() -> None:
    value = cv("abc", "#,##0")
    assert (value.display, value.number_format) == ("abc", None)


def test_date_format_on_a_number_is_rejected() -> None:
    with pytest.raises(ValueError, match="日付書式"):
        cv(12, "yyyy/mm/dd")


def test_number_format_on_a_date_is_rejected() -> None:
    with pytest.raises(ValueError, match="数値書式"):
        cv(date(2026, 1, 1), "#,##0")


@pytest.mark.parametrize("number_format", ["#,##0", "0.00", "0.0%", "yyyy/mm/dd", "hh:mm"])
def test_supported_formats_pass_the_check(number_format) -> None:
    check_number_format(number_format)


@pytest.mark.parametrize("number_format", ["¥#,##0", "0.00E+00", "[Red]0", "mmm d", "General"])
def test_unsupported_formats_are_rejected_when_the_layout_is_declared(number_format) -> None:
    # 表示を再現できない書式は幅を見積もれないので、Layout の宣言時点で落とす。
    with pytest.raises(ValueError, match="未対応の number_format"):
        Layout(header="金額", number_format=number_format)


# --- Excel が保てない値を黙って壊さない -----------------------------------


@pytest.mark.parametrize(
    ("raw", "number_format", "text"),
    [
        (12345678901234567, None, "12345678901234567"),
        (-12345678901234567, "#,##0", "-12,345,678,901,234,567"),
        (Decimal("12345678901234567.89"), None, "12345678901234567.89"),
    ],
)
def test_integers_beyond_excel_precision_are_written_as_text(raw, number_format, text) -> None:
    # Excel の有効桁は 15 桁。数値のまま書くと下の桁が 0 に化ける。
    value = cv(raw, number_format)
    assert (value.value, value.kind, value.display) == (text, "text", text)
    assert value.number_format is None


def test_fifteen_digits_and_trailing_zeros_stay_numeric() -> None:
    assert cv(123456789012345).kind == "number"
    assert cv(10**17).kind == "number"  # 有効桁は 1 桁なので失われない


@pytest.mark.parametrize(
    ("raw", "number_format", "display"),
    [
        (12345678901, None, "12345678901"),
        (4901234567894, "0", "4901234567894"),  # JAN コード
        (Decimal("123456789012.50"), "0.00", "123456789012.50"),
        (Decimal(10**12) / 3, "0.000", "333333333333.333"),
    ],
)
def test_long_integers_get_a_format_that_avoids_scientific_notation(
    raw, number_format, display
) -> None:
    # 「標準」表示は 12 桁以上で指数表記になり、計測した幅とも食い違う。
    value = cv(raw)
    assert (value.number_format, value.display) == (number_format, display)


@pytest.mark.parametrize(
    "raw", [float("nan"), float("inf"), float("-inf"), Decimal("NaN"), Decimal("Infinity")]
)
def test_non_finite_numbers_are_rejected(raw) -> None:
    with pytest.raises(ValueError, match="f: NaN・無限大"):
        cv(raw)


def test_huge_int_does_not_overflow() -> None:
    assert cv(10**400 + 1).kind == "text"


@pytest.mark.parametrize(
    ("raw", "number_format", "text"),
    [
        (date(1899, 12, 31), None, "1899-12-31"),
        (date(1868, 1, 25), "yyyy/m/d", "1868/1/25"),
        (datetime.fromisoformat("1899-12-31T08:05"), "yyyy/mm/dd hh:mm", "1899/12/31 08:05"),
    ],
)
def test_dates_before_1900_are_written_as_text(raw, number_format, text) -> None:
    value = cv(raw, number_format)
    assert (value.value, value.kind, value.number_format) == (text, "text", None)


def test_first_excel_date_stays_a_date() -> None:
    assert cv(date(1900, 1, 1)).kind == "date"


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (Decimal("1E+309"), "1E+309"),  # float に直すと無限大になるが、有限の値
        (Decimal("1E-400"), "1E-400"),  # 数値で書くと 0 に化ける
        (10**400, "1" + "0" * 400),  # 末尾の 0 を除くと 1 桁だが、範囲を超える
        (1e308, "1e+308"),
    ],
)
def test_finite_numbers_outside_the_excel_range_are_written_as_text(raw, text) -> None:
    value = cv(raw)
    assert (value.value, value.kind, value.display) == (text, "text", text)


def test_small_numbers_within_the_excel_range_stay_numeric() -> None:
    assert cv(Decimal("1E-300")).kind == "decimal"
    assert cv(Decimal(0)).kind == "decimal"
    assert cv(0.0).kind == "number"


def test_the_last_moment_excel_can_hold() -> None:
    # 9999-12-31 の最後の 1 秒の端数は、丸めで Excel の上限(9999 年)を超える。
    assert cv(datetime.fromisoformat("9999-12-31T23:59:59")).kind == "datetime"
    value = cv(datetime.fromisoformat("9999-12-31T23:59:59.999999"))
    assert (value.value, value.kind) == ("9999-12-31 23:59:59", "text")


def test_percent_display_does_not_depend_on_the_decimal_context() -> None:
    with localcontext() as context:
        context.prec = 6
        assert cv(Decimal("1234.567"), "0.00%").display == "123456.70%"


def test_display_rounds_half_up_like_excel() -> None:
    # 2 進の誤差で 9.99 に丸めると、Excel の表示(10.00)より 1 文字短く見積もる。
    assert cv(9.995, "0.00").display == "10.00"
    assert cv(Decimal("0.125"), "0.00").display == "0.13"


def test_display_uses_the_fifteen_digits_excel_keeps() -> None:
    # Excel は 15 桁に丸めて保持するので、桁上がりで 1 文字増える。
    value = cv(Decimal("999999999999999.99"), "0.00")
    assert (value.kind, value.display) == ("decimal", "1000000000000000.00")


@pytest.mark.parametrize("number_format", ["yyyy-mm-dd hh:mm", "yyyy/mm/dd hh:mm:ss"])
def test_years_below_1000_keep_four_digits(number_format) -> None:
    value = cv(datetime.fromisoformat("0999-09-03T08:05"), number_format)
    assert value.display.startswith("0999")


def test_non_finite_error_does_not_contain_the_value() -> None:
    with pytest.raises(ValueError, match="NaN・無限大") as exc:
        cv(Decimal("NaN123"))
    assert "123" not in str(exc.value)


@pytest.mark.parametrize("char", ["\x00", "\x0b", "\x1f", "\ud800", "\ufffe", "\uffff"])
@pytest.mark.parametrize("wrap", [str, lambda text: ["正常", text]])
def test_text_excel_cannot_store_is_rejected_without_revealing_it(char, wrap) -> None:
    with pytest.raises(ValueError, match="f: Excel に書けない文字") as exc:
        cv(wrap(f"秘密{char}の値"))
    assert f"U+{ord(char):04X}" in str(exc.value)
    assert "秘密" not in str(exc.value)


@pytest.mark.parametrize("text", ["改行\nあり", "タブ\tあり", "復帰\rあり", "😀", "\x7f"])
def test_text_excel_can_store_is_kept(text) -> None:
    assert cv(text).value == text


def test_display_does_not_depend_on_the_callers_exponent_limits() -> None:
    with localcontext() as context:
        context.prec = 2
        context.Emin = 0
        assert cv(Decimal("12.34"), "0.00").display == "12.34"


@pytest.mark.parametrize(
    ("raw", "display"),
    [
        ("1E+5", "100000"),
        ("-2.5E+3", "-2500"),
        ("0E+3", "0"),
        ("1.50", "1.5"),
        ("0.25", "0.25"),
        ("1E-7", "1e-07"),
        ("0.3333333333333333333333333333", "0.33333333333"),
    ],
)
def test_decimals_are_displayed_like_excel(raw, display) -> None:
    assert cv(Decimal(raw)).display == display


@pytest.mark.parametrize(
    ("raw", "display", "number_format"),
    [
        ("1234567890.12", "1234567890.12", "0.00"),
        ("-99999999999.99", "-99999999999.99", "0.00"),
        ("0.123456789012", "0.123456789012", "0.000000000000"),
        ("0.0000123456789012", "0.0000123456789012", "0." + "0" * 16),
        ("1.23456789012E-25", "1.2345678901e-25", None),  # 小数 30 桁に入らない
        ("123456789.12", "123456789.12", None),  # 標準表示の 11 桁に入る
        ("12345678901.23456789", "12345678901", None),  # 15 桁でも表しきれない
    ],
)
def test_decimals_keep_digits_that_the_general_format_would_round(
    raw, display, number_format
) -> None:
    value = cv(Decimal(raw))
    assert (value.value, value.display, value.number_format) == (raw, display, number_format)


@pytest.mark.parametrize("raw", [12345678901234567, date(1899, 12, 31), 1e-320])
def test_text_standing_for_a_number_or_date_is_not_truncatable(raw) -> None:
    value = cv(raw)
    assert (value.kind, value.wrappable, value.truncatable) == ("text", True, False)
    assert cv("12345678901234567").truncatable
