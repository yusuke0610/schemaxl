"""コマンドラインインターフェース。

    schemaxl check myapp.reports:AllergyReport [--strict] [--format text|json]
    schemaxl docs myapp.reports:AllergyReport

検出は `core.check`、仕様書の組み立ては `core.docs` の純粋関数にあり、ここは対象の import と表示・終了コード
だけを受け持つ。終了コード:

- 0: 問題なし(warning のみで --strict なしを含む)
- 1: error がある、または --strict で warning がある(check のみ)
- 2: 使い方の誤り(対象を import できない、Report ではない、宣言が不完全等)
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from schemaxl.core.check import check, is_error
from schemaxl.core.docs import docs
from schemaxl.core.errors import LayoutError, LayoutWarning
from schemaxl.core.model import Report, Table
from schemaxl.core.page import Page

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2


def _load_report(target: str) -> type[Report[Any]]:
    """`module.path:ClassName` 形式の指定から Report サブクラスを取り出す。"""
    module_name, sep, attr_path = target.partition(":")
    if not sep or not module_name or not attr_path:
        raise ValueError(f"対象は 'module.path:ReportClass' の形式で指定する: {target!r}")
    # カレントディレクトリのモジュール(examples.allergy_report 等)も import できるようにする。
    if os.getcwd() not in sys.path:
        sys.path.insert(0, os.getcwd())
    obj: Any = importlib.import_module(module_name)
    for attr in attr_path.split("."):
        obj = getattr(obj, attr)
    if not (isinstance(obj, type) and issubclass(obj, Report)):
        raise TypeError(f"{target} は Report のサブクラスではない: {obj!r}")
    for name, kind in (("page", Page), ("body", Table)):
        if not isinstance(getattr(obj, name, None), kind):
            raise TypeError(f"{target} の {name} が {kind.__name__} として宣言されていない")
    return obj


def _severity(finding: LayoutWarning) -> str:
    return "error" if is_error(finding) else "warning"


def _render_text(target: str, findings: list[LayoutWarning]) -> str:
    lines = [target]
    for finding in findings:
        location = "".join(
            part
            for part in (
                f" 列 {finding.col}" if finding.col is not None else "",
                f" 行 {finding.row}" if finding.row is not None else "",
            )
        )
        lines.append(f"  {_severity(finding)} [{finding.kind}]{location}: {finding.message}")
    errors = sum(is_error(finding) for finding in findings)
    lines.append(f"{errors} error(s), {len(findings) - errors} warning(s)")
    return "\n".join(lines)


def _render_json(target: str, findings: list[LayoutWarning]) -> str:
    payload = {
        "target": target,
        "findings": [{"severity": _severity(f), **asdict(f)} for f in findings],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _load(args: argparse.Namespace) -> type[Report[Any]] | None:
    """対象の Report を読み込む。読み込めなければ理由を標準エラーへ出して None を返す。"""
    try:
        # 対象モジュールが import 時に print しても、標準出力(JSON)を壊さない。
        with contextlib.redirect_stdout(sys.stderr):
            return _load_report(args.target)
    except Exception as error:  # noqa: BLE001
        # 対象モジュールの import は任意のコードを実行するので、どんな例外も起こりうる
        # (SyntaxError 等)。素通しすると終了コード 1 になり「error あり」と区別できない。
        _print_error(args, error)
        return None


def _print_error(args: argparse.Namespace, error: Exception) -> None:
    print(f"schemaxl {args.command}: {type(error).__name__}: {error}", file=sys.stderr)


def _run_check(args: argparse.Namespace, report: type[Report[Any]]) -> tuple[str, int]:
    findings = check(report)
    render = _render_json if args.format == "json" else _render_text
    has_errors = any(is_error(finding) for finding in findings)
    failed = has_errors or (args.strict and findings)
    return render(args.target, findings) + "\n", EXIT_FINDINGS if failed else EXIT_OK


def _run_docs(args: argparse.Namespace, report: type[Report[Any]]) -> tuple[str, int]:
    return docs(report), EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="schemaxl", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    check_parser = commands.add_parser(
        "check",
        help="レンダリング前に、宣言だけから紙に収まらない構成を検出する",
        description="レンダリング前に、宣言だけから紙に収まらない構成を検出する。"
        "文字幅は既定の近似で測る。render に measure= を渡す帳票は、"
        "Python から check(..., measure=...) で検証する。",
    )
    check_parser.add_argument("target", help="検証する Report(例: myapp.reports:AllergyReport)")
    check_parser.add_argument(
        "--strict", action="store_true", help="warning も失敗(終了コード 1)として扱う"
    )
    check_parser.add_argument("--format", choices=("text", "json"), default="text")
    check_parser.set_defaults(run=_run_check)

    docs_parser = commands.add_parser(
        "docs", help="宣言から、帳票の仕様書(Markdown)を標準出力に書く"
    )
    docs_parser.add_argument("target", help="対象の Report(例: myapp.reports:AllergyReport)")
    docs_parser.set_defaults(run=_run_docs)

    args = parser.parse_args(argv)
    report = _load(args)
    if report is None:
        return EXIT_USAGE
    try:
        # 型注釈に書かれた検証関数も呼ばれるので、その print を結果に混ぜない。
        with contextlib.redirect_stdout(sys.stderr):
            result: tuple[str, int] = args.run(args, report)
    except (LayoutError, NameError, TypeError, ValueError) as error:
        # 行モデルを推論できない・型注釈の名前が見つからない・戦略の指定が不正など、宣言の誤り。
        _print_error(args, error)
        return EXIT_USAGE
    # 書き込みの失敗(文字コードの違いなど)は宣言の誤りではないので、上の except に含めない。
    output, exit_code = result
    print(output, end="")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
