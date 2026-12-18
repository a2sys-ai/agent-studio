#!/bin/sh
# Runs a command with SESSION_SECRET and ENCRYPTION_KEY taken from the keys volume.
# A value given in the environment wins over the stored key.
#
# The server and migrate services use it as their entrypoint. It also links the keys
# volume's dotenv file to /app/.env, where the server's settings read it, so that
# `docker compose exec server <command>`, which skips the entrypoint, finds the keys too.
# If init-keys.sh had to leave a key out of that file, prefix such commands with it:
#   docker compose -f deploy/compose/compose.yaml exec server \
#     studio-env alembic -c /app/backend/alembic.ini current
set -eu

dir=${KEYS_DIR:-/keys}
# The server's working directory (WORKDIR in the root Dockerfile) and its user own it.
dotenv_link=${STUDIO_DOTENV:-/app/.env}

if [ -e "$dir/studio.env" ] && ! ln -sfn "$dir/studio.env" "$dotenv_link" 2>/dev/null; then
  echo "studio-env: could not link $dotenv_link; prefix docker compose exec commands with studio-env." >&2
fi

# from_volume <name>: prints the stored key. An existing file the user cannot read is an
# error here; left to the server, it would report the key as missing.
from_volume() {
  file="$dir/$1"
  if [ -e "$file" ] && [ ! -r "$file" ]; then
    echo "studio-env: cannot read $file as uid $(id -u); check the keys volume." >&2
    exit 1
  fi
  if [ -e "$file" ]; then
    cat "$file"
  fi
}

if [ -z "${SESSION_SECRET:-}" ]; then
  SESSION_SECRET=$(from_volume session_secret)
  export SESSION_SECRET
fi
if [ -z "${ENCRYPTION_KEY:-}" ]; then
  ENCRYPTION_KEY=$(from_volume encryption_key)
  export ENCRYPTION_KEY
fi

exec "$@"
