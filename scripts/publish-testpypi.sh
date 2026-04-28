#!/usr/bin/env bash
# Publish the current rhetra wheel + sdist to TestPyPI.
#
# Phase 14 / Subtask D — TestPyPI ONLY. Public PyPI ships in Subtask O
# after the dogfood week passes.
#
# Prereqs:
#   • TestPyPI account + API token saved as TWINE_PASSWORD (TWINE_USERNAME=__token__)
#   • Run from the rhetra-python repo root, with the venv active
#   • dist/ should contain only the artifacts you intend to upload
#
# After upload, verify with:
#   pip install -i https://test.pypi.org/simple/ rhetra==0.1.0a1
#
set -euo pipefail

if [[ "${TWINE_USERNAME:-}" != "__token__" ]]; then
  echo "TWINE_USERNAME must be __token__ for TestPyPI"
  exit 2
fi
if [[ -z "${TWINE_PASSWORD:-}" ]]; then
  echo "TWINE_PASSWORD must be set to your TestPyPI API token"
  exit 2
fi

# Always rebuild fresh — never upload stale artifacts.
rm -rf build dist *.egg-info
python -m build

# Lint metadata first.
python -m twine check dist/*

# Upload to TestPyPI.
python -m twine upload --repository-url https://test.pypi.org/legacy/ dist/*

cat <<EOF

Done. Verify with:

  pip install -i https://test.pypi.org/simple/ \\
    --extra-index-url https://pypi.org/simple/ \\
    rhetra==0.1.0a1

The --extra-index-url is required because rhetra's runtime
dependencies (httpx, pydantic, opentelemetry-api) live on real PyPI,
not TestPyPI.
EOF
