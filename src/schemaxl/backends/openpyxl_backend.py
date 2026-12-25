"""openpyxl バックエンド。

PlacementPlan を受け取り、openpyxl で .xlsx を書き出す。
ここが唯一の副作用境界であり、レイアウト判断は一切行わない
(用紙・余白・幅・高さ・改ページはすべて solver が決定済みの前提)。
pt で書かれた長さを Excel の単位へ変換するのは、ここの仕事。
"""

from __future__ import annotations

import re
from copy import copy
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.pagebreak import Break

from schemaxl.backends.base import StrPath
from schemaxl.core.page import parse_page_text
from schemaxl.core.plan import CellPlacement, CellRange, PageSetup, PlacementPlan
from schemaxl.core.style import check_font_name
from schemaxl.core.units import (
    pt_to_excel_column_width,
    pt_to_excel_margin,
    pt_to_excel_row_height,
)
from schemaxl.core.values import check_text

# 用紙の呼称 → OOXML の paperSize コード。Excel 固有の符号化であって
# レイアウト判断ではないため、backend 側に置く。
# B5 は JIS(182×257mm)。
PAPER_SIZE_CODES = {"Letter": 1, "A3": 8, "A4": 9, "B5": 13}

# ヘッダ / フッタの差し込み → Excel のコード。
_PAGE_FIELD_CODES = {"page": "&P", "pages": "&N"}

# openpyxl が保存時に短いコード("&P" など)へ置き換える文字列。"&" を "&&" にしても置き換わる。
_REWRITTEN_FIELD = re.compile(r"&\[(?:Tab|Pages?|Date|Path|Time|File|Picture)\]")

# Excel が保持できるヘッダ / フッタの長さ(位置を示す "&C" などのコードを含む)。
# 超えると、Excel がファイルを開くときに修復を求める。
MAX_HEADER_FOOTER_LENGTH = 255

# Excel のシート名の制約。Excel 固有の決まりなので backend 側で検査する。
MAX_SHEET_NAME_LENGTH = 31
_FORBIDDEN_SHEET_NAME_CHARS = frozenset("[]:*?/\\\t\n\r")


def _check_sheet_name(name: str) -> None:
    """Excel がシート名として受け付けない名前を ValueError にする。

    シート名にはクラス名や氏名が入りうるので、文面に名前そのものは載せない。
    """
    if not name or len(name) > MAX_SHEET_NAME_LENGTH:
        raise ValueError(f"シート名は 1〜{MAX_SHEET_NAME_LENGTH} 文字({len(name)} 文字だった)")
    for position, char in enumerate(name, start=1):
        if char in _FORBIDDEN_SHEET_NAME_CHARS:
            raise ValueError(f"シート名に使えない文字 {char!r} を {position} 文字目に含む")
    check_text(name, "シート名")
    if name.startswith("'") or name.endswith("'"):
        raise ValueError("シート名の先頭・末尾にアポストロフィは使えない")
    if name.lower() == "history":
        raise ValueError("シート名 History は Excel の予約語")


def _header_footer_code(text: str, name: str) -> str:
    """ヘッダ / フッタの文字列を Excel のコードへ写す。文字としての "&" は "&&" にする。"""
    check_text(text, name)
    code = ""
    for literal, field in parse_page_text(text):
        if code.endswith(("&P", "&N")) and re.match(r"[+-]\d", literal):
            # Excel は "&P-1" を「ページ番号 - 1」と解釈し、違う番号を印字する。
            # "&N"(総ページ数)も同じ書式を取る。
            raise ValueError(
                f"{name}: {{page}} / {{pages}} の直後に符号と数字は書けない(空白を挟む)"
            )
        if _REWRITTEN_FIELD.search(literal):
            raise ValueError(
                f"{name}: &[Page] や &[Date] の形は文字として書けない(& の後ろに空白を挟む)"
            )
        code += literal.replace("&", "&&") + (_PAGE_FIELD_CODES[field] if field else "")
    if len(code) + len("&C") > MAX_HEADER_FOOTER_LENGTH:
        raise ValueError(f"{name} が長すぎる(Excel の上限は {MAX_HEADER_FOOTER_LENGTH} 文字)")
    return code


def _apply_page_setup(worksheet: Any, page: PageSetup) -> None:
    """solver が決めた用紙・向き・余白をシートへ写す。"""
    code = PAPER_SIZE_CODES.get(page.paper)
    if code is None:
        raise ValueError(f"openpyxl バックエンドが知らない用紙: {page.paper!r}")
    worksheet.page_setup.paperSize = code
    worksheet.page_setup.orientation = page.orientation

    # OOXML のページ余白はインチ。
    margins = worksheet.page_margins
    margins.top = pt_to_excel_margin(page.margin_top_pt)
    margins.right = pt_to_excel_margin(page.margin_right_pt)
    margins.bottom = pt_to_excel_margin(page.margin_bottom_pt)
    margins.left = pt_to_excel_margin(page.margin_left_pt)
    # ヘッダ / フッタ領域も明示する。既定の 0.3 inch を残すと、solver が
    # 想定していない余白が本文の上下に入る。
    margins.header = pt_to_excel_margin(page.header_margin_pt)
    margins.footer = pt_to_excel_margin(page.footer_margin_pt)
    if page.header:
        worksheet.oddHeader.center.text = _header_footer_code(page.header, "header")
    if page.footer:
        worksheet.oddFooter.center.text = _header_footer_code(page.footer, "footer")


def _decode_value(cell: CellPlacement) -> Any:
    """plan 上で文字列に符号化された値を元の型へ戻す(Excel に数値・日付として書くため)。

    符号化の解読であってレイアウト判断ではない。表示書式は solver が決めた
    `number_format` をそのまま使う。
    """
    if cell.value is None or not isinstance(cell.value, str):
        return cell.value
    if cell.value_kind == "decimal":
        return Decimal(cell.value)
    if cell.value_kind == "datetime":
        return datetime.fromisoformat(cell.value)
    if cell.value_kind == "date":
        return date.fromisoformat(cell.value)
    return cell.value


def _keep_as_text(target: Any) -> None:
    """openpyxl が数式・エラー値と推測した文字列を、文字列のまま書かせる。

    openpyxl は "=1+1" を数式、"#N/A" をエラー値として書く。外部から受け取った値が数式として
    実行されるのを防ぐため、plan の文字列は常に文字列として扱う。quotePrefix は、Excel で
    そのセルを編集して確定したときに数式へ変わるのを防ぐ印(表示には影響しない)。
    """
    if isinstance(target.value, str) and target.data_type != "s":
        target.data_type = "s"
        target.quotePrefix = True


def _apply_style(target: Any, cell: CellPlacement) -> None:
    """plan の書式をセルへ写す。指定の無い項目には触れない。"""
    if cell.font_pt is not None or cell.font_name is not None or cell.bold:
        # 新しい Font を作るとフォント名が消えるので、今の設定を写して変える。
        font = copy(target.font)
        font.bold = cell.bold
        if cell.font_pt is not None:
            font.size = cell.font_pt
        if cell.font_name is not None:
            # 書けない文字があっても openpyxl は保存でき、開けないファイルになる。
            check_font_name(cell.font_name)
            font.name = cell.font_name
            # 標準フォントの属性を残すと、Excel は名前よりテーマのフォントを優先する。
            font.scheme = font.family = font.charset = None
        target.font = font
    target.alignment = Alignment(horizontal=cell.align, vertical=cell.valign, wrap_text=cell.wrap)
    if cell.background is not None:
        target.fill = PatternFill("solid", fgColor=cell.background.removeprefix("#"))
    if cell.border is not None:
        side = Side(style=cell.border)
        target.border = Border(left=side, right=side, top=side, bottom=side)


def _a1_range(area: CellRange) -> str:
    """CellRange を A1 記法("A1:C10")へ変換する。"""
    first = f"{get_column_letter(area.first_col)}{area.first_row}"
    last = f"{get_column_letter(area.last_col)}{area.last_row}"
    return f"{first}:{last}"


def write_xlsx(plan: PlacementPlan, path: StrPath) -> None:
    """PlacementPlan を path の .xlsx として書き出す。

    - sheet_name を反映(Excel のシート名制約に反すれば ValueError)
    - page(用紙・向き・余白)/ print_area を反映
    - column_widths / row_heights を Excel の単位へ変換して反映
    - CellPlacement を書き込み(値の型・表示書式・結合セル・フォント・配置・背景色・罫線を適用)
    - page_breaks / 印刷タイトル行(repeat_header)を反映
    """
    workbook = Workbook()
    worksheet = workbook.active

    if plan.sheet_name is not None:
        _check_sheet_name(plan.sheet_name)
        worksheet.title = plan.sheet_name

    if plan.page is not None:
        _apply_page_setup(worksheet, plan.page)

    for cell in plan.cells:
        value = _decode_value(cell)
        if isinstance(value, str):
            # solver も検査するが、plan は直接組み立てられるので、書く直前にも確かめる。
            check_text(value, f"セル {get_column_letter(cell.col)}{cell.row}")
        target = worksheet.cell(row=cell.row, column=cell.col, value=value)
        _keep_as_text(target)
        if cell.number_format is not None:
            target.number_format = cell.number_format
        # 結合より先に書式を付ける(openpyxl は結合時に左上のセルの罫線を外周へ広げる)。
        _apply_style(target, cell)
        if cell.row_span > 1 or cell.col_span > 1:
            worksheet.merge_cells(
                start_row=cell.row,
                start_column=cell.col,
                end_row=cell.row + cell.row_span - 1,
                end_column=cell.col + cell.col_span - 1,
            )

    for col, width in plan.column_widths.items():
        worksheet.column_dimensions[get_column_letter(col)].width = pt_to_excel_column_width(width)

    for row, height in plan.row_heights.items():
        worksheet.row_dimensions[row].height = pt_to_excel_row_height(height)

    # PageBreak.before_row は「その行の直前で改ページ」。openpyxl の Break(id=N) は
    # 「行 N の直後で改ページ」なので id = before_row - 1。
    for page_break in plan.page_breaks:
        worksheet.row_breaks.append(Break(id=page_break.before_row - 1))

    # 印刷タイトル行(各ページ先頭でヘッダを繰り返す)。
    if plan.header_rows > 0:
        first = plan.header_first_row
        worksheet.print_title_rows = f"{first}:{first + plan.header_rows - 1}"

    if plan.print_area is not None:
        worksheet.print_area = _a1_range(plan.print_area)

    workbook.save(path)


class OpenpyxlBackend:
    """openpyxl で .xlsx を書き出す `Backend` 実装。`Report.render` の既定。"""

    def write(self, plan: PlacementPlan, path: StrPath) -> None:
        write_xlsx(plan, path)
