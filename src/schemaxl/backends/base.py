"""バックエンドの共通インターフェース。

バックエンドは `PlacementPlan` を受け取り、物理ファイルへ機械的に写すだけの
副作用の境界。レイアウト判断(幅・高さ・改ページ・シート名)はすべて solver が
plan に載せ済みという前提に立つ。ここは出力ライブラリに依存しない(openpyxl や
reportlab を import しない)。
"""

from __future__ import annotations

import os
from typing import Protocol

from schemaxl.core.plan import PlacementPlan

# 書き出し先のパス。str と os.PathLike(pathlib.Path 等)の両方を受け付ける。
StrPath = str | os.PathLike[str]


class Backend(Protocol):
    """`PlacementPlan` を `path` へ書き出すバックエンド。

    各ページで繰り返すのは `plan.header_first_row` から `plan.header_rows` 行。表の前に
    ブロックがあると 1 行目からではないので、1 行目と決め打ちしない。

    plan の長さはすべて pt。出力先に固有の単位があれば、バックエンドが変換する。

    出力先が文字の折り返しや数値の書式化をしないなら、`CellPlacement.lines` の行をそのまま描く。
    """

    def write(self, plan: PlacementPlan, path: StrPath) -> None: ...
