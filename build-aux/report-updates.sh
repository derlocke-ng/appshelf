#!/usr/bin/env bash
# Only the monthly schedule writes issues. Manual runs show a summary.
set -euo pipefail
issues="repos/$GITHUB_REPOSITORY/issues"
title="AppShelf dependency updates"
marker="<!-- appshelf-dependency-report -->"
report=$(cat "$1")
existing=$(gh api --paginate "$issues?state=all&per_page=100" |
    jq -cs --arg marker "$marker" 'add | map(select(.user.login == "github-actions[bot]" and
       (.body // "" | startswith($marker)) and (has("pull_request") | not))) | first // {}')
number=$(jq -r '.number // empty' <<< "$existing")
state=$(jq -r '.state // empty' <<< "$existing")

if [[ -z "$report" ]]; then
    if [[ "$state" == open ]]; then
        gh api --silent -X PATCH "$issues/$number" -f state=closed -f body="$marker
All tracked dependencies are current."
    fi
    exit 0
fi

body="$marker
Newer stable versions are available. This monthly check does not change installed packages or publish releases.

$report"
if [[ -z "$number" ]]; then
    jq -n --arg title "$title" --arg body "$body" --arg owner "$GITHUB_REPOSITORY_OWNER" \
        '{title: $title, body: $body, assignees: [$owner]}' |
        gh api --silent -X POST "$issues" --input -
elif [[ "$(jq -r .body <<< "$existing")" != "$body" ]]; then
    gh api --silent -X PATCH "$issues/$number" -f state=open -f body="$body"
    if [[ "$state" == open ]]; then
        gh api --silent -X POST "$issues/$number/comments" -f body="The list of available updates has changed. See the table at the top of this issue."
    fi
fi
