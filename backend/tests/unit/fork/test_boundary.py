"""The runner image ships only this part of studio, so it imports no other studio module.

Only the terminus-2 module imports harbor: it is code inside harbor, which the backend lacks.
"""

import ast
from pathlib import Path

SOURCE = Path(__file__).parents[3] / "src" / "studio" / "fork"
FORBIDDEN = ("harbor", "studio", "analyst")
HARBOR_ALLOWED = SOURCE / "harnesses" / "terminus_2.py"


def _is_forbidden(name: str, forbidden: tuple[str, ...]) -> bool:
    if name == "studio.fork" or name.startswith("studio.fork."):
        return False
    return name.startswith(".") or name.split(".")[0] in forbidden


def test_only_the_terminus_2_module_imports_harbor():
    found = []
    for path in sorted(SOURCE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = ["." * node.level + (node.module or "")]
            else:
                continue
            forbidden = FORBIDDEN if path != HARBOR_ALLOWED else ("studio", "analyst")
            found += [f"{path.name}: {n}" for n in names if _is_forbidden(n, forbidden)]

    assert found == []
