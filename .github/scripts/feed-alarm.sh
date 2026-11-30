#!/bin/bash
# Opens one issue, assigned to the repository's owner, when the published records are two days old, and closes it
# when they are current again. Prints the age in hours. Called by both workflows, so the alarm does not depend on
# the records job itself being started.
set -u
dir=$(mktemp -d)
gh release download records --pattern manifest.json --dir "$dir" >/dev/null 2>&1 || true
age=$(python3 - "$dir/manifest.json" <<'PY'
import datetime, json, sys
try:
    fetched = datetime.datetime.fromisoformat(json.load(open(sys.argv[1]))["fetched"].replace("Z", "+00:00"))
    print(int((datetime.datetime.now(datetime.timezone.utc) - fetched).total_seconds() // 3600))
except Exception:
    print(99999)
PY
)
title="The records feed is behind"
open=$(gh issue list --state open --search "\"$title\" in:title" --json number --jq '.[0].number // empty')
run="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
if [ "$age" -ge "${BEHIND_HOURS:-48}" ]; then
  note="The published records are $age hours old: $run. Released Civic apps keep the records they have and say how old they are. If the records workflow has recent failed runs, its log names the step that failed; a publisher refusing the runner clears on its own, a check in publish.py refusing the build does not. If it has no recent runs at all, its schedule is not being started: disable and enable the workflow in the Actions tab."
  if [ -n "$open" ]; then gh issue comment "$open" --body "$note" >&2
  else gh issue create --title "$title" --body "$note" --assignee "$GITHUB_REPOSITORY_OWNER" >&2 || gh issue create --title "$title" --body "$note" >&2; fi
elif [ -n "$open" ]; then
  gh issue close "$open" --comment "Current again: the published records are $age hours old. $run" >&2
fi
echo "$age"
