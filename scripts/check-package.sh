#!/usr/bin/env bash
set -euo pipefail
out=$(mktemp -d "${TMPDIR:-/tmp}/monarch-package.XXXXXXXX")
echo "Package directory: $out"
uv build --out-dir "$out"
uv run --frozen twine check --strict "$out"/*.whl "$out"/*.tar.gz
uv export --frozen --no-dev --no-emit-project --no-hashes > "$out/constraints.txt"
version=$(uv run --frozen python -c 'from monarch_cli import __version__; print(__version__)')
python=$(uv run --frozen python -c 'import sys; print(sys.executable)')
cd "$out"
export CODEX_HOME="$out/codex" CLAUDE_CONFIG_DIR="$out/claude" MONARCH_CONFIG_DIR="$out/config"
unset MONARCH_HOOKS_ENABLED MONARCH_HOOKS_DISABLED
for artifact in "monarch_cli_axi-$version-py3-none-any.whl" "monarch_cli_axi-$version.tar.gz"; do
    envdir="$out/$artifact.env"
    uv venv --python "$python" "$envdir"
    uv pip install --python "$envdir/bin/python" -c constraints.txt "./$artifact"
    "$envdir/bin/python" -c 'import importlib.metadata as m, monarch_cli; assert m.version("monarch-cli-axi") == monarch_cli.__version__'
    "$envdir/bin/monarch" --version | grep -F "$version"
    "$envdir/bin/monarch" transactions bulk-delete --help >/dev/null
    test ! -e "$CODEX_HOME/hooks.json"
    test ! -e "$CLAUDE_CONFIG_DIR/settings.json"
done
