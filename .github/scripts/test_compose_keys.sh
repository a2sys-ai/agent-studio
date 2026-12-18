#!/bin/sh
# Runs the Docker Compose install's key scripts (deploy/compose/init-keys.sh and
# studio-env.sh) in throwaway directories and checks the keys they keep and pass on.
# Needs python3. Run: sh .github/scripts/test_compose_keys.sh
set -eu
compose=$(cd "$(dirname "$0")/../../deploy/compose" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
failures=0
n=0

# A valid Fernet key and session secret, as another install would have them.
fernet_key=$(python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())')
session_secret=$(python3 -c 'print("s" * 40)')

ok() { echo "ok   $1"; }
fail() {
  echo "FAIL $1"
  echo "  $2"
  failures=$((failures + 1))
}

# new_dir: an empty keys volume.
new_dir() {
  n=$((n + 1))
  dir=$work/$n
}

# init [VAR=value ...]: runs init-keys.sh on $dir with only the given key variables.
init() {
  env -u SESSION_SECRET -u ENCRYPTION_KEY KEYS_DIR="$dir" "$@" sh "$compose/init-keys.sh"
}

# passed <VAR> [VAR=value ...]: the value studio-env.sh hands to a command.
passed() {
  name=$1
  shift
  env -u SESSION_SECRET -u ENCRYPTION_KEY KEYS_DIR="$dir" STUDIO_DOTENV="$dir.link" "$@" \
    sh "$compose/studio-env.sh" sh -c "printf '%s' \"\$$name\""
}

new_dir
init >/dev/null
first_session=$(cat "$dir/session_secret")
first_key=$(cat "$dir/encryption_key")
if [ "${#first_session}" -ge 32 ]; then
  ok "generates a session secret of at least 32 characters"
else
  fail "generates a session secret of at least 32 characters" "length ${#first_session}"
fi
if KEY_VALUE=$first_key python3 -c '
import base64, os, sys
sys.exit(len(base64.urlsafe_b64decode(os.environ["KEY_VALUE"].encode())) != 32)'; then
  ok "generates a Fernet key"
else
  fail "generates a Fernet key" "not 32 bytes of urlsafe base64"
fi
mode=$(stat -c %a "$dir/session_secret" "$dir/encryption_key" "$dir/studio.env" | sort -u)
if [ "$mode" = 600 ]; then
  ok "only the owner can read the key files"
else
  fail "only the owner can read the key files" "modes: $mode"
fi

# As root (the keys service), the files go to the server image's user.
if [ "$(id -u)" = 0 ]; then
  owner=$(stat -c %u "$dir/session_secret" "$dir/encryption_key" "$dir/studio.env" | sort -u)
  if [ "$owner" = 10001 ]; then
    ok "hands the key files to uid 10001"
  else
    fail "hands the key files to uid 10001" "owners: $owner"
  fi
fi

init >/dev/null
if [ "$(cat "$dir/session_secret")" = "$first_session" ] && [ "$(cat "$dir/encryption_key")" = "$first_key" ]; then
  ok "keeps both keys on the next run"
else
  fail "keeps both keys on the next run" "a key changed"
fi

init SESSION_SECRET="$session_secret" ENCRYPTION_KEY="$fernet_key" >/dev/null
if [ "$(cat "$dir/session_secret")" = "$first_session" ] && [ "$(cat "$dir/encryption_key")" = "$first_key" ]; then
  ok "never replaces a stored key with an environment value"
else
  fail "never replaces a stored key with an environment value" "a key changed"
fi

if [ "$(passed SESSION_SECRET)" = "$first_session" ] && [ "$(passed ENCRYPTION_KEY)" = "$first_key" ]; then
  ok "studio-env passes the stored keys"
else
  fail "studio-env passes the stored keys" "values differ from the files"
fi

if [ "$(passed SESSION_SECRET SESSION_SECRET="$session_secret")" = "$session_secret" ] &&
  [ "$(passed ENCRYPTION_KEY ENCRYPTION_KEY="$fernet_key")" = "$fernet_key" ]; then
  ok "studio-env lets an environment value win"
else
  fail "studio-env lets an environment value win" "the stored key was passed"
fi

if [ "$(passed SESSION_SECRET SESSION_SECRET=)" = "$first_session" ] &&
  [ "$(passed ENCRYPTION_KEY ENCRYPTION_KEY=)" = "$first_key" ]; then
  ok "studio-env treats an empty value as not given"
else
  fail "studio-env treats an empty value as not given" "the empty value was passed"
fi

expected=$(printf 'SESSION_SECRET=%s\nENCRYPTION_KEY=%s' "$first_session" "$first_key")
if [ "$(cat "$dir/studio.env")" = "$expected" ]; then
  ok "writes both keys to the dotenv file"
else
  fail "writes both keys to the dotenv file" "$(sed 's/=.*/=.../' "$dir/studio.env" | tr '\n' ' ')"
fi
if [ "$(readlink "$dir.link")" = "$dir/studio.env" ]; then
  ok "studio-env links the dotenv file where the server's settings read it"
else
  fail "studio-env links the dotenv file where the server's settings read it" "link: $(readlink "$dir.link" || true)"
fi

# Root reads any file, so this check only means something as another user.
if [ "$(id -u)" != 0 ]; then
  chmod 000 "$dir/session_secret"
  code=0
  passed SESSION_SECRET >/dev/null 2>&1 || code=$?
  chmod 600 "$dir/session_secret"
  if [ "$code" != 0 ]; then
    ok "studio-env stops on a key file it cannot read"
  else
    fail "studio-env stops on a key file it cannot read" "exit 0"
  fi
fi

new_dir
init SESSION_SECRET="$session_secret" ENCRYPTION_KEY="$fernet_key" >/dev/null
init >/dev/null
if [ "$(cat "$dir/session_secret")" = "$session_secret" ] && [ "$(cat "$dir/encryption_key")" = "$fernet_key" ]; then
  ok "stores environment values on an empty volume and keeps them without the environment"
else
  fail "stores environment values on an empty volume and keeps them without the environment" "a key differs"
fi

# A dotenv parser would expand $ and keep quotes, so such a key stays out of the file.
new_dir
odd_secret='with $HOME and "quotes" and spaces, 40+ characters'
init SESSION_SECRET="$odd_secret" >/dev/null
if [ "$(cat "$dir/session_secret")" = "$odd_secret" ] && ! grep -q '^SESSION_SECRET=' "$dir/studio.env" &&
  grep -q '^ENCRYPTION_KEY=' "$dir/studio.env" &&
  [ "$(passed SESSION_SECRET)" = "$odd_secret" ]; then
  ok "keeps a key with other characters out of the dotenv file but passes it with studio-env"
else
  fail "keeps a key with other characters out of the dotenv file but passes it with studio-env" "dotenv: $(cut -d= -f1 "$dir/studio.env" | tr '\n' ' ')"
fi

for case in "SESSION_SECRET=short" "SESSION_SECRET=$(printf '%40s' '')" "ENCRYPTION_KEY=not-a-fernet-key" "ENCRYPTION_KEY=$(python3 -c 'print("x" * 44)')"; do
  new_dir
  code=0
  init "$case" >/dev/null 2>&1 || code=$?
  name=$(printf '%s' "${case%%=*}" | tr 'A-Z' 'a-z')
  shown=$(printf '%s' "${case#*=}" | sed 's/^ *$/(only spaces)/')
  if [ "$code" != 0 ] && [ ! -e "$dir/$name" ]; then
    ok "refuses to store ${case%%=*} $shown"
  else
    fail "refuses to store ${case%%=*} $shown" "exit $code, file present: $([ -e "$dir/$name" ] && echo yes || echo no)"
  fi
done

if [ "$failures" -ne 0 ]; then
  echo "$failures check(s) failed." >&2
  exit 1
fi
echo "All checks passed."
