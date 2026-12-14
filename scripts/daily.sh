#!/bin/zsh
# Daily run for launchd (~/Library/LaunchAgents/uk.kakapatel.jobbot.daily.plist): find, screen, tailor and pick jobs,
# then apply unattended to the best route-able ones until the daily cap. Output goes to data/launchd.log.
# Stop all sending at any time with: touch ~/job-bot/data/STOP
set -u
cd "$HOME/job-bot" || exit 1
export PATH="/opt/homebrew/bin:/usr/bin:/bin"
export DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib
echo "=== $(date '+%Y-%m-%d %H:%M') daily start"
uv run jobbot daily
echo "=== $(date '+%H:%M') apply --auto"
uv run jobbot apply --auto
echo "=== $(date '+%H:%M') done"
