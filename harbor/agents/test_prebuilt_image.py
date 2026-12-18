#!/usr/bin/env python3
"""Offline regression tests for the patch that uses the image a task declares.

harbor's GKE non-compose path ignores `[environment] docker_image` and builds its own AR image.
Checks run on a real `GKEEnvironment`, so a renamed or uncalled harbor method fails here.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_prebuilt_image.py
"""

import asyncio
import os
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
    import kubernetes  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor or [gke] not installed in dev
    print(f"SKIP: harbor[gke] 가 없습니다 ({exc})")
    sys.exit(0)

# Importing the plugin applies the patch as `--plugin` does. Without it the original would submit a
# real Cloud Build, so the replacement is checked first.
import plugins.progress  # noqa: F401
from harbor.environments.gke import GKEEnvironment
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.paths import TrialPaths

from agents import prebuilt_image

DECLARED = "alexgshaw/log-summary-date-ranges:20251031"
TASK = "log-summary-date-ranges"
UPPER_TASK = "AA-Factory_aafactory-prototype_17-a1978cb7"
MIRROR_ENV_NAME = prebuilt_image.MIRROR_ENV
REGISTRY_PROJECT_ENV_NAME = prebuilt_image.REGISTRY_PROJECT_ENV
CLUSTER_PROJECT = "example-cluster-project"
REGISTRY_PROJECT = "example-registry-project"


def _environment(
    docker_image, tmp, dockerfile=True, name=TASK, project_id="example-registry-project"
):
    """A real `GKEEnvironment`, with kwargs shaped like what agent-studio passes in `_job_config`.

    harbor requires the `Dockerfile` for tasks without a declaration.
    """
    env_dir = Path(tmp) / "environment"
    env_dir.mkdir(parents=True, exist_ok=True)
    if dockerfile:
        (env_dir / "Dockerfile").write_text("FROM scratch\n")
    return GKEEnvironment(
        environment_dir=env_dir,
        environment_name=name,
        session_id="offline-check",
        trial_paths=TrialPaths(trial_dir=Path(tmp) / "trial"),
        task_env_config=EnvironmentConfig(docker_image=docker_image),
        cluster_name="devops-dev",
        region="asia-northeast3",
        namespace="bench",
        registry_location="asia-northeast3",
        registry_name="agent-studio",
        project_id=project_id,
    )


def main() -> int:
    failures: list[str] = []

    # Mirror and registry project values from the shell would change the expected coordinates, so
    # the guard wraps the whole function.
    names = (MIRROR_ENV_NAME, REGISTRY_PROJECT_ENV_NAME)
    saved = {name: os.environ.pop(name, None) for name in names}
    try:
        return _run(failures)
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _run(failures: list[str]) -> int:
    # Without the replacement, the original would submit a real Cloud Build.
    for name, patched in (
        ("_get_image_url", prebuilt_image.image_url),
        ("_image_exists", prebuilt_image.image_exists),
    ):
        if getattr(GKEEnvironment, name) is not patched:
            print(f"FAIL: {name} 이 교체되지 않음. 이후 검사는 실물을 부르므로 중단한다.")
            return 1

    # Checked before the guard below replaces this function.
    build_patched = GKEEnvironment._build_and_push_image is prebuilt_image.build_and_push

    # Blocks real Cloud Build submissions from this test.
    async def _never_build(self):
        raise AssertionError("테스트가 실물 빌드를 불렀다")

    GKEEnvironment._build_and_push_image = _never_build

    tmp = tempfile.mkdtemp()

    declared = _environment(DECLARED, tmp)
    plain = _environment(None, tmp)

    # The compose path already reads docker_image, so the non-compose path is pinned.
    if declared._compose_mode is not False:
        failures.append(f"비-compose 경로가 아님: {declared._compose_mode!r}")

    # The declared image is used as is.
    got = declared._get_image_url()
    if got != DECLARED:
        failures.append(f"선언된 이미지를 안 씀: {got!r}")

    # Without a declaration, harbor's original coordinate, compared rather than hardcoded since
    # harbor changes that rule across versions.
    got = plain._get_image_url()
    want = prebuilt_image._ORIGINAL_IMAGE_URL(plain)
    if got != want:
        failures.append(f"선언 없을 때 원본에 위임하지 않음: {got!r} != {want!r}")

    # Uppercase task names are lowercased; Cloud Build rejects uppercase with `invalid image name`.
    upper = _environment(None, tmp, name=UPPER_TASK)
    got = upper._get_image_url()
    want = prebuilt_image._ORIGINAL_IMAGE_URL(upper).lower()
    if got != want or f"/{UPPER_TASK.lower()}:" not in got:
        failures.append(f"대문자 task 좌표가 소문자가 아님: {got!r} != {want!r}")

    # The existence lookup branches, with token and registry stubbed so the verdict is offline.
    called: list[object] = []

    async def _sentinel(self):
        called.append(self)
        return False

    original = prebuilt_image._ORIGINAL_IMAGE_EXISTS
    original_token = prebuilt_image._access_token
    original_probe = prebuilt_image._registry_probe
    prebuilt_image._ORIGINAL_IMAGE_EXISTS = _sentinel
    prebuilt_image._access_token = lambda: ("stub-token", "")
    try:
        # With a declaration, no lookup at all, not just a True result.
        prebuilt_image._registry_probe = lambda url, token: None
        if asyncio.run(declared._image_exists()) is not True:
            failures.append("선언이 있는데 존재 조회를 건너뛰지 않음")
        if called:
            failures.append("선언이 있는데 원본 조회를 불렀음")

        # When the registry says it exists, the original is not called; without broader permissions
        # it answers "missing" and builds needlessly.
        prebuilt_image._registry_probe = lambda url, token: True
        if asyncio.run(plain._image_exists()) is not True:
            failures.append("레지스트리가 있다고 했는데 안 그대로 돌려줌")
        if called:
            failures.append("레지스트리가 판정했는데 원본을 불렀음")

        prebuilt_image._registry_probe = lambda url, token: False
        if asyncio.run(plain._image_exists()) is not False:
            failures.append("레지스트리가 없다고 했는데 안 그대로 돌려줌")
        if called:
            failures.append("레지스트리가 판정했는데 원본을 불렀음")

        # When it cannot decide, hand over to the original.
        prebuilt_image._registry_probe = lambda url, token: None
        if asyncio.run(plain._image_exists()) is not False:
            failures.append("판정 실패 시 원본 결과를 안 돌려줌")
        if not called:
            failures.append("판정 실패 시 원본에 위임하지 않음")

        # Without a token, hand over to the original with the reason in the warning.
        called.clear()
        warnings: list[str] = []

        class _Logger:
            def warning(self, message):
                warnings.append(message)

        original_logger = plain.logger
        plain.logger = _Logger()
        prebuilt_image._access_token = lambda: (None, "rc=1 PERMISSION_DENIED")
        prebuilt_image._registry_probe = lambda url, token: True
        try:
            if asyncio.run(plain._image_exists()) is not False:
                failures.append("토큰이 없을 때 원본 결과를 안 돌려줌")
        finally:
            plain.logger = original_logger
        if not called:
            failures.append("토큰이 없을 때 원본에 위임하지 않음")
        if not any("PERMISSION_DENIED" in w for w in warnings):
            failures.append(f"토큰 실패 이유가 경고에 없음: {warnings!r}")
    finally:
        prebuilt_image._ORIGINAL_IMAGE_EXISTS = original
        prebuilt_image._access_token = original_token
        prebuilt_image._registry_probe = original_probe

    # How `_registry_probe` reads responses, with only http stubbed. 3xx must not read as
    # "exists", or the build is skipped and the pod cannot pull the image.
    class _Response:
        def __init__(self, status):
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    seen: list[urllib.request.Request] = []

    def _opener(status=None, error=None):
        class _Opener:
            def open(self, request, timeout=None):
                seen.append(request)
                if error is not None:
                    raise error
                return _Response(status)

        return _Opener()

    original_opener = prebuilt_image._NO_REDIRECT_OPENER
    url = "us-central1-docker.pkg.dev/p/r/task:tag"
    try:
        for label, opener, want in (
            ("200 은 있음", _opener(status=200), True),
            ("302 는 판정 안 함", _opener(status=302), None),
            (
                "404 는 없음",
                _opener(error=urllib.error.HTTPError(url, 404, "no", None, None)),
                False,
            ),
            (
                "405 는 없음",
                _opener(error=urllib.error.HTTPError(url, 405, "no", None, None)),
                False,
            ),
            (
                "403 은 판정 안 함",
                _opener(error=urllib.error.HTTPError(url, 403, "no", None, None)),
                None,
            ),
            ("연결 실패는 판정 안 함", _opener(error=OSError("boom")), None),
        ):
            prebuilt_image._NO_REDIRECT_OPENER = opener
            got = prebuilt_image._registry_probe(url, "stub-token")
            if got is not want:
                failures.append(f"{label}: {got!r} (기대 {want!r})")
    finally:
        prebuilt_image._NO_REDIRECT_OPENER = original_opener

    # The assembled v2 URL: a wrongly split coordinate gives a 404 that looks like "no image".
    want_url = "https://us-central1-docker.pkg.dev/v2/p/r/task/manifests/tag"
    if not seen:
        failures.append("_registry_probe 가 요청을 만들지 않음")
    elif seen[0].full_url != want_url:
        failures.append(f"v2 URL 조립 틀림: {seen[0].full_url!r} != {want_url!r}")
    elif seen[0].get_method() != "HEAD":
        failures.append(f"v2 조회가 HEAD 가 아님: {seen[0].get_method()!r}")

    # This module takes over build submission, since the original leaves no room for required flags.
    if not build_patched:
        failures.append("_build_and_push_image 가 build_and_push 로 교체되지 않음")

    # Submission argv; a wrong one runs as the default build SA or lacks a log location.
    submitted: list[list[str]] = []

    async def _spy(*argv, **_kwargs):
        submitted.append(list(argv))

        class _Done:
            returncode = 0

            async def communicate(self):
                return b"", b""

        return _Done()

    SA = "projects/p/serviceAccounts/harbor-task-build@p.iam.gserviceaccount.com"
    STAGING = "gs://p-cloudbuild-source/source"
    real_exec = asyncio.create_subprocess_exec
    asyncio.create_subprocess_exec = _spy
    os.environ[prebuilt_image.BUILD_SA_ENV] = SA
    os.environ[prebuilt_image.SOURCE_STAGING_ENV] = STAGING
    try:
        asyncio.run(prebuilt_image.build_and_push(plain))
        os.environ.pop(prebuilt_image.BUILD_SA_ENV)
        os.environ.pop(prebuilt_image.SOURCE_STAGING_ENV)
        asyncio.run(prebuilt_image.build_and_push(plain))
    finally:
        asyncio.create_subprocess_exec = real_exec
        os.environ.pop(prebuilt_image.BUILD_SA_ENV, None)
        os.environ.pop(prebuilt_image.SOURCE_STAGING_ENV, None)

    if len(submitted) != 2:
        failures.append(f"제출이 2번이 아님: {len(submitted)}")
    else:
        with_env, without_env = submitted
        if "--tag" in with_env:
            failures.append("--tag 로 제출함. 그 형태는 로깅 모드를 세울 수 없다")
        if "--config" not in with_env:
            failures.append("--config 가 없음")
        else:
            # Outside the build directory, or it would ride along in the build context.
            config = with_env[with_env.index("--config") + 1]
            if str(plain.environment_dir) in config:
                failures.append(f"설정 파일이 빌드 컨텍스트 안에 있음: {config}")
        if SA not in with_env:
            failures.append("--service-account 가 없음")
        if not any(arg.startswith(STAGING) for arg in with_env):
            failures.append("--gcs-source-staging-dir 가 없음")
        # Empty values add no flag, so infrastructure apply and merge do not block each other.
        if "--service-account" in without_env or "--gcs-source-staging-dir" in without_env:
            failures.append("환경변수가 비었는데 플래그를 붙임")

    # The coordinate comes from the original, not the swapped image_url, or a forced build of a
    # declared task would push to someone else's repo.
    submitted.clear()
    asyncio.create_subprocess_exec = _spy
    try:
        asyncio.run(prebuilt_image.build_and_push(declared))
    finally:
        asyncio.create_subprocess_exec = real_exec

    want_coordinate = prebuilt_image.ar_coordinate(declared)
    if submitted and not any(want_coordinate in arg for arg in submitted[0]):
        # The coordinate is in the config file, not argv.
        built = prebuilt_image._build_config(want_coordinate, declared)
        if DECLARED in built:
            failures.append(f"선언 좌표로 빌드함: {built}")

    # The push coordinate of an uppercase task name is lowercase.
    pushed: list[str] = []
    real_config = prebuilt_image._build_config

    def _spy_config(coordinate, env, mirror=""):
        pushed.append(coordinate)
        return real_config(coordinate, env, mirror)

    prebuilt_image._build_config = _spy_config
    asyncio.create_subprocess_exec = _spy
    try:
        asyncio.run(prebuilt_image.build_and_push(upper))
    finally:
        asyncio.create_subprocess_exec = real_exec
        prebuilt_image._build_config = real_config
    want_pushed = prebuilt_image._ORIGINAL_IMAGE_URL(upper).lower()
    if pushed != [want_pushed]:
        failures.append(
            f"대문자 task 의 push 좌표가 소문자가 아님: {pushed!r} != {[want_pushed]!r}"
        )

    # Registry project both missing and empty, since the server always sets the key.
    moved = _environment(None, tmp, project_id=CLUSTER_PROJECT)
    in_cluster = prebuilt_image._ORIGINAL_IMAGE_URL(moved).lower()
    in_registry = prebuilt_image._ORIGINAL_IMAGE_URL(plain).lower()
    if f"/{CLUSTER_PROJECT}/" not in in_cluster or f"/{REGISTRY_PROJECT}/" not in in_registry:
        failures.append(f"5e 의 전제가 틀림: {in_cluster!r}, {in_registry!r}")

    def _submit(env) -> tuple[list[str], list[str]]:
        """The argv `build_and_push` produced and the coordinate the config function received."""
        submitted.clear()
        configured: list[str] = []

        def _spy_config(coordinate, env, mirror=""):
            configured.append(coordinate)
            return real_config(coordinate, env, mirror)

        prebuilt_image._build_config = _spy_config
        asyncio.create_subprocess_exec = _spy
        try:
            asyncio.run(prebuilt_image.build_and_push(env))
        finally:
            asyncio.create_subprocess_exec = real_exec
            prebuilt_image._build_config = real_config
        return (submitted[0] if submitted else []), configured

    def _describe(env) -> list[str]:
        """The argv produced when the v2 lookup could not decide and fell
        back to harbor's original `_image_exists`."""
        described: list[list[str]] = []

        async def _spy_describe(*argv, **_kwargs):
            described.append(list(argv))

            class _Done:
                returncode = 0

                async def wait(self):
                    return 0

            return _Done()

        saved = (prebuilt_image._access_token, prebuilt_image._registry_probe)
        prebuilt_image._access_token = lambda: ("stub-token", "")
        prebuilt_image._registry_probe = lambda url, token: None
        asyncio.create_subprocess_exec = _spy_describe
        try:
            asyncio.run(env._image_exists())
        finally:
            asyncio.create_subprocess_exec = real_exec
            prebuilt_image._access_token, prebuilt_image._registry_probe = saved
        return described[0] if described else []

    def _flag(argv: list[str], name: str) -> str | None:
        return argv[argv.index(name) + 1] if name in argv else None

    try:
        for label, value, want_coordinate, want_project in (
            ("없음", None, in_cluster, CLUSTER_PROJECT),
            ("빈 문자열", "", in_cluster, CLUSTER_PROJECT),
            ("값 있음", REGISTRY_PROJECT, in_registry, REGISTRY_PROJECT),
        ):
            if value is None:
                os.environ.pop(REGISTRY_PROJECT_ENV_NAME, None)
            else:
                os.environ[REGISTRY_PROJECT_ENV_NAME] = value
            got = prebuilt_image.ar_coordinate(moved)
            if got != want_coordinate:
                failures.append(f"저장소 프로젝트 {label}: 좌표 {got!r} != {want_coordinate!r}")
            got = moved._get_image_url()
            if got != want_coordinate:
                failures.append(
                    f"저장소 프로젝트 {label}: pod 이미지 {got!r} != {want_coordinate!r}"
                )
            argv, configured = _submit(moved)
            if configured != [want_coordinate]:
                failures.append(
                    f"저장소 프로젝트 {label}: push 좌표 {configured!r} != {[want_coordinate]!r}"
                )
            project = _flag(argv, "--project")
            if project != want_project:
                failures.append(
                    f"저장소 프로젝트 {label}: --project {project!r} != {want_project!r}"
                )
            region = _flag(argv, "--region")
            if region != moved.region:
                failures.append(f"저장소 프로젝트 {label}: --region {region!r} != {moved.region!r}")
            described = _describe(moved)
            if want_coordinate not in described or _flag(described, "--project") != want_project:
                failures.append(f"저장소 프로젝트 {label}: 원본 존재 조회 {described!r}")
    finally:
        os.environ.pop(REGISTRY_PROJECT_ENV_NAME, None)

    # Pull from the mirror and tag with the original name, without editing the Dockerfile whose
    # content hash is the tag.
    BASE_MIRROR = "us-central1-docker.pkg.dev/example-registry-project/dockerhub-cache"
    (plain.environment_dir / "Dockerfile").write_text(
        "FROM python:3.11-slim AS builder\nRUN true\n"
        "FROM builder\nFROM ghcr.io/o/i:1\nFROM swebench/sweb.eval.x86_64.django:latest\n"
    )
    with_mirror = yaml.safe_load(prebuilt_image._build_config("coord", plain, BASE_MIRROR))
    without = yaml.safe_load(prebuilt_image._build_config("coord", plain, ""))

    pulled = [s["args"][1] for s in with_mirror["steps"] if s["args"][0] == "pull"]
    tagged = [s["args"][2] for s in with_mirror["steps"] if s["args"][0] == "tag"]
    builds = [s for s in with_mirror["steps"] if s["args"][0] == "build"]

    for ok, message in (
        (
            f"{BASE_MIRROR}/library/python:3.11-slim" in pulled,
            f"공식 이미지 FROM 이 library/ 로 미러를 타지 않음: {pulled}",
        ),
        (
            f"{BASE_MIRROR}/swebench/sweb.eval.x86_64.django:latest" in pulled,
            f"네임스페이스 있는 FROM 이 미러를 타지 않음: {pulled}",
        ),
        (
            not any("ghcr.io" in name for name in pulled),
            f"호스트가 명시된 FROM 을 미러로 보냄: {pulled}",
        ),
        ("builder" not in tagged, f"앞 스테이지 이름을 pull 대상으로 삼음: {tagged}"),
        # The tag target must be the original name the Dockerfile used.
        ("python:3.11-slim" in tagged, f"원래 이름으로 태그하지 않음: {tagged}"),
        (
            all(step.get("allowFailure") for step in with_mirror["steps"][:-1]),
            "미러에 없는 베이스가 빌드를 죽인다. allowFailure 가 없음",
        ),
        # `--pull` would ignore local tags.
        (
            len(builds) == 1 and "--pull" not in builds[0]["args"],
            f"build 단계가 하나가 아니거나 --pull 이 붙음: {builds}",
        ),
        (
            with_mirror["images"] == ["coord"]
            and with_mirror["options"].get("logging") == "CLOUD_LOGGING_ONLY",
            f"images·logging 이 틀림: {with_mirror}",
        ),
        (
            len(without["steps"]) == 1,
            f"BASE_MIRROR_ENV 가 비었는데 미러 단계를 넣음: {without['steps']}",
        ),
    ):
        if not ok:
            failures.append(message)

    # Mirror rewrite: only Docker Hub coordinates, and only when MIRROR_ENV is set.
    MIRROR = "us-central1-docker.pkg.dev/example-registry-project/dockerhub-cache"

    # Missing and empty both mean no rewrite; production always sets the key, often empty.
    os.environ.pop(MIRROR_ENV_NAME, None)
    got = declared._get_image_url()
    if got != DECLARED:
        failures.append(f"MIRROR_ENV 없을 때 rewrite됨: {got!r}")

    os.environ[MIRROR_ENV_NAME] = ""
    got = declared._get_image_url()
    if got != DECLARED:
        failures.append(f"MIRROR_ENV 빈 문자열일 때 rewrite됨: {got!r}")

    # A trailing slash or whitespace is normalized (guards against operator typos).
    os.environ[MIRROR_ENV_NAME] = f"  {MIRROR}/  "

    # Implicit docker.io with a namespace.
    got = declared._get_image_url()
    want = f"{MIRROR}/{DECLARED}"
    if got != want:
        failures.append(f"네임스페이스 있는 좌표 rewrite 틀림: {got!r} != {want!r}")

    # An official image without `/` implies `library/` (e.g. debian, busybox).
    official = _environment("debian:bookworm-slim", tmp)
    got = official._get_image_url()
    want = f"{MIRROR}/library/debian:bookworm-slim"
    if got != want:
        failures.append(f"공식 이미지 rewrite 틀림: {got!r} != {want!r}")

    # A named host (`ghcr.io/...`) cannot go through the Docker Hub mirror, so it passes as is.
    hosted = "ghcr.io/foo/bar:v1"
    explicit_host = _environment(hosted, tmp)
    got = explicit_host._get_image_url()
    if got != hosted:
        failures.append(f"호스트 명시 좌표가 통과되지 않음: {got!r} != {hosted!r}")

    # Naming the host as `docker.io`/`index.docker.io` is still Docker Hub, so it is rewritten.
    want_hub = f"{MIRROR}/{DECLARED}"
    for host in ("docker.io", "index.docker.io"):
        explicit_hub = f"{host}/{DECLARED}"
        env = _environment(explicit_hub, tmp)
        got = env._get_image_url()
        if got != want_hub:
            failures.append(f"{host} 명시 좌표 rewrite 틀림: {got!r} != {want_hub!r}")

    # Digest coordinates are rewritten by the same rule as tags.
    digest = "alexgshaw/log-summary-date-ranges@sha256:" + "a" * 64
    env = _environment(digest, tmp)
    got = env._get_image_url()
    want_digest = f"{MIRROR}/{digest}"
    if got != want_digest:
        failures.append(f"다이제스트 좌표 rewrite 틀림: {got!r} != {want_digest!r}")

    os.environ.pop(MIRROR_ENV_NAME, None)

    # With a declaration the environment is created even without a Dockerfile; without one the
    # original check still blocks.
    if GKEEnvironment._validate_definition is not prebuilt_image.validate_definition:
        failures.append("_validate_definition 이 교체되지 않음")
    try:
        _environment(DECLARED, tempfile.mkdtemp(), dockerfile=False)
    except FileNotFoundError as exc:
        failures.append(f"선언이 있는데 Dockerfile 을 요구함: {exc}")
    try:
        _environment(None, tempfile.mkdtemp(), dockerfile=False)
        failures.append("선언도 Dockerfile 도 없는데 환경을 만듦")
    except FileNotFoundError:
        pass

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 비-compose 확인, 선언 이미지 사용, 원본 위임, 대문자 task 소문자 좌표, "
        "조회 4갈래, 응답 해석 6종, v2 URL 조립, "
        "빌드 제출(교체·플래그·좌표·FROM 캐시), 저장소 프로젝트(좌표·--project), "
        "미러 rewrite(네임스페이스/공식이미지/호스트명시통과/docker.io명시/다이제스트), 교체 확인, "
        "선언 있는 task 의 Dockerfile 면제"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
