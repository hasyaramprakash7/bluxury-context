#!/bin/sh
# Runs a bluxury-context script with the first Python 3.10+ found (python3 on macOS/Linux, python or py on Windows).
for p in python3 python py; do
  if "$p" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
    exec "$p" "$@"
  fi
done
echo "bluxury-context: Python 3.10 or newer was not found (install it from python.org)" >&2
exit 0
