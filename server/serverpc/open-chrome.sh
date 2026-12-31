#!/bin/bash
# taskbar button: open Chrome (the last used profile)
exec env -u FONTCONFIG_FILE google-chrome --user-data-dir=/data/chrome \
  --no-first-run --no-default-browser-check --password-store=basic \
  --disable-dev-shm-usage --no-sandbox --test-type --start-maximized "$@" >/dev/null 2>&1
