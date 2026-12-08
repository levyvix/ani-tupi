"""Architectural guard for the ``services/`` layer (spec: service-module-layout).

Three rules, checked by walking the AST of every module under ``services/``:

1. Every service module declares its public API through ``__all__``.
2. No module imports a ``_``-prefixed symbol from another ``services/`` module.
   A helper needed outside its own module must be promoted to a public name.
3. Anime, AniList, and manga package ``__init__.py`` files expose lazy
   re-exports through ``__all__`` and ``__getattr__`` without importing service
   implementations eagerly. Other service package layouts remain unchanged.

Without this guard all three rules are conventions that erode on the next feature.
"""

import ast
from pathlib import Path

SERVICES_ROOT = Path(__file__).resolve().parent.parent / "services"
LAZY_EXPORT_PACKAGES = {"services.anime", "services.anilist", "services.manga"}


def _service_modules() -> list[Path]:
    return sorted(SERVICES_ROOT.rglob("*.py"))


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _module_name(path: Path) -> str:
    relative = path.relative_to(SERVICES_ROOT.parent).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _resolve_from_import(node: ast.ImportFrom, module_name: str) -> str | None:
    """Return the absolute module a ``from ... import`` targets, if any."""
    if node.level == 0:
        return node.module
    package_parts = module_name.split(".")
    # A relative import inside a package resolves against the package itself.
    base = package_parts[: len(package_parts) - (node.level - 1)]
    return ".".join(base + ([node.module] if node.module else []))


def _private_cross_module_imports(path: Path) -> list[str]:
    module_name = _module_name(path)
    violations: list[str] = []

    for node in ast.walk(_parse(path)):
        if not isinstance(node, ast.ImportFrom):
            continue
        target = _resolve_from_import(node, module_name)
        if not target or not target.startswith("services"):
            continue
        if target == module_name:
            continue
        for alias in node.names:
            if alias.name.startswith("_"):
                violations.append(f"{module_name} imports {alias.name!r} from {target}")

    return violations


def _declares_all(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.Assign)
        and any(getattr(target, "id", "") == "__all__" for target in node.targets)
        for node in tree.body
    )


def test_every_service_module_declares_its_public_surface():
    violations = [
        str(path.relative_to(SERVICES_ROOT.parent))
        for path in _service_modules()
        if path.name != "__init__.py" and not _declares_all(_parse(path))
    ]

    assert not violations, (
        "Every module under services/ must declare its public API through "
        "__all__; symbols left out of it are internal to the module:\n  " + "\n  ".join(violations)
    )


def test_no_private_symbol_crosses_a_service_module_boundary():
    violations = [v for path in _service_modules() for v in _private_cross_module_imports(path)]

    assert not violations, (
        "Private (``_``-prefixed) symbols must not cross service module "
        "boundaries. Promote them to public names and add them to __all__:\n  "
        + "\n  ".join(violations)
    )


def test_service_package_inits_use_lazy_reexports():
    violations: list[str] = []

    for path in SERVICES_ROOT.rglob("__init__.py"):
        tree = _parse(path)
        module_name = _module_name(path)
        definitions = [
            node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ]
        unexpected_definitions = [
            node
            for node in definitions
            if not isinstance(node, ast.FunctionDef) or node.name != "__getattr__"
        ]
        if unexpected_definitions:
            violations.extend(
                f"{path.relative_to(SERVICES_ROOT.parent)} defines {node.name!r} at line {node.lineno}"
                for node in unexpected_definitions
            )

        if module_name not in LAZY_EXPORT_PACKAGES:
            continue

        if not _declares_all(tree):
            violations.append(f"{path.relative_to(SERVICES_ROOT.parent)} does not declare __all__")
        if not any(
            isinstance(node, ast.FunctionDef) and node.name == "__getattr__" for node in definitions
        ):
            violations.append(
                f"{path.relative_to(SERVICES_ROOT.parent)} does not provide lazy re-exports"
            )
        eager_service_imports = [
            node
            for node in tree.body
            if isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith(("services.", "utils."))
        ]
        if eager_service_imports:
            violations.append(
                f"{path.relative_to(SERVICES_ROOT.parent)} imports implementation modules eagerly"
            )

    assert not violations, (
        "Service package __init__.py files must keep implementation imports lazy:\n  "
        + "\n  ".join(violations)
    )
