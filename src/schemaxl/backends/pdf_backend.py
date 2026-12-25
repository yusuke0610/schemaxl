"""PDF バックエンド(optional extra: `pip install "schemaxl[pdf]"`)。

PlacementPlan を受け取り、reportlab で PDF を直接描く。表計算ソフトを通さないので、
改ページの位置や文字の折り返しは solver が決めたとおりになる。

openpyxl バックエンドと同じく、レイアウト判断は一切行わない。折り返した後の行も表示書式を
適用した文字も、plan の `CellPlacement.lines` にあるものをそのまま描く。
"""

from __future__ import annotations

import hashlib
import os
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from schemaxl.backends.base import StrPath
from schemaxl.core.errors import WARNING_OVERFLOW, LayoutError
from schemaxl.core.overflow import DEFAULT_FONT_PT, default_measure
from schemaxl.core.page import parse_page_text
from schemaxl.core.plan import CellPlacement, CellRange, PageSetup, PlacementPlan
from schemaxl.core.style import DEFAULT_LINE_HEIGHT, HorizontalAlign
from schemaxl.fonts import FontSource

# 罫線の太さ pt。Excel の線種の、紙に印刷したときの太さに合わせる。
BORDER_WIDTHS_PT = {"hair": 0.25, "thin": 0.5, "medium": 1.5}

# セルの左右の余白 pt。Excel は 96dpi で 2px ずつ空ける。
_PADDING_PT = 1.5

# 行の中央から文字の基準線までの距離(フォントサイズ比)。和文フォントの文字の枠
# (基準線の上 0.88em、下 0.12em)が行の中央に来るようにする。
_BASELINE_OFFSET = 0.38

# 太字は、文字の輪郭にこの太さ(フォントサイズ比)の線を重ねて描く。文字の幅は変わらない。
_BOLD_STROKE = 0.03

# 幅の比較で、計算の丸め誤差を「入らない」と判定しないための許容量 pt。
_TOLERANCE_PT = 0.01

# reportlab のフォントと、それで描く文字列の組。
_Run = tuple[Any, str]


def _cell_name(cell: CellPlacement) -> str:
    return f"行 {cell.row} / 列 {cell.col}"


def _require_reportlab() -> None:
    try:
        import reportlab  # noqa: F401
    except ImportError as error:
        raise ImportError(
            'PdfBackend には reportlab が要る: pip install "schemaxl[pdf]"'
        ) from error


def _load_font(path: StrPath, number: int) -> Any:
    """フォントファイルを読み、reportlab に登録する。"""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFError, TTFont

    # reportlab は、名前か書体名が登録済みのものと同じだと、新しいフォントを黙って捨てる。
    # 書体が違えば別の名前になるよう、ファイルの内容と書体の番号から名前を作る。
    with open(path, "rb") as file:
        identity = f"{hashlib.sha256(file.read()).hexdigest()[:12]}-{number}"
    name = f"schemaxl-{identity}"
    if name in pdfmetrics.getRegisteredFontNames():
        return pdfmetrics.getFont(name)
    try:
        font = TTFont(name, os.fspath(path), subfontIndex=number)
    except TTFError as error:
        raise ValueError(
            f"PDF に埋め込めないフォント: {os.fspath(path)}({error})。"
            "TrueType 形式のフォントだけを使える(OpenType の CFF 形式は使えない)"
        ) from error
    font.face.name += f"-{identity}".encode()
    pdfmetrics.registerFont(font)
    return font


def _is_ignorable(char: str) -> bool:
    """字形が無くても、落としてよい文字か(異体字セレクタや、改行などの制御文字)。"""
    return (
        "\ufe00" <= char <= "\ufe0f"
        or "\U000e0100" <= char <= "\U000e01ef"
        or unicodedata.category(char) in ("Cc", "Cf")
    )


def _compose(text: str) -> str:
    """「か + 濁点」のように分かれた文字を 1 文字にまとめる。タブは空白にする。

    文字列全体を NFC にすると、人名の異体字(U+FA19 の「神」など)が別の字に変わるので、
    結合文字だけを直前の文字とまとめる。
    """
    composed: list[str] = []
    for char in text.replace("\t", " "):
        if composed and unicodedata.combining(char):
            pair = unicodedata.normalize("NFC", composed[-1] + char)
            if len(pair) == 1:
                composed[-1] = pair
                continue
        composed.append(char)
    return "".join(composed)


class PdfBackend:
    """PDF を書き出す `Backend` 実装。`render(..., backend=PdfBackend("fonts/ipaexg.ttf"))`。

    フォントファイルは **1 つ以上要る**。文字ごとに、先に渡したものから順に探し、使った文字だけを
    PDF に埋め込む(閲覧ソフトの備えるフォントに任せると、開く環境によっては文字が消える)。
    どのフォントにも無い文字は `ValueError`。`Table(font=...)` のフォント名は使わない。

    列幅を描くフォントに合わせるには、`measure` を渡す:
    `render(rows, "report.pdf", backend=pdf, measure=pdf.measure)`。
    """

    def __init__(self, *fonts: FontSource) -> None:
        if not fonts:
            raise ValueError("PDF に埋め込むフォントファイルを 1 つ以上指定する")
        _require_reportlab()
        sources = [source if isinstance(source, tuple) else (source, 0) for source in fonts]
        self._fonts = [_load_font(path, number) for path, number in sources]

    def measure(self, text: str, font_pt: float) -> float:
        """`text` をこのバックエンドで描いた幅 pt。`render` の `measure=` に渡せる。

        どのフォントにも無い文字は `default_measure` の近似で測る(書き出すときにエラーになる)。
        """
        runs, missing = self._runs(text)
        return _width(runs, font_pt) + default_measure(missing, font_pt)

    def write(self, plan: PlacementPlan, path: StrPath) -> None:
        """plan を path の PDF として書き出す。`plan.print_area` の中だけを描く。

        solver は収まると判断したのに、描くフォントでは入らない文字があれば `LayoutError`
        (ファイルは書き出さない)。
        """
        from reportlab.pdfgen.canvas import Canvas

        if plan.page is None:
            raise ValueError("PDF には用紙の設定が要る(plan.page が None)")
        page = plan.page
        canvas = Canvas(
            os.fspath(path),
            pagesize=(page.width_pt, page.height_pt),
            initialFontName=self._fonts[0].fontName,
        )
        canvas.setCreator("schemaxl")
        canvas.setTitle(plan.sheet_name or "")
        pages = _pages(plan)
        known = {(w.row, w.col) for w in plan.warnings if w.kind == WARNING_OVERFLOW}
        cells: dict[int, list[CellPlacement]] = {}
        for cell in plan.cells:
            cells.setdefault(cell.row, []).append(cell)
        for number, rows in enumerate(pages, start=1):
            for cell in self._draw_rows(canvas, plan, page, rows, cells):
                if (cell.row, cell.col) not in known:
                    raise LayoutError(
                        f"{_cell_name(cell)}: 文字が列幅に入らない。列幅を決めた文字幅の見積もりと、"
                        "描くフォントが違う(measure= に、この PdfBackend の measure を渡す)"
                    )
            self._draw_page_texts(canvas, page, number, len(pages))
            canvas.showPage()
        canvas.save()

    def _runs(self, text: str) -> tuple[list[_Run], str]:
        """`text` を、同じフォントで描ける部分に分ける。描けない文字は 2 つ目に集めて返す。"""
        runs: list[_Run] = []
        missing = ""
        for char in _compose(text):
            font = next((f for f in self._fonts if ord(char) in f.face.charToGlyph), None)
            if font is None:
                missing += "" if _is_ignorable(char) else char
            elif runs and runs[-1][0] is font:
                runs[-1] = (font, runs[-1][1] + char)
            else:
                runs.append((font, char))
        return runs, missing

    def _checked_runs(self, text: str, place: str) -> list[_Run]:
        runs, missing = self._runs(text)
        if missing:
            raise ValueError(
                f"{place}: フォントに無い文字 U+{ord(missing[0]):04X} を含む"
                "(この文字を持つフォントを PdfBackend に渡す)"
            )
        return runs

    def _draw_page_texts(self, canvas: Any, page: PageSetup, number: int, count: int) -> None:
        """ヘッダとフッタを、左右の余白の間の中央に描く。"""
        shown = {"page": str(number), "pages": str(count)}
        half_pt = DEFAULT_FONT_PT * DEFAULT_LINE_HEIGHT / 2
        center = (page.margin_left_pt + page.width_pt - page.margin_right_pt) / 2
        for name, template, middle in (
            ("header", page.header, page.height_pt - page.header_margin_pt - half_pt),
            ("footer", page.footer, page.footer_margin_pt + half_pt),
        ):
            if not template:
                continue
            text = "".join(
                literal + (shown[field] if field else "")
                for literal, field in parse_page_text(template)
            )
            runs = self._checked_runs(text, name)
            x = center - self.measure(text, DEFAULT_FONT_PT) / 2
            y = middle - _BASELINE_OFFSET * DEFAULT_FONT_PT
            _draw_text(canvas, runs, x, y, DEFAULT_FONT_PT)

    def _draw_rows(
        self,
        canvas: Any,
        plan: PlacementPlan,
        page: PageSetup,
        rows: Sequence[int],
        cells: Mapping[int, Sequence[CellPlacement]],
    ) -> list[CellPlacement]:
        """1 ページぶんの行を描き、文字が入りきらなかったセルを返す。"""
        lefts, x = {}, page.margin_left_pt
        area = _print_area(plan)
        for col in range(area.first_col, area.last_col + 1):
            lefts[col] = x
            x += plan.column_widths[col]
        tops, y = {}, page.height_pt - page.margin_top_pt
        for row in rows:
            tops[row] = y
            y -= plan.row_heights[row]
        placed = [
            (
                cell,
                lefts[cell.col],
                tops[cell.row],
                sum(plan.column_widths[cell.col + n] for n in range(cell.col_span)),
                sum(plan.row_heights[cell.row + n] for n in range(cell.row_span)),
            )
            for row in rows
            for cell in cells.get(row, ())
            if cell.col in lefts
        ]
        # 隣のセルの背景が文字や罫線に重ならないよう、背景 → 文字 → 罫線の順に描く。
        for cell, left, top, width, height in placed:
            if cell.background is not None:
                canvas.setFillColor(cell.background)
                canvas.rect(left, top - height, width, height, stroke=0, fill=1)
        canvas.setFillColor("#000000")
        canvas.setStrokeColor("#000000")
        clipped = [
            cell
            for cell, left, top, width, height in placed
            if not self._draw_cell_text(canvas, plan, cell, left, top, width, height)
        ]
        for cell, left, top, width, height in placed:
            if cell.border is not None:
                canvas.setLineWidth(BORDER_WIDTHS_PT[cell.border])
                canvas.rect(left, top - height, width, height, stroke=1, fill=0)
        return clipped

    def _draw_cell_text(
        self,
        canvas: Any,
        plan: PlacementPlan,
        cell: CellPlacement,
        left: float,
        top: float,
        width: float,
        height: float,
    ) -> bool:
        """セルの文字を描く。すべて入ったら True。"""
        if cell.lines is not None:
            lines = cell.lines
        elif cell.value is not None:
            lines = (str(cell.value),)
        else:
            return True
        for line in lines:
            self._checked_runs(line, _cell_name(cell))
        font_pt = cell.font_pt if cell.font_pt is not None else DEFAULT_FONT_PT
        room = width - 2 * _PADDING_PT
        fits = all(self.measure(line, font_pt) <= room + _TOLERANCE_PT for line in lines)
        if not fits and cell.value_kind != "text":
            # 途中で切れた数値は別の値に見えるので、Excel と同じく「#」で埋める。
            lines = ("#" * max(1, int(room / self.measure("#", font_pt))),)

        line_pt = font_pt * plan.line_height
        spare = height - line_pt * len(lines)
        y = top - {"top": 0.0, "center": spare / 2, "bottom": spare}[cell.valign]
        align = cell.align or _default_align(cell)
        canvas.saveState()
        if not fits:
            area = canvas.beginPath()
            area.rect(left, top - height, width, height)
            canvas.clipPath(area, stroke=0, fill=0)
        if cell.bold:
            canvas.setLineWidth(font_pt * _BOLD_STROKE)
        for line in lines:
            runs = self._checked_runs(line, _cell_name(cell))
            free = room - self.measure(line, font_pt)
            shift = {"left": 0.0, "center": free / 2, "right": free}[align]
            baseline = y - line_pt / 2 - _BASELINE_OFFSET * font_pt
            _draw_text(canvas, runs, left + _PADDING_PT + shift, baseline, font_pt, bold=cell.bold)
            y -= line_pt
        canvas.restoreState()
        return fits


def _width(runs: Iterable[_Run], font_pt: float) -> float:
    return sum(float(font.stringWidth(text, font_pt)) for font, text in runs)


def _draw_text(
    canvas: Any, runs: Iterable[_Run], x: float, y: float, font_pt: float, *, bold: bool = False
) -> None:
    for font, run in runs:
        text = canvas.beginText(x, y)
        text.setFont(font.fontName, font_pt)
        if bold:
            text.setTextRenderMode(2)
        text.textOut(run)
        canvas.drawText(text)
        x += _width([(font, run)], font_pt)


def _default_align(cell: CellPlacement) -> HorizontalAlign:
    """横位置の指定が無いときの、Excel と同じ既定(文字は左、論理値は中央、数値・日付は右)。"""
    if cell.value_kind == "text":
        return "left"
    return "center" if cell.value_kind == "bool" else "right"


def _print_area(plan: PlacementPlan) -> CellRange:
    """描く範囲。指定が無ければ、寸法の決まっている行と列のすべて。"""
    if plan.print_area is not None:
        return plan.print_area
    return CellRange(1, 1, max(plan.row_heights, default=0), max(plan.column_widths, default=0))


def _pages(plan: PlacementPlan) -> list[list[int]]:
    """ページごとの行番号。繰り返すヘッダより下から始まるページには、先頭にヘッダを入れる。"""
    first = plan.header_first_row
    header = list(range(first, first + plan.header_rows))
    starts = {page_break.before_row for page_break in plan.page_breaks}
    area = _print_area(plan)
    pages: list[list[int]] = []
    for row in range(area.first_row, area.last_row + 1):
        if row in starts or not pages:
            pages.append([*header] if header and row > header[-1] else [])
        pages[-1].append(row)
    return pages or [[]]
