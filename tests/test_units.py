"""単位変換のテスト(第1段)。

純 Python で完結する。openpyxl / ファイル I/O には依存しない。

帳票レイアウトは mm と pt が混在するため、内部基準単位 pt へ正規化する。
さらに solver が openpyxl へ渡す際に「Excel の列幅単位・行高単位」へ変換する。
その変換係数はマジックナンバーにせず units モジュールの定数に一元化する。
"""

import math

import pytest

from schemaxl.core.units import (
    PT_PER_COLUMN_WIDTH_UNIT,
    column_to_content_width,
    content_to_column_width,
    mm,
    pt,
    pt_to_excel_column_width,
    pt_to_excel_row_height,
)

# 1 inch = 25.4 mm = 72 pt という定義から導かれる厳密値。
PT_PER_MM = 72.0 / 25.4


# --- mm / pt → pt --------------------------------------------------------


def test_mm_converts_to_points_by_the_inch_definition() -> None:
    assert mm(25.4).to_pt() == pytest.approx(72.0)


def test_mm_30_is_about_85_04_points() -> None:
    assert mm(30).to_pt() == pytest.approx(30 * PT_PER_MM)


def test_pt_is_identity_to_points() -> None:
    assert pt(11).to_pt() == pytest.approx(11.0)


# --- pt → Excel の単位 ---------------------------------------------------


def test_row_height_is_measured_in_points_so_conversion_is_identity() -> None:
    # Excel の行高はポイントそのもの。
    assert pt_to_excel_row_height(18.0) == pytest.approx(18.0)


def test_column_width_uses_the_shared_conversion_constant() -> None:
    # 列幅は標準フォントの文字数ベース。定数 1 単位ぶんの pt を入れれば 1.0 が返る。
    assert pt_to_excel_column_width(PT_PER_COLUMN_WIDTH_UNIT) == pytest.approx(1.0)
    assert pt_to_excel_column_width(3 * PT_PER_COLUMN_WIDTH_UNIT) == pytest.approx(3.0)


def test_column_width_conversion_constant_is_defined_once_and_positive() -> None:
    # マジックナンバー禁止。係数は 1 箇所の定数として存在し、正の値。
    assert PT_PER_COLUMN_WIDTH_UNIT > 0


def test_content_width_is_the_narrowest_rendering_minus_the_padding() -> None:
    # 10 単位の列は画面で 70px。左右の余白と枠線の 5px を除いた 65px に文字を置ける。
    column_pt = 10 * PT_PER_COLUMN_WIDTH_UNIT
    assert column_to_content_width(column_pt) == pytest.approx(65 * 72 / 96)
    assert content_to_column_width(65 * 72 / 96) == pytest.approx(column_pt)


def test_a_column_narrower_than_the_padding_has_no_room_for_text() -> None:
    assert column_to_content_width(2.0) == 0.0


@pytest.mark.parametrize("content_pt", [0.1, 11.0, 55.0, 55.2, 440.0])
def test_a_column_sized_for_a_text_has_room_for_it_after_pixel_rounding(content_pt) -> None:
    column_pt = content_to_column_width(content_pt)
    # Excel の画面では列幅の px が切り捨てられる。余白 5px を除いても文字が入ること。
    column_px = math.floor(column_pt / PT_PER_COLUMN_WIDTH_UNIT * 7 + 1e-6)
    assert (column_px - 5) * 72 / 96 >= content_pt - 1e-6
    assert column_to_content_width(column_pt) >= content_pt - 1e-6
    # 1px 狭い列には入らない(必要以上に広げていない)。
    narrower_pt = (column_px - 1) / 7 * PT_PER_COLUMN_WIDTH_UNIT
    assert column_to_content_width(narrower_pt) < content_pt


def test_a_fraction_of_a_pixel_gives_no_room_for_text() -> None:
    # 78.34px の列は画面で 78px になり、文字を置けるのは 73px = 54.75pt。
    column_pt = 78.34 / 7 * PT_PER_COLUMN_WIDTH_UNIT
    assert column_to_content_width(column_pt) == pytest.approx(54.75)


# --- 値域 ----------------------------------------------------------------


def test_zero_length_is_valid() -> None:
    assert mm(0).to_pt() == 0.0
    assert pt(0).to_pt() == 0.0


def test_negative_millimeters_raise_value_error() -> None:
    with pytest.raises(ValueError):
        mm(-1)


def test_negative_points_raise_value_error() -> None:
    with pytest.raises(ValueError):
        pt(-0.5)


# --- 比較・加算(改ページ計算での累積のため)-----------------------------


def test_lengths_compare_by_physical_size_across_units() -> None:
    assert mm(10) < mm(20)
    assert mm(30) > pt(10)
    assert pt(72) >= mm(25)


def test_same_unit_addition_preserves_unit_and_value() -> None:
    total = mm(10) + mm(20)
    assert total == mm(30)


def test_cross_unit_addition_normalizes_to_points() -> None:
    total = mm(25.4) + pt(72)
    assert total.to_pt() == pytest.approx(144.0)


def test_length_is_hashable_and_frozen() -> None:
    # 値オブジェクトとして dict キーや set に入れられる。
    assert len({mm(10), mm(10), pt(5)}) == 2
    with pytest.raises(AttributeError):
        mm(10).value = 5  # type: ignore[misc]


def test_physically_equal_lengths_are_equal_across_units() -> None:
    # 25.4mm = 1inch = 72pt。to_pt() は浮動小数誤差を含みうるが、等価は物理量で判定する。
    assert mm(25.4) == pt(72)
    assert hash(mm(25.4)) == hash(pt(72))
    assert len({mm(25.4), pt(72)}) == 1


def test_equality_is_consistent_with_ordering() -> None:
    # 等しい 2 値はどちら向きにも「より小さい」にならない。
    a, b = mm(25.4), pt(72)
    assert not a < b and not b < a
    assert a <= b <= a
    assert a >= b >= a


def test_mixed_unit_sort_and_max_use_physical_size() -> None:
    lengths = [mm(10), pt(20), mm(5), pt(72)]
    assert sorted(lengths) == [mm(5), pt(20), mm(10), pt(72)]
    assert max(lengths) == mm(25.4)


def test_length_is_not_equal_to_non_length() -> None:
    assert mm(10) != 10
    assert pt(72) != "72pt"


def test_addition_of_many_lengths_accumulates() -> None:
    # 改ページ計算では複数の高さを足し込む。
    total = sum((pt(10), pt(20), pt(5)), pt(0))
    assert total.to_pt() == pytest.approx(35.0)
    assert not math.isnan(total.to_pt())


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_non_finite_lengths_are_rejected(value: float) -> None:
    # NaN は自分自身と等しくならず set / dict のキーとして壊れる。無限大も長さではない。
    with pytest.raises(ValueError, match="有限"):
        mm(value)


# --- 異常系(単位・型の取り違え) ------------------------------------------


def test_unknown_unit_is_rejected() -> None:
    from schemaxl.core.units import Length

    with pytest.raises(ValueError, match="未知の単位"):
        Length(10, "cm")


@pytest.mark.parametrize(
    "compare",
    [
        lambda a: a < 10,
        lambda a: a <= 10,
        lambda a: a > 10,
        lambda a: a >= 10,
        lambda a: a + 10,
    ],
)
def test_length_does_not_compare_or_add_with_bare_numbers(compare) -> None:
    # 単位のない数値との比較・加算は意味を持たないので TypeError(NotImplemented 経由)。
    with pytest.raises(TypeError):
        compare(mm(10))


def test_all_orderings_use_physical_size_across_units() -> None:
    assert pt(72) <= mm(26)
    assert mm(26) > pt(72)
    assert not mm(10) >= mm(20)
