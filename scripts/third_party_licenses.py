"""Write docs/third-party-licenses.md from the backend and frontend lock files.

Run it with `make licenses` on Linux or macOS. It exits with 1 when a license needs review.
"""

import importlib.metadata
import json
import re
import subprocess
import sys
from pathlib import Path

from packaging.markers import Marker, default_environment
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "third-party-licenses.md"

# The server image is Linux on x86_64 or arm64; packages for other platforms never ship.
IMAGE_ENVIRONMENTS = [
    {
        **default_environment(),
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": machine,
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
    }
    for machine in ("x86_64", "aarch64")
]

PERMISSIVE = {
    "0BSD",
    "Apache-2.0",
    "BlueOak-1.0.0",
    "BSD",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "CC-BY-4.0",
    "CC0-1.0",
    "CNRI-Python",
    "ISC",
    "MIT",
    "MIT-0",
    "PSF-2.0",
    "Python-2.0",
    "Unlicense",
    "Zlib",
}
# Allowed with Apache-2.0 as long as the files are shipped unmodified.
WEAK_COPYLEFT = {"MPL-2.0", "OFL-1.1", "EPL-2.0", "CDDL-1.0"}

PERMISSIVE_STATUS, WEAK_STATUS, REVIEW_STATUS = 0, 1, 2
NOTES = {PERMISSIVE_STATUS: "", WEAK_STATUS: "Weak copyleft", REVIEW_STATUS: "Review"}

ALIASES = {
    "3-clause bsd license": "BSD-3-Clause",
    "apache 2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "bsd license": "BSD",
    "mit license": "MIT",
    "the mit license (mit)": "MIT",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "python software foundation license": "PSF-2.0",
}


def normalize(name: str) -> str:
    return ALIASES.get(name.strip().lower(), name.strip())


def classify(expression: str) -> int:
    """Status of an SPDX expression: OR takes the best side, AND the worst, AND binding tighter."""
    tokens = re.findall(r"\(|\)|[^\s()]+", expression)
    position = 0

    def take() -> str:
        nonlocal position
        position += 1
        return tokens[position - 1]

    def peek() -> str | None:
        return tokens[position] if position < len(tokens) else None

    def either() -> int:
        status = both()
        while peek() == "OR":
            take()
            status = min(status, both())
        return status

    def both() -> int:
        status = single()
        while peek() == "AND":
            take()
            status = max(status, single())
        return status

    def single() -> int:
        token = take()
        if token == "(":
            status = either()
            if take() != ")":
                raise ValueError(expression)
            return status
        # An exception such as `GPL-2.0-only WITH Classpath-exception-2.0` needs a person to judge.
        if peek() == "WITH":
            raise ValueError(expression)
        if token in PERMISSIVE:
            return PERMISSIVE_STATUS
        if token in WEAK_COPYLEFT:
            return WEAK_STATUS
        return REVIEW_STATUS

    try:
        status = either()
    except (IndexError, ValueError):
        return REVIEW_STATUS
    return status if peek() is None else REVIEW_STATUS


def python_license(distribution: importlib.metadata.Distribution) -> str:
    """License-Expression, else a short License field, else the License classifiers."""
    metadata = distribution.metadata
    if expression := metadata.get("License-Expression"):
        return expression
    field = (metadata.get("License") or "").strip()
    first_line = field.splitlines()[0].strip() if field else ""
    if first_line and (len(field) <= 40 or normalize(first_line) != first_line):
        name = normalize(first_line)
        if name not in ("BSD", "Dual License"):
            return name
    classifiers = [
        normalize(c.rsplit("::", 1)[1])
        for c in metadata.get_all("Classifier") or []
        if c.startswith("License :: OSI Approved ::")
    ]
    return " OR ".join(dict.fromkeys(classifiers)) or "UNKNOWN"


def image_requirements(exported: str) -> list[tuple[str, str]]:
    """Pinned requirements that install in the server image, without this repository's own."""
    requirements = []
    for line in exported.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s;]+)\s*(?:;\s*(.+))?$", line)
        # A direct reference such as `name @ git+...` must not leave the list unseen.
        if not match:
            raise ValueError(f"cannot read a pinned version from: {line}")
        name, version, marker = match.groups()
        if marker and not any(Marker(marker).evaluate(env) for env in IMAGE_ENVIRONMENTS):
            continue
        requirements.append((name, version))
    return requirements


def backend_packages() -> list[tuple[str, str, str]]:
    exported = subprocess.run(
        ["uv", "export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-project"],
        cwd=ROOT / "backend",
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    packages = []
    for name, version in image_requirements(exported):
        packages.append((canonicalize_name(name), version, installed_license(name, version)))
    return sorted(packages)


def installed_license(name: str, version: str) -> str:
    """License of the installed package; UNKNOWN unless the installed version is the locked one."""
    try:
        distribution = importlib.metadata.distribution(name)
    except importlib.metadata.PackageNotFoundError:
        return "UNKNOWN"
    if not same_version(distribution.version, version):
        return "UNKNOWN"
    return python_license(distribution)


def same_version(installed: str, locked: str) -> bool:
    try:
        return Version(installed) == Version(locked)
    except (InvalidVersion, TypeError):
        return installed == locked


def frontend_packages() -> list[tuple[str, str, str]]:
    lock = json.loads((ROOT / "frontend" / "package-lock.json").read_text())
    packages = set()
    for path, entry in lock["packages"].items():
        if not path or entry.get("dev") or entry.get("devOptional") or entry.get("link"):
            continue
        name = entry.get("name") or path.rsplit("node_modules/", 1)[1]
        packages.add((name, entry["version"], entry.get("license") or "UNKNOWN"))
    return sorted(packages)


def table(packages: list[tuple[str, str, str]]) -> list[str]:
    lines = ["| Package | Version | License | Note |", "|---|---|---|---|"]
    for name, version, license_name in packages:
        lines.append(f"| {name} | {version} | {license_name} | {NOTES[classify(license_name)]} |")
    return lines


def render(backend: list, frontend: list) -> str:
    counts = {status: 0 for status in NOTES}
    for _, _, license_name in backend + frontend:
        counts[classify(license_name)] += 1
    lines = [
        "# Third-party licenses",
        "",
        "Agent Studio is licensed under the Apache License 2.0.",
        "This page lists the third-party packages the server image is built from, direct and",
        "transitive, without development-only packages.",
        "The backend list holds the Python packages the server installs.",
        "The frontend list holds the npm production dependencies; the built web interface bundles",
        "only the part of them it imports.",
        "",
        "Do not edit this page by hand.",
        "Regenerate it with `make licenses` after a lock file changes.",
        "",
        "The Note column marks every license that is not permissive:",
        "",
        "- Weak copyleft: MPL-2.0, OFL-1.1 and similar licenses.",
        "  They are compatible with Apache-2.0 as long as the package ships unmodified.",
        "- Review: a license that may not be compatible with Apache-2.0, such as GPL or AGPL,",
        "  or a license the package does not declare.",
        "  `make licenses` fails while any package needs review.",
        "",
        "| | Packages |",
        "|---|---|",
        f"| Backend (Python) | {len(backend)} |",
        f"| Frontend (npm) | {len(frontend)} |",
        f"| Weak copyleft | {counts[WEAK_STATUS]} |",
        f"| Review | {counts[REVIEW_STATUS]} |",
        "",
        "## Backend (Python)",
        "",
        "From `backend/uv.lock`, for the Linux server image.",
        "",
        *table(backend),
        "",
        "## Frontend (npm)",
        "",
        "From `frontend/package-lock.json`.",
        "",
        *table(frontend),
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    backend, frontend = backend_packages(), frontend_packages()
    OUTPUT.write_text(render(backend, frontend))
    review = [p for p in backend + frontend if classify(p[2]) == REVIEW_STATUS]
    for name, version, license_name in review:
        print(f"needs review: {name} {version} ({license_name})", file=sys.stderr)
    print(f"wrote {OUTPUT.relative_to(ROOT)}")
    return 1 if review else 0


if __name__ == "__main__":
    sys.exit(main())
