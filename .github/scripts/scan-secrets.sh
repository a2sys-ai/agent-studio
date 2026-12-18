#!/bin/sh
# Fails when the scanned commits add a key or token. Runs gitleaks with the rules and allowlist
# of .gitleaks.toml in the current repo, and prints found values as REDACTED.
# Usage: scan-secrets.sh <head> [<base>]
#   With <base>, scans the commits from <base> to <head>, the ones a pull request adds.
#   Without it, scans the whole history of <head>.
# GITLEAKS names the gitleaks binary; the default is gitleaks on PATH.
set -eu

range=$1
[ -z "${2:-}" ] || range=$2..$1

# scan <git log options>
scan() {
  "${GITLEAKS:-gitleaks}" git --log-opts="$1 $range" --redact --verbose --no-banner --no-color .
}

status=0
# git log shows no patch for a merge commit by default, so a key added while resolving a merge
# would go unseen. A remerge diff shows what the merge commit changed beyond git's own merge,
# and leaves out what came in unchanged from the other branch.
scan --diff-merges=remerge || status=$?
# Remerge diffs skip merges of three or more branches; those are scanned against their first parent.
octopus=$(git rev-list --min-parents=3 "$range")
if [ -n "$octopus" ]; then
  scan '--min-parents=3 --diff-merges=first-parent' || status=$?
fi
exit "$status"
