#!/bin/zsh
# Daily run for launchd (~/Library/LaunchAgents/uk.kakapatel.jobbot.daily.plist): find, screen, tailor and pick jobs,
# then apply unattended to the best route-able ones (morning: up to 8; afternoon: up to the daily cap). Output goes to data/launchd.log.
# Stop all sending at any time with: touch ~/job-bot/data/STOP
set -u
cd "$HOME/job-bot" || exit 1
export PATH="/opt/homebrew/bin:/usr/bin:/bin"
export DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib
echo "=== $(date '+%Y-%m-%d %H:%M') daily start"
uv run jobbot daily
# Two runs a day (launchd 09:00 and 14:30): the morning sends at most 8, the afternoon tops up to the daily cap, so the
# day's applications are spread out rather than sent in one burst.
if [ "$(date +%H)" -lt 12 ]; then MAX="--max 8"; else MAX=""; fi
echo "=== $(date '+%H:%M') apply --auto $MAX"
uv run jobbot apply --auto ${=MAX}
echo "=== $(date '+%H:%M') done"
