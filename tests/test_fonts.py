"""実フォントの計測器のテスト。

環境に入っているフォントには頼らず、幅の分かっている小さなフォントをその場で作る。
"""

import builtins
import warnings
from pathlib import Path

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont

from schemaxl import FontMetricsMeasurer
from schemaxl.core.errors import SchemaxlWarning
from schemaxl.core.overflow import default_measure


def _build(path, widths: dict[str, int], *, units_per_em: int = 1000) -> str:
    """文字 → 送り幅(フォント単位)だけを持つ TrueType フォントを書き出す。"""
    names = {ch: f"g{ord(ch):04X}" for ch in widths}
    builder = FontBuilder(units_per_em, isTTF=True)
    builder.setupGlyphOrder([".notdef", *names.values()])
    builder.setupCharacterMap({ord(ch): name for ch, name in names.items()})
    empty = TTGlyphPen(None).glyph()
    builder.setupGlyf(dict.fromkeys([".notdef", *names.values()], empty))
    metrics = {name: (widths[ch], 0) for ch, name in names.items()}
    builder.setupHorizontalMetrics({".notdef": (500, 0), **metrics})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupPost()
    builder.save(path)
    return str(path)


def test_each_character_is_measured_by_its_own_advance(tmp_path) -> None:
    measure = FontMetricsMeasurer(_build(tmp_path / "a.ttf", {"i": 250, "W": 900}))
    assert measure("iW", 10) == pytest.approx(2.5 + 9.0)
    assert measure("", 10) == 0


def test_advances_are_scaled_by_the_units_of_the_font(tmp_path) -> None:
    measure = FontMetricsMeasurer(_build(tmp_path / "a.ttf", {"0": 1038}, units_per_em=2048))
    assert measure("00", 11) == pytest.approx(2 * 11 * 1038 / 2048)


def test_fonts_are_searched_in_the_given_order(tmp_path) -> None:
    latin = _build(tmp_path / "latin.ttf", {"a": 400})
    japanese = _build(tmp_path / "japanese.ttf", {"a": 600, "あ": 950})
    assert FontMetricsMeasurer(latin, japanese)("aあ", 10) == pytest.approx(4 + 9.5)
    assert FontMetricsMeasurer(japanese, latin)("aあ", 10) == pytest.approx(6 + 9.5)


def test_characters_missing_from_every_font_use_the_approximation(tmp_path) -> None:
    measure = FontMetricsMeasurer(_build(tmp_path / "a.ttf", {"a": 400}))
    assert measure("a漢b", 10) == pytest.approx(4 + default_measure("漢b", 10))


def test_a_face_of_a_collection_is_chosen_by_number(tmp_path) -> None:
    collection = TTCollection()
    collection.fonts = [
        TTFont(_build(tmp_path / f"{width}.ttf", {"a": width})) for width in (400, 700)
    ]
    path = tmp_path / "both.ttc"
    collection.save(path)
    assert FontMetricsMeasurer(path)("a", 10) == pytest.approx(4)
    assert FontMetricsMeasurer((path, 1))("a", 10) == pytest.approx(7)
    with pytest.raises(ValueError, match=r"both\.ttc"):
        FontMetricsMeasurer((path, 2))


def test_a_missing_font_is_reported_and_replaced_by_the_approximation(tmp_path) -> None:
    with pytest.warns(SchemaxlWarning, match=r"nowhere\.ttf"):
        measure = FontMetricsMeasurer(tmp_path / "nowhere.ttf")
    assert measure("aあ", 10) == default_measure("aあ", 10)


def test_a_file_that_is_not_a_font_is_rejected(tmp_path) -> None:
    path = tmp_path / "broken.ttf"
    path.write_bytes(b"not a font")
    with pytest.raises(ValueError, match=r"broken\.ttf"):
        FontMetricsMeasurer(path)


def test_a_font_without_a_unicode_table_is_rejected(tmp_path) -> None:
    path = _build(tmp_path / "symbol.ttf", {"a": 400})
    font = TTFont(path)
    font["cmap"].tables = []
    font.save(path)
    with pytest.raises(ValueError, match="文字表"):
        FontMetricsMeasurer(path)


def _drop_table(font: TTFont) -> None:
    del font["hmtx"]


def _drop_glyph_metrics(font: TTFont) -> None:
    # 文字表が、存在しないグリフ(番号 9999)を指す。
    for table in font["cmap"].tables:
        table.cmap = {ord("a"): "glyph09999"}


def _zero_units_per_em(font: TTFont) -> None:
    font["head"].unitsPerEm = 0


@pytest.mark.parametrize("damage", [_drop_table, _drop_glyph_metrics, _zero_units_per_em])
def test_a_damaged_font_is_rejected_with_its_path(tmp_path, damage) -> None:
    font = TTFont(_build(tmp_path / "ok.ttf", {"a": 400}))
    damage(font)
    font.save(tmp_path / "damaged.ttf")
    with pytest.raises(ValueError, match=r"damaged\.ttf"):
        FontMetricsMeasurer(tmp_path / "damaged.ttf")


def test_a_font_with_an_empty_character_table_is_rejected(tmp_path) -> None:
    # 1 文字も測れず、すべて近似になる。黙って受け付けると、渡した意味が無いことに気づけない。
    font = TTFont(_build(tmp_path / "ok.ttf", {"a": 400}))
    for table in font["cmap"].tables:
        table.cmap = {}
    font.save(tmp_path / "empty.ttf")
    with pytest.raises(ValueError, match=r"empty\.ttf"):
        FontMetricsMeasurer(tmp_path / "empty.ttf")


@pytest.mark.parametrize("size", [0, 3, 20, 200, 300])
def test_a_truncated_font_is_rejected_with_its_path(tmp_path, size) -> None:
    whole = Path(_build(tmp_path / "ok.ttf", {"a": 400})).read_bytes()
    assert size < len(whole)
    (tmp_path / "cut.ttf").write_bytes(whole[:size])
    with pytest.raises(ValueError, match=r"cut\.ttf"):
        FontMetricsMeasurer(tmp_path / "cut.ttf")


def test_a_path_that_cannot_be_opened_keeps_its_own_error(tmp_path) -> None:
    # 中身ではなく開けないことが原因なので、ValueError にはしない。
    with pytest.raises(OSError):
        FontMetricsMeasurer(tmp_path)


def test_at_least_one_font_is_required() -> None:
    with pytest.raises(ValueError, match="1 つ以上"):
        FontMetricsMeasurer()


def test_the_extra_to_install_is_named_when_fonttools_is_missing(tmp_path, monkeypatch) -> None:
    real_import = builtins.__import__

    def without_fonttools(name, *args, **kwargs):
        if name.startswith("fontTools"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_fonttools)
    with pytest.raises(ImportError, match=r"schemaxl\[fonts\]"):
        FontMetricsMeasurer(tmp_path / "a.ttf")


def test_narrow_letters_get_a_narrower_column_than_wide_ones(tmp_path) -> None:
    from typing import Annotated

    from pydantic import BaseModel

    from schemaxl import A4, Layout, Report, Table

    class Row(BaseModel):
        narrow: Annotated[str, Layout(header="i")]
        wide: Annotated[str, Layout(header="W")]

    class Letters(Report[Row]):
        page = A4()
        body = Table()

    path = _build(tmp_path / "a.ttf", {"i": 230, "W": 890})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        plan = Letters.plan([("i" * 10, "W" * 10)], measure=FontMetricsMeasurer(path))
    assert plan.column_widths[1] < plan.column_widths[2] / 2
