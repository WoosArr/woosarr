#!/usr/bin/env bash
# Daily security update (security-updates.yml, plan P14-22): push HEAD as <branch>, open a pull
# request into <base>, wait for CI (backend, frontend, e2e, secret-scan: main requires them), merge
# it with a merge commit, fetch <base> and print the merge commit (now in this checkout, so it can
# be tagged). If CI fails, the pull request is closed and the branch deleted, so the next day's run
# starts clean; the failure is reported as an issue.
#
#   scripts/security-pr.sh <base> <branch> <title> <body-file>
#
# Needs GH_TOKEN (the GitHub App's token: a pull request opened with the workflow's own token
# would get no CI) and a checkout whose origin can be pushed to with it.
set -euo pipefail

base=$1 branch=$2 title=$3 body=$4
need="backend frontend e2e secret-scan"
run_url="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:-}/actions/runs/${GITHUB_RUN_ID:-}"

git push -q origin "HEAD:refs/heads/$branch"
url=$(gh pr create --base "$base" --head "$branch" --title "$title" --body-file "$body")
echo "pull request: $url" >&2

checks_pass() {
  local json ok n pending
  for _ in $(seq 1 90); do  # up to 45 minutes
    json=$(gh pr checks "$url" --json name,bucket 2>/dev/null) || true
    [ -n "$json" ] || json='[]'
    if jq -e 'any(.[]; .bucket == "fail" or .bucket == "cancel")' <<< "$json" > /dev/null; then
      jq -r '.[] | "\(.name): \(.bucket)"' <<< "$json" >&2
      return 1
    fi
    ok=1
    for n in $need; do
      jq -e --arg n "$n" 'any(.[]; .name == $n and .bucket == "pass")' <<< "$json" > /dev/null || ok=0
    done
    pending=$(jq '[.[] | select(.bucket == "pending")] | length' <<< "$json")
    if [ "$ok" = 1 ] && [ "$pending" = 0 ]; then
      return 0
    fi
    sleep 30
  done
  echo "checks didn't finish within 45 minutes" >&2
  return 1
}

if ! checks_pass; then
  gh pr close "$url" --comment "CI failed, so the security update closed this pull request: $run_url" >&2 || true
  gh api -X DELETE "repos/$GITHUB_REPOSITORY/git/refs/heads/$branch" > /dev/null 2>&1 || true
  echo "CI failed on $url" >&2
  exit 1
fi

# GitHub can take a moment to compute mergeability after the last check finishes.
for attempt in 1 2 3 4 5 6; do
  if gh pr merge "$url" --merge >&2; then
    break
  fi
  [ "$attempt" = 6 ] && { echo "couldn't merge $url" >&2; exit 1; }
  sleep 20
done
gh api -X DELETE "repos/$GITHUB_REPOSITORY/git/refs/heads/$branch" > /dev/null 2>&1 || true

# GitHub made the merge commit, so this checkout doesn't have it yet: fetch <base> before the caller
# tags it (1.2.4's tag failed with "bad object type" without this). The oid can lag the merge.
sha=""
for _ in 1 2 3 4 5 6; do
  sha=$(gh pr view "$url" --json mergeCommit --jq '.mergeCommit.oid // empty')
  [ -n "$sha" ] && break
  sleep 10
done
[ -n "$sha" ] || { echo "$url is merged, but GitHub didn't report its merge commit" >&2; exit 1; }
git fetch -q origin "$base"
git cat-file -e "$sha^{commit}" || { echo "merge commit $sha of $url isn't on origin/$base" >&2; exit 1; }
echo "$sha"
