#!/bin/bash
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$(dirname "$0")/.." || exit 1
exec /usr/bin/arch -arm64 /bin/bash "./scripts/launch_dashboard.sh"
