#!/usr/bin/env bash
# Publish the rhetra wheel + sdist to public PyPI.
#
# Phase 14 / Subtask O — public alpha release. ONLY run after the
# Subtask N dogfood week has passed (weekly-report.md → ✅ SHIP).
#
# Prereqs:
#   • Real PyPI account at https://pypi.org/manage/account/
#   • API token saved as TWINE_PASSWORD (TWINE_USERNAME=__token__)
#   • The `rhetra` name reserved on PyPI (placeholder 0.0.0 if needed)
#   • Run from rhetra-python repo root with the venv active
#   • Wheel + sdist must build clean and twine check must pass
#
# After publish: the README still requires --pre because 0.1.0a1 is an
# alpha. Public stable (0.1.0 without --pre) ships in Phase 14B.
#
# Verify with:
#   pip install --pre rhetra==0.1.0a1
#
set -euo pipefail

if [[ "${TWINE_USERNAME:-}" != "__token__" ]]; then
  echo "TWINE_USERNAME must be __token__ for PyPI"
  exit 2
fi
if [[ -z "${TWINE_PASSWORD:-}" ]]; then
  echo "TWINE_PASSWORD must be set to your PyPI API token"
  exit 2
fi

# Always rebuild fresh — never upload stale artifacts.
rm -rf build dist *.egg-info
python -m build

# Lint metadata first.
python -m twine check dist/*

# Upload to public PyPI.
python -m twine upload dist/*

cat <<EOF

Done. Verify with:

  pip install --pre rhetra==0.1.0a1

Notes:
  - The --pre flag is required because 0.1.0a1 is an alpha.
  - Drop --pre when 0.1.0 (no suffix) ships in Phase 14B.
EOF
