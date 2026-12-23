#!/bin/sh
# Removes the Docker Compose install of Agent Studio and prints what is left and how to delete it.
#
# By default the data stays: the postgres-data volume and the keys volume, and with Runs on the
# volumes of the Runs' results and the k3s cluster, so the next `up` finds the data and can read
# it. --delete-data deletes them together. An external database (DATABASE_URL) is never touched.
# Runs stop with the k3s container they run in.
#
# Only this Compose project's containers, networks and volumes are removed, never those of
# another project on the same Docker engine. Running it again finds what is left.
#
# Run from anywhere: sh deploy/compose/uninstall.sh [--delete-data] [--project-name NAME] [--env-file FILE]
# Pass the same project name and env file the install used, if it used any.
set -eu

usage() {
  echo "usage: sh $0 [--delete-data] [--project-name NAME] [--env-file FILE]" >&2
  exit 2
}

delete_data=false
project=
env_file=
while [ "$#" -gt 0 ]; do
  case $1 in
    --delete-data) delete_data=true ;;
    -p | --project-name)
      [ "$#" -ge 2 ] || usage
      project=$2
      shift
      ;;
    --project-name=*) project=${1#*=} ;;
    --env-file)
      [ "$#" -ge 2 ] || usage
      env_file=$2
      shift
      ;;
    --env-file=*) env_file=${1#*=} ;;
    *) usage ;;
  esac
  shift
done

file=$(cd "$(dirname "$0")" && pwd)/compose.yaml
dc() {
  docker compose ${project:+-p "$project"} -f "$file" ${env_file:+--env-file "$env_file"} "$@"
}

# The name Compose uses, normalized: -p, then COMPOSE_PROJECT_NAME, then `name:` in compose.yaml.
config=$(dc config)
name=$(printf '%s\n' "$config" | sed -n 's/^name: *//p' | head -n 1)
[ -n "$name" ] || { echo "error: cannot tell the Compose project name" >&2; exit 1; }
label=com.docker.compose.project=$name

# Strips the user and password: host:port/database.
db_location() {
  rest=${1#*://}
  rest=${rest##*@}
  printf '%s' "${rest%%\?*}"
}

# The database the install uses, read before `down` removes the containers: the server's or
# the migration's own DATABASE_URL, which wins over the current settings because .env may have
# changed since. The bundled database's host is `postgres`; a bundled postgres container left
# running after DATABASE_URL was set does not make the install a bundled one.
service_container() {
  docker ps -aq --filter "label=$label" --filter "label=com.docker.compose.service=$1" | head -n 1
}
app=$(service_container server)
[ -n "$app" ] || app=$(service_container migrate)
if [ -n "$app" ]; then
  url=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$app" | sed -n 's/^DATABASE_URL=//p')
else
  url=$(printf '%s\n' "$config" | sed -n 's/^ *DATABASE_URL: *//p' | head -n 1 | tr -d "\"'")
fi
location=$(db_location "$url")
external=
if [ -n "$location" ] && [ "${location%%[:/]*}" != postgres ]; then
  external=$location
elif [ -z "$app" ] &&
  docker volume inspect "${name}_keys" >/dev/null 2>&1 &&
  ! docker volume inspect "${name}_postgres-data" >/dev/null 2>&1; then
  # No container to read, and the current settings name the bundled database, but a bundled
  # install always has its data volume: the install used a DATABASE_URL that is unset now.
  external="named by the DATABASE_URL the install used"
fi

containers=$(docker ps -aq --filter "label=$label")
if ! out=$(dc down --remove-orphans 2>&1); then
  printf '%s\n' "$out" >&2
  exit 1
fi
# `down` skips a service whose profile is off now, such as a bundled postgres left running
# from before DATABASE_URL was set.
left=$(docker ps -aq --filter "label=$label")
[ -z "$left" ] || docker rm -f $left >/dev/null
networks=$(docker network ls -q --filter "label=$label")
[ -z "$networks" ] || docker network rm $networks >/dev/null
if [ -n "$containers" ]; then
  echo "Removed the containers and networks of Compose project $name."
else
  echo "Compose project $name has no containers."
fi

volumes=$(docker volume ls -q --filter "label=$label")
if [ "$delete_data" = true ] && [ -n "$volumes" ]; then
  for volume in $volumes; do
    docker volume rm "$volume" >/dev/null
    echo "Deleted volume $volume."
  done
  volumes=
fi

# The tags compose.yaml builds the server and runner images under. Every project of this file
# uses the same tags, so an image may not be this install's own and is not removed.
images=
for image in agent-studio-server:local agent-studio-runner:local; do
  docker image inspect "$image" >/dev/null 2>&1 && images="$images $image"
done

echo
if [ -z "$volumes$external$images" ]; then
  echo "Nothing of Compose project $name is left."
  exit 0
fi

echo "Left in place:"
for volume in $volumes; do
  case $volume in
    *_keys) echo "  Volume $volume: SESSION_SECRET and ENCRYPTION_KEY." ;;
    *_postgres-data) echo "  Volume $volume: the bundled database's data." ;;
    *_runs) echo "  Volume $volume: the Runs' results and spans." ;;
    *_k3s-data) echo "  Volume $volume: the k3s cluster's state and the task images it pulled." ;;
    *_k3s-kubelet) echo "  Volume $volume: the k3s kubelet's state." ;;
    *_kubeconfig) echo "  Volume $volume: the kubeconfig the server reaches k3s with." ;;
    *_task-images) echo "  Volume $volume: the task images built from Dockerfiles and their build cache." ;;
    *) echo "  Volume $volume." ;;
  esac
done
if [ -n "$external" ]; then
  echo "  External database $external: its tables and data are not touched."
fi
for image in $images; do
  case $image in
    agent-studio-server:*) kind=server ;;
    *) kind=runner ;;
  esac
  echo "  Image $image: the tag compose.yaml builds the $kind image under, shared by every project of this file."
done

if [ -n "$volumes" ]; then
  echo
  echo "The next \`up\` of project $name reuses the volumes."
  echo "To delete them, run the command below. It deletes the keys together with the bundled"
  if printf '%s\n' $volumes | grep -q '_runs$'; then
    echo "database, because neither can be used without the other, and the Runs' results and the"
    echo "k3s cluster with them, because results whose database is gone belong to no Run:"
  else
    echo "database, because neither can be used without the other:"
  fi
  echo
  echo "  sh $0 --delete-data${project:+ --project-name $project}${env_file:+ --env-file $env_file}"
  if [ -n "$external" ]; then
    echo
    echo "No container is left to read the database from, so run it with the DATABASE_URL the"
    echo "install used in .env or the shell. It then warns about the values left in that database."
  fi
fi
if [ -n "$external" ]; then
  echo
  if [ "$delete_data" = true ]; then
    echo "Values encrypted with the deleted ENCRYPTION_KEY, such as stored API keys, stay in the external database and can no longer be decrypted."
    echo "A new install on it starts with new keys: users sign in again and enter their API keys again."
  fi
  echo "Drop Agent Studio's tables in the external database yourself if you no longer need them."
fi
if [ -n "$images" ]; then
  echo
  if [ "$(printf '%s\n' $images | grep -c .)" -eq 1 ]; then
    echo "Delete the image, once no other Compose project of this file uses it, with:"
  else
    echo "Delete the images, once no other Compose project of this file uses them, with:"
  fi
  echo
  echo "  docker image rm$images"
fi
