#!/bin/bash
export OPEN_SHELF_LIVE_SHOWCASE=1
exec "$(dirname -- "${BASH_SOURCE[0]}")/run_macos.command" "$@"
