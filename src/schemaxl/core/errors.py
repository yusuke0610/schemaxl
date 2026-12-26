"""レイアウトの診断(例外と警告)。

solver が「紙に収まらない」構成を検出したときの表現を集める。超過量や行番号を
構造化フィールドとして持たせ、呼び出し側・テストが数値で検証できるようにする。

- `LayoutError`:   そもそも解けない構成。送出する。
- `LayoutWarning`: 解けはしたが見切れる等の問題。**純データで、送出はしない。**
  solver は `PlacementPlan.warnings` に積むだけで、それをどう扱うか
  (`LayoutError` へ昇格させるか `warnings.warn` するか)は `Report.render` の
  `strict` が決める。静的検証(`schemaxl check`)も同じ構造体を使う想定。
- `SchemaxlWarning`: `warnings.warn` で送出するときのカテゴリ。
"""

from __future__ import annotations

from dataclasses import dataclass

# LayoutWarning.kind の値。
# - overflow:  意図せず見切れる(Shrink の下限でも収まらない等)。strict で LayoutError になる。
# - truncated: Truncate を宣言した列で切り詰めが起きた。宣言どおりの結果なので strict でも
#              止めず、常に SchemaxlWarning で通知する(黙って情報を落とさない)。
# - narrow_margin: 用紙の端に近すぎて、プリンタ・複合機によっては印字が欠ける。欠けるかは
#              機種しだい(フチなし印刷や PDF なら問題ない)なので、strict でも止めずに通知する。
WARNING_OVERFLOW = "overflow"
WARNING_TRUNCATED = "truncated"
WARNING_NARROW_MARGIN = "narrow_margin"
# 以下は静的検証(`schemaxl check`)だけが出す種別。
# - layout_error: 最悪ケースで solver が LayoutError を送出する(列幅・行高がページに収まらない)。
# - unbounded:    上限(max_length)が無く、最悪ケースを作れないので検証できない列。
# - no_layout:    Layout が付いておらず列にならないフィールド(意図的か確認したい)。
WARNING_LAYOUT_ERROR = "layout_error"
WARNING_UNBOUNDED = "unbounded"
WARNING_NO_LAYOUT = "no_layout"
# 以下は実データの事前検査(`schemaxl.profile`)だけが出す種別。
# - invalid:    行モデルの検証エラー(max_length を超える等)。
# - unwritable: 検証は通るが、セルに書けない値(NaN・制御文字等)。
WARNING_INVALID = "invalid"
WARNING_UNWRITABLE = "unwritable"
# 以下は DB の列の長さとの突き合わせ(`schemaxl.check_db`)だけが出す種別。
# - db_longer:     DB の列に、max_length より長い値が入りうる。
# - db_undeclared: DB の列には上限があるのに、max_length が宣言されていない。
# - db_not_found:  対応する DB の列が見つからず、突き合わせていない。
WARNING_DB_LONGER = "db_longer"
WARNING_DB_UNDECLARED = "db_undeclared"
WARNING_DB_NOT_FOUND = "db_not_found"

# strict でも LayoutError へ昇格させない種別。利用者が明示的に選んだ結果か、
# 問題になるかが印刷する環境しだいで、solver には判断できないものだけを入れる。
NON_BLOCKING_WARNING_KINDS = frozenset({WARNING_TRUNCATED, WARNING_NARROW_MARGIN})


class LayoutError(Exception):
    """レイアウトがページに収まらないことを表す。

    - overage_pt: 印字可能領域をどれだけ超過したか(pt)。
    - row:        原因となった行番号(0 始まり。行に紐づく場合のみ)。
    """

    def __init__(
        self,
        message: str,
        *,
        overage_pt: float | None = None,
        row: int | None = None,
    ) -> None:
        super().__init__(message)
        self.overage_pt = overage_pt
        self.row = row


@dataclass(frozen=True)
class LayoutWarning:
    """レイアウト上の警告。送出しない純データ。

    `PlacementPlan` に載せて直列化されるため、標準型だけで構成する。

    `message` にセルの値は載せない。例外や警告はログに残りやすく、帳票の個人情報が
    漏れるため。原因のセルは座標・フィールド名・超過量で特定する(`describe`)。

    - kind:       警告の種別(`WARNING_OVERFLOW` 等)。機械的な分岐に使う。
    - field_name: 原因となったモデルのフィールド名。
    - row / col:  シート座標(1 始まり)。位置が特定できる場合のみ。
    - overage_pt: 割り当て幅をどれだけ超過したか(pt)。
    """

    message: str
    kind: str
    field_name: str | None = None
    row: int | None = None
    col: int | None = None
    overage_pt: float | None = None

    def describe(self) -> str:
        """場所と超過量を添えた 1 行の説明。例外・警告の文面に使う。"""
        place = " / ".join(
            part
            for part in (
                f"行 {self.row}" if self.row is not None else "",
                f"列 {self.col}" if self.col is not None else "",
            )
            if part
        )
        if self.field_name is not None:
            place += f"({self.field_name})"
        overage = f"({self.overage_pt:.1f}pt 超過)" if self.overage_pt is not None else ""
        return f"{place}: {self.message}{overage}" if place else f"{self.message}{overage}"


class SchemaxlWarning(UserWarning):
    """`warnings.warn` で送出するときのカテゴリ。

    利用側が `warnings.filterwarnings` で schemaxl の警告だけを選別できるように
    独自カテゴリにしてある。
    """
