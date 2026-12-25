"""セル値の型と表示文字列。

モデルが `int` / `Decimal` / `date` と知っている値を、出力の一歩手前で `str()` して
捨てないための層。solver が 1 セルぶんの値を `CellValue` に変換し、

- plan に載せる値(`value` / `kind` / `number_format`)
- 幅計測に使う表示文字列(`display`)

を **同じ 1 か所で** 決める。計測と書き込みで見た目が食い違うと見切れるため、
「値 → 表示文字列」の変換はここ以外に持たない。

plan は `dataclasses.asdict` + `json.dumps` が通る純データに保つので、JSON が
そのまま表せない `Decimal` / `date` / `datetime` は文字列(ISO 8601)に符号化し、
`kind` で元の型を示す。元の型へ戻すのは backend の仕事(符号化の解読であって
レイアウト判断ではない)。

`number_format` は Excel の書式文字列のうち、表示文字列を確実に再現できるものだけを
受け付ける。再現できない書式を通すと幅の見積もりがずれ、見切れを保証できない。
"""

from __future__ import annotations

import math
import re
import string
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import MAX_EMAX, MIN_EMIN, ROUND_HALF_UP, Context, Decimal, Inexact
from typing import Any, Literal

# plan に載せる値の型。いずれも JSON がそのまま表せる。
PlanValue = str | int | float | bool | None

# plan 上の値の種別。backend はこれを見て元の型へ戻す。
ValueKind = Literal["text", "number", "decimal", "bool", "date", "datetime"]

# 数値書式: "0" / "0.00" / "#,##0" / "#,##0.00" / "0%" / "0.0%"。
_NUMBER_FORMAT = re.compile(r"(?P<int>#,##0|0)(?:\.(?P<dec>0+))?(?P<pct>%?)")

# xlsx の中身である XML 1.0 が許さない文字。書くと例外になるか、開けないファイルができる。
# タブ・改行・復帰は許される。
_UNSTORABLE_CHAR = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")

# 日付・時刻書式 → 表示文字列を作る関数。Excel の m / mm は文脈で「月」にも「分」にも
# なるため、汎用の解釈器は持たず、表示を確実に再現できる書式だけを列挙する。
_DATE_FORMATS: dict[str, Callable[[datetime], str]] = {
    "yyyy-mm-dd": lambda d: f"{d.year:04d}-{d.month:02d}-{d.day:02d}",
    "yyyy/mm/dd": lambda d: f"{d.year:04d}/{d.month:02d}/{d.day:02d}",
    "yyyy/m/d": lambda d: f"{d.year:04d}/{d.month}/{d.day}",
    "hh:mm": lambda d: f"{d.hour:02d}:{d.minute:02d}",
    "hh:mm:ss": lambda d: f"{d.hour:02d}:{d.minute:02d}:{d.second:02d}",
    "yyyy-mm-dd hh:mm": lambda d: f"{d.year:04d}{d:-%m-%d %H:%M}",
    "yyyy-mm-dd hh:mm:ss": lambda d: f"{d.year:04d}{d:-%m-%d %H:%M:%S}",
    "yyyy/mm/dd hh:mm": lambda d: f"{d.year:04d}{d:/%m/%d %H:%M}",
    "yyyy/mm/dd hh:mm:ss": lambda d: f"{d.year:04d}{d:/%m/%d %H:%M:%S}",
}

# 書式未指定の日付・日時に solver が与える既定の書式。backend の既定に任せない。
DEFAULT_DATE_FORMAT = "yyyy-mm-dd"
DEFAULT_DATETIME_FORMAT = "yyyy-mm-dd hh:mm:ss"

# 書式未指定の小数の表示桁。Excel の「標準」表示は有効桁が約 11 桁。
# これより長く見積もる分には列が広くなるだけで見切れない(安全側)。
_GENERAL_FLOAT_DIGITS = 11

# Excel の数値は倍精度で、有効桁は 15 桁。整数部がこれを超えると下の桁が失われる
# (17 桁の ID が別の番号になる)。
_EXCEL_MAX_DIGITS = 15

# 表示書式に書ける小数の桁数の上限。
_EXCEL_MAX_DECIMALS = 30

# 「標準」表示は整数部が 11 桁を超えると指数表記(4.90123E+12)に切り替わる。
_GENERAL_MAX_INTEGER_DIGITS = 11

# Excel の数値の範囲。外側は 0 に化けるか、保存できない。
_EXCEL_MIN_NUMBER = Decimal("2.2251E-308")
_EXCEL_MAX_NUMBER = Decimal("9.99999999999999E+307")

# Excel の日付の起点。これより前の日付はシリアル値で表せない。
_EXCEL_MIN_YEAR = 1900

# Excel の日時の上限。これを超える端数は、保存時の丸めで表せない日付(10000 年)になる。
_EXCEL_MAX_DATETIME = datetime.fromisoformat("9999-12-31T23:59:59")


class CellValueError(ValueError):
    """セルに書けない値。文面に値そのものは載せない。

    値の `__str__` などが送出する `ValueError` は文面に何が入るか分からないので、型で区別する。
    """


@dataclass(frozen=True)
class CellValue:
    """1 セルぶんの値。plan に載せる値と、幅計測に使う表示文字列の組。"""

    value: PlanValue
    kind: ValueKind
    number_format: str | None
    display: str
    # 数値・日付の代わりに書く文字列か。折り返しはできるが、切り詰めると別の番号や日付に見える。
    stands_for_number: bool = False

    @property
    def wrappable(self) -> bool:
        """Excel が折り返せる値か。数値・日付は折り返されず「###」になる。"""
        return self.kind == "text"

    @property
    def truncatable(self) -> bool:
        """`Truncate` で切り詰めてよい値か。もともと文字列だった値だけ。"""
        return self.kind == "text" and not self.stands_for_number


def check_number_format(number_format: str) -> None:
    """対応していない書式を ValueError にする(`Layout` の宣言時に呼ぶ)。"""
    if _is_number_format(number_format) or number_format in _DATE_FORMATS:
        return
    supported = ", ".join(["0", "0.00", "#,##0", "#,##0.00", "0%", "0.0%", *_DATE_FORMATS])
    raise ValueError(
        f"未対応の number_format: {number_format!r}"
        f"(表示幅を再現できる書式のみ受け付ける: {supported})"
    )


def _is_number_format(number_format: str) -> bool:
    return _NUMBER_FORMAT.fullmatch(number_format) is not None


def _format_number(value: float | Decimal, number_format: str) -> str:
    match = _NUMBER_FORMAT.fullmatch(number_format)
    assert match is not None  # check_number_format 済み
    decimals = len(match["dec"] or "")
    grouping = "," if match["int"] == "#,##0" else ""
    percent = match["pct"] == "%"
    # Excel と同じく 10 進で四捨五入する(2 進のまま丸めると 9.995 が "9.99" になり、
    # 実際の表示 "10.00" より短く見積もる)。呼び出し側の Decimal コンテキストには依存させない。
    number = _to_decimal(value)
    context = Context(prec=len(number.as_tuple().digits) + 400 + decimals, rounding=ROUND_HALF_UP)
    if percent:
        number = number.scaleb(2, context=context)
    number = number.quantize(Decimal(1).scaleb(-decimals, context=context), context=context)
    return f"{number:{grouping}.{decimals}f}" + ("%" if percent else "")


def _to_decimal(value: float | Decimal) -> Decimal:
    """数値を見た目どおりの 10 進数にする(float は最短の 10 進表現)。"""
    return Decimal(float.__repr__(value)) if isinstance(value, float) else Decimal(value)


def _round_to_excel_digits(value: float | Decimal) -> Decimal:
    context = Context(prec=_EXCEL_MAX_DIGITS, rounding=ROUND_HALF_UP)
    return context.plus(_to_decimal(value))


def _is_finite(value: float | Decimal) -> bool:
    # Decimal("1E309") は有限だが、float に直す math.isfinite では無限大と判定される。
    if isinstance(value, Decimal):
        return value.is_finite()
    return not isinstance(value, float) or math.isfinite(value)


def _in_excel_range(value: float | Decimal) -> bool:
    magnitude = _to_decimal(value).copy_abs()
    return magnitude == 0 or _EXCEL_MIN_NUMBER <= magnitude <= _EXCEL_MAX_NUMBER


def _general_number(value: float | Decimal) -> str:
    """書式未指定の数値の表示。Decimal の書き方(1E+5、1.500)ではなく値で決める。"""
    if isinstance(value, Decimal) and value == value.to_integral_value():
        return str(int(value))  # 桁数の多い値はここに来ない
    if isinstance(value, (float, Decimal)):
        return format(float(value), f".{_GENERAL_FLOAT_DIGITS}g")
    return str(value)


def _integer_digits(value: int | Decimal) -> int:
    """整数部の桁数。"""
    return len(str(abs(int(value))))


def _loses_integer_digits(value: int | Decimal) -> bool:
    """Excel の数値にすると整数部の桁が失われるか。末尾の 0 は有効桁に数えない。"""
    return len(str(abs(int(value))).rstrip("0")) > _EXCEL_MAX_DIGITS


def _plain_format(value: int | Decimal) -> str:
    """指数表記にさせない書式("0" / "0.00")。小数は有効 15 桁に収まる分だけ表示する。"""
    exponent = value.as_tuple().exponent if isinstance(value, Decimal) else 0
    decimals = -exponent if isinstance(exponent, int) else 0
    # 有効桁は、0 でない最初の桁から数える(0.00001234 の先頭の 0 は数えない)。
    first_digit = Decimal(value).adjusted() + 1
    decimals = max(0, min(decimals, _EXCEL_MAX_DIGITS - first_digit, _EXCEL_MAX_DECIMALS))
    return "0." + "0" * decimals if decimals else "0"


def _general_drops_digits(value: int | Decimal) -> bool:
    """正確に表示できる値なのに、「標準」表示だと下の桁が丸められるか(1234567890.12 など)。

    1 / 3 のように 15 桁でも表しきれない値は、どのみち丸めるので「標準」表示のままにする。
    """
    plain = _format_number(_round_to_excel_digits(value), _plain_format(value))
    return Decimal(plain) == value != Decimal(_general_number(value))


def _number_cell(raw: float | Decimal, number_format: str | None, field_name: str) -> CellValue:
    """数値を `CellValue` へ変換する。Excel が数値として保てない値は黙って壊さない。"""
    if number_format is not None:
        _check_kind(field_name, number_format, date_like=False)
    if not _is_finite(raw):
        raise CellValueError(
            f"{field_name}: NaN・無限大は Excel の数値として書けない(欠損値なら None を渡す)"
        )
    if not _in_excel_range(raw):
        text = float.__repr__(raw) if isinstance(raw, float) else str(Decimal(raw))
        return CellValue(text, "text", None, text, stands_for_number=True)
    if not isinstance(raw, float):
        if _loses_integer_digits(raw):
            text = (
                _format_number(raw, number_format)
                if number_format is not None
                else format(Decimal(raw), "f")
            )
            return CellValue(text, "text", None, text, stands_for_number=True)
        if number_format is None and (
            _integer_digits(raw) > _GENERAL_MAX_INTEGER_DIGITS or _general_drops_digits(raw)
        ):
            number_format = _plain_format(raw)
    # Excel は 15 桁に丸めた値を表示する。999999999999999.99 は 1 桁増えて表示される。
    display = (
        _format_number(_round_to_excel_digits(raw), number_format)
        if number_format
        else _general_number(raw)
    )
    if isinstance(raw, Decimal):
        return CellValue(str(raw), "decimal", number_format, display)
    return CellValue(raw, "number", number_format, display)


def _date_cell(raw: date, kind: Literal["date", "datetime"], fmt: str) -> CellValue:
    """日付・日時を `CellValue` へ変換する。Excel が表せない年は表示文字列のまま書く。"""
    # Excel の日時はタイムゾーンを持たないので naive のまま(date の時刻は 0:00)。
    as_datetime = raw if isinstance(raw, datetime) else datetime.combine(raw, time())
    display = _DATE_FORMATS[fmt](as_datetime)
    if raw.year < _EXCEL_MIN_YEAR or as_datetime > _EXCEL_MAX_DATETIME:
        return CellValue(display, "text", None, display, stands_for_number=True)
    return CellValue(raw.isoformat(), kind, fmt, display)


def _check_kind(field_name: str, number_format: str, *, date_like: bool) -> None:
    """値の種別と書式の種別(数値 / 日付)が噛み合わない宣言を ValueError にする。"""
    if date_like and number_format not in _DATE_FORMATS:
        raise CellValueError(f"{field_name}: 日付・時刻の値に数値書式 {number_format!r} は使えない")
    if not date_like and number_format in _DATE_FORMATS:
        raise CellValueError(f"{field_name}: 数値の値に日付書式 {number_format!r} は使えない")


def check_text(text: str, name: str) -> None:
    """Excel に書けない文字を含む文字列を ValueError にする。

    取り除くと値が変わったことに気づけないので、直すのは呼び出し側に任せる。
    文面には文字の番号だけを載せ、文字列そのものは載せない(ログへの漏れを防ぐ)。
    """
    found = _UNSTORABLE_CHAR.search(text)
    if found is not None:
        raise CellValueError(
            f"{name}: Excel に書けない文字(U+{ord(found.group()):04X})を"
            f" {found.start() + 1} 文字目に含む"
        )


def parse_template(text: str, fields: Mapping[str, str]) -> list[tuple[str, str | None]]:
    """差し込みのある文字列を「文字、その後ろの差し込み」の並びに分ける。

    `"{page} / {pages}"` → `[("", "page"), (" / ", "pages")]`。波かっこそのものは `{{` / `}}`。
    `fields` は使える差し込みと、その説明(文面に使う)。
    """
    try:
        parts = list(string.Formatter().parse(text))
    except ValueError as error:
        raise ValueError("波かっこの対応が取れていない(文字として書くなら {{ / }})") from error
    parsed: list[tuple[str, str | None]] = []
    for literal, name, spec, conversion in parts:
        if name is not None and (name not in fields or spec or conversion):
            allowed = " と ".join(f"{{{field}}}({meaning})" for field, meaning in fields.items())
            raise ValueError(f"差し込めるのは {allowed} だけ")
        parsed.append((literal, name))
    return parsed


# 合計を計算する桁数の上限。Excel の数値の範囲(E-308〜E+307)なら 1000 桁で足りる。
_TOTAL_MAX_DIGITS = 10_000


def total_of(values: Sequence[Any], field_name: str) -> int | float | Decimal:
    """列の値の合計。None は数えず、1 つも無ければ 0。

    小数は 10 進で足す(2 進のまま足すと 0.1 + 0.2 が 0.30000000000000004 になる)。
    """
    numbers = [value for value in values if value is not None]
    if any(isinstance(n, bool) or not isinstance(n, (int, float, Decimal)) for n in numbers):
        raise ValueError(f"{field_name}: total は数値の列だけに指定できる")
    if all(isinstance(number, int) for number in numbers):
        return sum(numbers)
    # 桁を落とさずに足す。桁数の上限を超える組み合わせは、誤った合計を書かずに止める。
    context = Context(prec=_TOTAL_MAX_DIGITS, Emax=MAX_EMAX, Emin=MIN_EMIN, traps=[Inexact])
    total = Decimal(0)
    try:
        for number in numbers:
            total = context.add(total, _to_decimal(number))
    except Inexact as error:
        raise CellValueError(
            f"{field_name}: 桁の差が大きすぎて、合計を正確に計算できない"
        ) from error
    if any(isinstance(n, Decimal) for n in numbers):
        return total
    # float の範囲を超えた合計は、無限大にせず 10 進で返す(末尾の 0 を並べず 1.8E+308 の形で)。
    return total.normalize(context) if math.isinf(float(total)) else float(total)


def _text_cell(text: str, field_name: str) -> CellValue:
    check_text(text, field_name)
    return CellValue(text, "text", None, text)


def to_cell_value(
    raw: Any, *, join: str, number_format: str | None, field_name: str = "?"
) -> CellValue:
    """モデルのフィールド値を `CellValue` へ変換する純粋関数。

    - None → 空セル
    - bool → Excel の論理値(表示 TRUE / FALSE)。int より先に判定する(bool は int の派生)
    - int / float → 数値、Decimal → 文字列に符号化した数値。NaN・無限大は ValueError。
      整数部が 15 桁を超える int / Decimal は Excel の数値では下の桁が失われるので文字列
    - datetime / date → ISO 8601 に符号化した日時・日付。書式未指定なら既定の書式を付ける。
      タイムゾーン付きの datetime は Excel が表せないので ValueError。1900 年より前は
      シリアル値で表せないので、書式適用後の文字列
    - list / tuple → `join` で結合した文字列
    - それ以外 → `str()` した文字列

    文字列が Excel に書けない文字(垂直タブ等の制御文字)を含めば ValueError。
    """
    if raw is None:
        return CellValue(None, "text", None, "")
    if isinstance(raw, bool):
        return CellValue(raw, "bool", None, "TRUE" if raw else "FALSE")
    if isinstance(raw, (int, float, Decimal)):
        return _number_cell(raw, number_format, field_name)
    if isinstance(raw, datetime):
        if raw.tzinfo is not None:
            raise CellValueError(
                f"{field_name}: タイムゾーン付きの datetime は Excel に書けない"
                "(naive な datetime へ変換して渡す)"
            )
        fmt = number_format if number_format is not None else DEFAULT_DATETIME_FORMAT
        _check_kind(field_name, fmt, date_like=True)
        return _date_cell(raw, "datetime", fmt)
    if isinstance(raw, date):
        fmt = number_format if number_format is not None else DEFAULT_DATE_FORMAT
        _check_kind(field_name, fmt, date_like=True)
        return _date_cell(raw, "date", fmt)
    if isinstance(raw, (list, tuple)):
        return _text_cell(join.join(str(item) for item in raw), field_name)
    return _text_cell(str(raw), field_name)
