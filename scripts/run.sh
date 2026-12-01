#!/bin/sh
# Runs a bluxury-context script: with the plugin's own Python when it is set up (fast: no probing), else with the
# first Python 3.10+ found (python3 on macOS/Linux, python or py on Windows).
case "$*" in
  *--setup*) ;; # setup may have to build that environment
  *)
    if [ -n "$CLAUDE_PLUGIN_DATA" ]; then
      for p in "$CLAUDE_PLUGIN_DATA/venv/Scripts/python.exe" "$CLAUDE_PLUGIN_DATA/venv/bin/python"; do
        if [ -x "$p" ] && ls "$CLAUDE_PLUGIN_DATA"/ready-* >/dev/null 2>&1; then exec "$p" "$@"; fi
      done
    fi ;;
esac
for p in python3 python py; do
  if "$p" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
    exec "$p" "$@"
  fi
done
echo "bluxury-context: Python 3.10 or newer was not found (install it from python.org)" >&2
exit 0
