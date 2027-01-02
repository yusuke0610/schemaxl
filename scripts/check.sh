#!/usr/bin/env bash
# PR を出す前の検査。CI(.github/workflows/ci.yml)の test ジョブと同じ内容を、1 つの終了コードで返す。
# ci.yml の検査を変えたら、ここも直す。
set -euo pipefail
cd "$(dirname "$0")/.."

# venv を有効にし忘れても、CI と同じ版の入った .venv を使う。
python=python
if [ -z "${VIRTUAL_ENV:-}" ] && [ -x .venv/bin/python ]; then
  python=.venv/bin/python
fi

# venv の editable のインストール元が別のフォルダ(git worktree の元など)でも、このフォルダのコードを検査する。
export PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"

step() {
  echo "==> $*"
  "$python" -m "$@" || { echo "失敗: $*" >&2; exit 1; }
}

step ruff check .
step ruff format --check .
step mypy
# CI の Python 3.10 のジョブの代わり。新しい Python では通り、3.10 だけで落ちることがある。
step mypy --python-version 3.10
step pytest -q --cov --cov-report=
step coverage report --fail-under=90
step coverage report --include='*/schemaxl/core/*' --fail-under=95
step coverage report --include='*/schemaxl/backends/*' --fail-under=85
step schemaxl check examples.allergy_report:AllergyReport
echo "すべて通った: $(git rev-parse --short HEAD)$([ -z "$(git status --porcelain)" ] || echo ' + 未コミットの変更')"
