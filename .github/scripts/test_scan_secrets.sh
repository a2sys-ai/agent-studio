#!/bin/sh
# Runs scan-secrets.sh on throwaway repos and checks its exit code and output.
# Needs gitleaks; GITLEAKS names the binary as for scan-secrets.sh.
# Run: sh .github/scripts/test_scan_secrets.sh
set -eu
script=$(cd "$(dirname "$0")" && pwd)/scan-secrets.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
failures=0
n=0
# A made-up key in the AWS access key format, put together here so this file holds no key.
key=$(printf 'AKIA%s' Z2Q7RTW4MXK3PLVB)

# new_repo: a repo with one commit on main.
new_repo() {
  n=$((n + 1))
  repo=$work/$n
  git init -q -b main "$repo"
  git -C "$repo" config user.name test
  git -C "$repo" config user.email test@example.com
  put README.md 'Agent Studio'
  commit base
}

# put <path> <content>: writes a file and stages it.
put() {
  printf '%s\n' "$2" >"$repo/$1"
  git -C "$repo" add -- "$1"
}

commit() {
  git -C "$repo" commit -q --allow-empty -m "$1"
}

sha() {
  git -C "$repo" rev-parse "$1"
}

# check <name> <expected exit> <head> [<base>]: the output must not hold the key in either case.
check() {
  code=0
  output=$(cd "$repo" && sh "$script" "$3" "${4:-}" 2>&1) || code=$?
  if [ "$code" = "$2" ] && ! printf '%s' "$output" | grep -qF -- "$key" &&
    { [ "$2" = 0 ] || printf '%s' "$output" | grep -q 'Secret: *REDACTED'; }; then
    echo "ok   $1"
  else
    echo "FAIL $1"
    echo "  expected exit $2, actual exit $code, output:"
    printf '%s\n' "$output" | sed "s/$key/<the key>/g; s/^/    /"
    failures=$((failures + 1))
  fi
}

new_repo
base=$(sha HEAD)
put notes.md 'no keys here'
commit clean
check "a pull request without keys passes" 0 "$(sha HEAD)" "$base"

new_repo
base=$(sha HEAD)
put config.txt "aws_access_key_id = $key"
commit key
check "a key a pull request adds fails, printed as REDACTED" 1 "$(sha HEAD)" "$base"

new_repo
base=$(sha HEAD)
put config.txt "aws_access_key_id = $key"
commit key
git -C "$repo" rm -q config.txt
commit "remove key"
check "a key added and removed again within a pull request fails" 1 "$(sha HEAD)" "$base"

new_repo
put config.txt "aws_access_key_id = $key"
commit "key before the pull request"
base=$(sha HEAD)
put notes.md 'no keys here'
commit clean
check "a key already on the base branch is not scanned again" 0 "$(sha HEAD)" "$base"

new_repo
base=$(sha HEAD)
git -C "$repo" checkout -q -b feature
put feature.md 'feature'
commit feature
git -C "$repo" checkout -q main
put main.md 'main'
commit main
git -C "$repo" checkout -q feature
git -C "$repo" merge -q --no-commit main >/dev/null 2>&1
put config.txt "aws_access_key_id = $key"
commit merge
check "a key added while resolving a merge fails" 1 "$(sha HEAD)" "$base"

new_repo
git -C "$repo" checkout -q -b feature
put feature.md 'feature'
commit feature
git -C "$repo" checkout -q main
put config.txt "aws_access_key_id = $key"
commit "key on the base branch"
base=$(sha HEAD)
git -C "$repo" checkout -q feature
git -C "$repo" merge -q --no-edit main
check "a key a merge brings in from the base branch is not scanned again" 0 "$(sha HEAD)" "$base"

new_repo
base=$(sha HEAD)
for branch in one two; do
  git -C "$repo" checkout -q -b "$branch" main
  put "$branch.md" "$branch"
  commit "$branch"
done
git -C "$repo" checkout -q -b feature main
git -C "$repo" merge -q --no-ff --no-commit one two >/dev/null 2>&1
put config.txt "aws_access_key_id = $key"
commit merge
[ "$(git -C "$repo" rev-list --parents -1 HEAD | wc -w)" -eq 4 ] || { echo "the merge must have three parents"; exit 1; }
check "a key added in a merge of three branches fails" 1 "$(sha HEAD)" "$base"

new_repo
put config.txt "aws_access_key_id = $key"
commit key
git -C "$repo" rm -q config.txt
commit "remove key"
check "without a base, a key anywhere in the history fails" 1 "$(sha HEAD)"

new_repo
base=$(sha HEAD)
put .gitleaks.toml "$(printf '[extend]\nuseDefault = true\n[[allowlists]]\nregexes = ['"'''^%s\$'''"']' "$key")"
put config.txt "aws_access_key_id = $key"
commit "allowed key"
check "a value allowed in .gitleaks.toml passes" 0 "$(sha HEAD)" "$base"

# With a gitleaks that always passes, only the merge lookup can fail the scan.
new_repo
if (cd "$repo" && GITLEAKS=true sh "$script" HEAD no-such-base >/dev/null 2>&1); then
  echo "FAIL a failed merge lookup fails the scan"
  failures=$((failures + 1))
else
  echo "ok   a failed merge lookup fails the scan"
fi

[ "$failures" -eq 0 ] || { echo "$failures failed"; exit 1; }
echo "All checks passed."
