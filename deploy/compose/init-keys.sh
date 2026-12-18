#!/bin/sh
# Creates the server's session signing key and encryption key once and keeps them
# in the keys volume, so that `docker compose down` and `up` reuse the same values.
#
# A key already in the volume is never replaced: replacing SESSION_SECRET logs every
# user out, and replacing ENCRYPTION_KEY makes every stored API key unreadable.
# When the volume has no key yet, a value given in the environment is stored;
# otherwise a new key is generated.
#
# Only the Python standard library is used, so this also runs outside the server image.
set -eu

dir=${KEYS_DIR:-/keys}
# The server image runs as this user (see the root Dockerfile).
owner=${KEYS_OWNER:-10001}

# write_file <path> <content>: replaces the file in one step, readable by its owner only.
# Writing to a temporary file and renaming it means an interrupted run never leaves a
# partial key behind that a later run would keep.
write_file() {
  tmp="$1.tmp"
  (umask 077 && printf '%s' "$2" >"$tmp")
  if [ "$(id -u)" = 0 ]; then
    chown "$owner" "$tmp"
  fi
  mv "$tmp" "$1"
}

# Each check reads the value from KEY_VALUE and exits non-zero when the server would
# refuse it (backend/src/studio/core/config.py, `_require_deployed_settings`).
# The value is passed in the environment, not as an argument, to keep it out of `ps`.
session_secret_check='
import os, sys
value = os.environ["KEY_VALUE"]
sys.exit(not value.strip() or len(value) < 32)
'
session_secret_new='import secrets; print(secrets.token_urlsafe(48))'
session_secret_rule='at least 32 characters (not only spaces)'
# Fernet keys are 32 bytes in urlsafe base64; this is the check Fernet() makes.
encryption_key_check='
import base64, binascii, os, sys
try:
    sys.exit(len(base64.urlsafe_b64decode(os.environ["KEY_VALUE"].encode())) != 32)
except (binascii.Error, ValueError):
    sys.exit(1)
'
encryption_key_new='import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())'
encryption_key_rule='a urlsafe base64 Fernet key'

store_key() {
  name=$1
  given=$2
  check=$3
  new=$4
  rule=$5
  file="$dir/$name"

  if [ -s "$file" ]; then
    if [ -n "$given" ] && [ "$given" != "$(cat "$file")" ]; then
      echo "$name: the value from the environment differs from the stored key; the server uses the environment value."
    else
      echo "$name: using the stored key."
    fi
    return
  fi

  if [ -n "$given" ]; then
    # A stored key is never replaced, so refuse a value the server would not accept
    # instead of keeping it for good.
    if ! KEY_VALUE=$given python3 -c "$check"; then
      echo "$name: the value from the environment is not $rule; nothing was stored." >&2
      exit 1
    fi
    value=$given
    echo "$name: storing the value from the environment."
  else
    value=$(python3 -c "$new")
    echo "$name: generated a new key."
  fi

  write_file "$file" "$value"
}

mkdir -p "$dir"
store_key session_secret "${SESSION_SECRET:-}" \
  "$session_secret_check" "$session_secret_new" "$session_secret_rule"
store_key encryption_key "${ENCRYPTION_KEY:-}" \
  "$encryption_key_check" "$encryption_key_new" "$encryption_key_rule"

# The same keys as a dotenv file. The server's entrypoint links it to /app/.env, where
# the server's settings look for one, so commands run with `docker compose exec`, which
# skips the entrypoint, also find the keys. A dotenv parser expands `$` and does not
# undo quoting, so a key with other characters than these is left out of the file;
# such a command then needs the studio-env prefix (see studio-env.sh).
dotenv=
for name in session_secret encryption_key; do
  value=$(cat "$dir/$name")
  if printf '%s' "$value" | grep -Eqx '[A-Za-z0-9._~+/=-]+'; then
    dotenv="$dotenv$(printf '%s' "$name" | tr 'a-z' 'A-Z')=$value
"
  else
    echo "$name: has characters a dotenv file cannot hold; prefix docker compose exec commands with studio-env."
  fi
done
write_file "$dir/studio.env" "$dotenv"
