#!/bin/sh
# Ask SQL installer for Linux and macOS.
#   curl -fsSL https://amirhsafaei2001.github.io/ask-sql/install.sh | sh
# Installs uv (a Python package manager) if needed, then Ask SQL in its own environment,
# and starts it. Nothing needs root. Remove it with: uv tool uninstall ask-sql
set -eu

main() {
    repo=https://github.com/amirhsafaei2001/ask-sql
    source=${ASK_SQL_SOURCE:-$repo/archive/refs/heads/main.zip}
    versions=${ASK_SQL_VERSIONS:-https://raw.githubusercontent.com/amirhsafaei2001/ask-sql/main/constraints.txt}

    PATH="$HOME/.local/bin:$PATH"
    if ! command -v uv >/dev/null 2>&1; then
        echo "Installing uv ..."
        curl -LsSf https://astral.sh/uv/install.sh | sh
    fi

    echo "Installing Ask SQL (the first time takes a few minutes) ..."
    uv tool install --python 3.12 --force --constraints "$versions" "ask-sql @ $source"
    uv tool update-shell >/dev/null 2>&1 || true

    echo
    echo "Done. Next time, open a new terminal and type: ask-sql"
    [ -n "${ASK_SQL_NO_START:-}" ] || "$(uv tool dir --bin)/ask-sql" </dev/null
}

# In a function, so a half-downloaded script does nothing.
main
