"""Patch that makes tasks use the container image they declare.

harbor's GKE provider ignores a task's `[environment] docker_image` outside compose mode and
builds its own image with Cloud Build instead. This patch makes the pod run the declared image,
optionally through a Docker Hub mirror (`MIRROR_ENV`).

Tasks without a declaration are still built during the run and pushed to AR, but with our own
build config: builds run as a dedicated service account (`BUILD_SA_ENV`) with an explicit
staging bucket, so gcloud never needs permission to list the project's buckets. The config is
generated here, since one shipped in the task directory would let an external dataset define
build steps. The build input still comes from an external repository; the build worker cannot
reach the metadata server.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
import urllib.error
import urllib.request

import yaml
from harbor.environments.gke import GKEEnvironment

# AR pull-through cache prefix that avoids Docker Hub's anonymous rate limit; empty pulls directly.
MIRROR_ENV = "HARBOR_TASK_IMAGE_REGISTRY_MIRROR"

# Service account and source staging location for in-run builds; when empty the flag is omitted.
BUILD_SA_ENV = "HARBOR_TASK_BUILD_SERVICE_ACCOUNT"
SOURCE_STAGING_ENV = "HARBOR_TASK_BUILD_SOURCE_STAGING"

# Where builds fetch FROM images; `MIRROR_ENV` is where pods fetch declared images.
BASE_MIRROR_ENV = "HARBOR_TASK_BUILD_BASE_MIRROR"

# Project for AR coordinates and Cloud Build, when it differs from the cluster's project.
REGISTRY_PROJECT_ENV = "HARBOR_GKE_REGISTRY_PROJECT"

_DOCKER_BUILDER = "gcr.io/cloud-builders/docker"

# Without it AR answers 406 instead of 404 for a missing image.
_MANIFEST_ACCEPT = ",".join(
    [
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    ]
)

_ORIGINAL_IMAGE_URL = GKEEnvironment._get_image_url
_ORIGINAL_IMAGE_EXISTS = GKEEnvironment._image_exists

# Read only so that a harbor rename fails here instead of `install` silently adding an attribute.
_ORIGINAL_BUILD = GKEEnvironment._build_and_push_image
_ORIGINAL_VALIDATE = GKEEnvironment._validate_definition


def _declared(env) -> str | None:
    """Image coordinate the task declared. None without a declaration."""
    return env.task_env_config.docker_image


def _rewrite_to_mirror(declared: str) -> str | None:
    """Rewrite a declared Docker Hub coordinate through the `MIRROR_ENV` prefix. None if it can't.

    Only implicit and `docker.io` hosts are Docker Hub. Digest pulls through AR remote
    repositories have not been verified.
    """
    mirror = os.environ.get(MIRROR_ENV, "").strip().rstrip("/")
    if not mirror:
        return None

    unqualified = declared
    first, sep, rest = declared.partition("/")
    if sep and first in ("docker.io", "index.docker.io"):
        # Otherwise the `.` would match the explicit-host check below and bypass the mirror.
        unqualified = rest

    first, sep, _ = unqualified.partition("/")
    if not sep:
        # An official image such as `debian:bookworm-slim` has an implied `library/` namespace.
        return f"{mirror}/library/{unqualified}"
    if "." in first or ":" in first:
        # Another explicit host such as `ghcr.io/...` cannot go to the Docker Hub mirror.
        return None
    return f"{mirror}/{unqualified}"


def validate_definition(self) -> None:
    """Accept single-container tasks with a declaration but no Dockerfile, as harbor's docker
    environment does."""
    if not self._compose_mode and _declared(self):
        return
    _ORIGINAL_VALIDATE(self)


def _registry_project(env) -> str:
    return os.environ.get(REGISTRY_PROJECT_ENV, "").strip() or env.project_id


class _InRegistryProject:
    """Mirror `env` as is, except that `project_id` shows the registry project.

    `env.project_id` itself is left alone because harbor also uses it for cluster-side calls.
    """

    def __init__(self, env, project_id: str) -> None:
        self._env = env
        self.project_id = project_id

    def __getattr__(self, name):
        return getattr(self._env, name)


def ar_coordinate(env) -> str:
    """AR coordinate for tasks without a declaration: harbor's original coordinate in lowercase.

    Cloud Build rejects uppercase task names in image names; the other parts are already lowercase.
    """
    return _ORIGINAL_IMAGE_URL(_InRegistryProject(env, _registry_project(env))).lower()


def image_url(self) -> str:
    """Image the pod runs: the declaration if any, else our AR coordinate."""
    declared = _declared(self)
    if declared:
        return _rewrite_to_mirror(declared) or declared
    return ar_coordinate(self)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Do not follow redirects; raise the response as is.

    AR redirects non-registry requests to its docs page, whose 200 would read as "image exists".
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirect)


def _registry_probe(image_url: str, token: str) -> bool | None:
    """Check via registry v2 whether the coordinate exists. None if undecided.

    AR returns 405 when nothing was ever pushed under that name.
    """
    host, _, path = image_url.partition("/")
    repository, _, tag = path.rpartition(":")
    request = urllib.request.Request(
        f"https://{host}/v2/{repository}/manifests/{tag}", method="HEAD"
    )
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", _MANIFEST_ACCEPT)
    try:
        with _NO_REDIRECT_OPENER.open(request, timeout=30) as response:
            return True if 200 <= response.status < 300 else None
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 405):
            return False
        return None
    except Exception:
        return None


def _access_token() -> tuple[str | None, str]:
    """This pod's gcloud token and, if it could not be obtained, why. Empty reason on success."""
    try:
        done = subprocess.run(
            ["gcloud", "auth", "print-access-token"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception as exc:  # noqa: BLE001 - missing gcloud and timeout both fall back
        return None, f"{type(exc).__name__}: {exc}"
    token = done.stdout.strip()
    if token:
        return token, ""
    return None, f"rc={done.returncode} {done.stderr.strip()[-200:]}"


async def image_exists(self) -> bool:
    """With a declaration, skip the lookup; otherwise check registry v2 first.

    harbor's original reads a permission failure as "image missing" and rebuilds; registry v2
    needs only the pull permission the pod already has. Undecided answers fall back to it.
    """
    if _declared(self):
        return True

    image_url = self._get_image_url()
    # Calling gcloud on the event loop would stall other trials.
    token, reason = await asyncio.to_thread(_access_token)
    if token is None:
        self.logger.warning(
            f"gcloud 토큰을 받지 못했습니다({reason}). 관리 API 로 넘깁니다: {image_url}"
        )
    else:
        probed = await asyncio.to_thread(_registry_probe, image_url, token)
        if probed is not None:
            return probed
        self.logger.warning(
            f"레지스트리 조회가 판정하지 못했습니다. 관리 API 로 넘깁니다: {image_url}"
        )
    return await _ORIGINAL_IMAGE_EXISTS(_InRegistryProject(self, _registry_project(self)))


def _base_images(dockerfile) -> list[str]:
    """FROM targets the Dockerfile pulls, without flags, duplicates or earlier stage names."""
    try:
        lines = dockerfile.read_text().splitlines()
    except OSError:
        return []

    stages: set[str] = set()
    found: list[str] = []
    for line in lines:
        words = line.strip().split()
        if not words or words[0].upper() != "FROM":
            continue
        rest = [w for w in words[1:] if not w.startswith("--")]
        if not rest:
            continue
        target = rest[0]
        if target not in stages and target not in found:
            found.append(target)
        if len(rest) >= 3 and rest[1].upper() == "AS":
            stages.add(rest[2])
    return [name for name in found if name not in stages]


class _BuildSpec:
    """Accumulate the Cloud Build config in step order; the yaml is built once in `render`.

    `logging` is fixed because `--service-account` builds cannot use the Google-owned log bucket.
    """

    def __init__(self) -> None:
        self._steps: list[dict] = []
        self._images: list[str] = []
        self._options: dict = {"logging": "CLOUD_LOGGING_ONLY"}

    def _docker(self, *args: str, optional: bool = False) -> _BuildSpec:
        step: dict = {"name": _DOCKER_BUILDER, "args": list(args)}
        if optional:
            step["allowFailure"] = True
        self._steps.append(step)
        return self

    def pull(self, image: str, *, optional: bool = False) -> _BuildSpec:
        return self._docker("pull", image, optional=optional)

    def tag(self, source: str, target: str, *, optional: bool = False) -> _BuildSpec:
        return self._docker("tag", source, target, optional=optional)

    def build(self, coordinate: str) -> _BuildSpec:
        """Build and push to that coordinate, without `--pull`, which would bypass the mirror."""
        self._images.append(coordinate)
        return self._docker("build", "-t", coordinate, ".")

    def machine(self, machine_type, disk_size_gb) -> _BuildSpec:
        """Build worker spec. Missing values leave Cloud Build defaults."""
        if machine_type:
            self._options["machineType"] = machine_type
        if disk_size_gb:
            self._options["diskSizeGb"] = disk_size_gb
        return self

    def render(self) -> str:
        """yaml to submit; values come from external Dockerfiles, so the serializer quotes them."""
        return yaml.safe_dump(
            {"steps": self._steps, "images": self._images, "options": self._options},
            sort_keys=False,
            default_flow_style=False,
        )


def _mirrored(base: str, mirror: str) -> str | None:
    """Coordinate for pulling that base from the mirror. None if the mirror cannot serve it."""
    first, sep, _ = base.partition("/")
    if not sep:
        return f"{mirror}/library/{base}"
    if "." in first or ":" in first:
        return None
    return f"{mirror}/{base}"


def _add_mirror_steps(spec: _BuildSpec, dockerfile, mirror: str) -> None:
    """Add steps that pull FROM images from the mirror and tag them with their original names.

    Editing the Dockerfile would change the image tag, a hash of `environment/`. The steps are
    optional, so a base missing from the mirror falls back to Docker Hub.
    """
    for base in _base_images(dockerfile):
        mirrored = _mirrored(base, mirror)
        if mirrored is None:
            continue
        spec.pull(mirrored, optional=True).tag(mirrored, base, optional=True)


def _build_config(coordinate: str, env, mirror: str = "") -> str:
    """Build config to submit, generated here so a task cannot define its own build steps."""
    spec = _BuildSpec()
    if mirror:
        _add_mirror_steps(spec, env.environment_dir / "Dockerfile", mirror)
    return (
        spec.build(coordinate)
        .machine(
            getattr(env, "cloud_build_machine_type", None),
            getattr(env, "cloud_build_disk_size_gb", None),
        )
        .render()
    )


async def build_and_push(self) -> None:
    """In-run build, replacing harbor's original.

    Uses `ar_coordinate`, not `image_url`, which for a declared task points at someone else's repo.
    """
    coordinate = ar_coordinate(self)
    service_account = os.environ.get(BUILD_SA_ENV, "").strip()
    staging = os.environ.get(SOURCE_STAGING_ENV, "").strip().rstrip("/")
    base_mirror = os.environ.get(BASE_MIRROR_ENV, "").strip().rstrip("/")

    # Outside the build directory, where it would join the build context.
    with tempfile.TemporaryDirectory() as workspace:
        config = os.path.join(workspace, "cloudbuild.yaml")
        with open(config, "w", encoding="utf-8") as handle:
            handle.write(_build_config(coordinate, self, base_mirror))

        argv = [
            "gcloud",
            "builds",
            "submit",
            "--config",
            config,
            "--project",
            _registry_project(self),
            "--region",
            self.region,
            "--timeout",
            "2400",
            "--quiet",
        ]
        if service_account:
            argv += ["--service-account", service_account]
        if staging:
            argv += ["--gcs-source-staging-dir", f"{staging}/{self.environment_name}"]
        argv.append(str(self.environment_dir))

        # A blocking call would stall other trials for the minutes a build takes.
        done = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await done.communicate()

    if done.returncode != 0:
        raise RuntimeError(
            f"task '{self.environment_name}' 이미지 빌드 실패: {err.decode()}\n{out.decode()}"
        )


def install() -> None:
    """Apply the patch; `plugins/progress.py` calls it on import."""
    GKEEnvironment._get_image_url = image_url
    GKEEnvironment._image_exists = image_exists
    GKEEnvironment._build_and_push_image = build_and_push
    GKEEnvironment._validate_definition = validate_definition
