"""Stage the Python source closure for the standalone Paper service."""

import ast
from pathlib import Path

_ROOTS = (
    "gridlab.runtime.paper_campaign_workers",
    "gridlab.runtime.paper_campaign_history",
    "gridlab.runtime.paper_campaign_recovery",
    "gridlab.runtime.paired_capture",
)
_SHARED_TESTNET = {"testnet_identity", "testnet_clock_policy", "testnet_rules"}
_PREFIXES = (
    "gridlab.canonical", "gridlab.accounting", "gridlab.persistence", "gridlab.runtime",
    "gridlab.core",
    "gridlab.execution.exchange_rules", "gridlab.config",
)
_EMPTY_PACKAGES = {
    "gridlab", "gridlab.runtime", "gridlab.canonical", "gridlab.accounting",
    "gridlab.persistence", "gridlab.core", "gridlab.execution", "gridlab.config",
}


def _allowed(name):
    if name in _EMPTY_PACKAGES:
        return True
    if not any(name == prefix or name.startswith(prefix + ".") for prefix in _PREFIXES):
        return False
    leaf = name.rsplit(".", 1)[-1]
    return not leaf.startswith("testnet") or leaf in _SHARED_TESTNET


def stage_sources(repo: Path, dest: Path) -> tuple[str, ...]:
    """Copy a deterministic allowlisted source closure into a new gridlab tree."""
    source = repo / "gridlab" / "src"
    modules = {}
    for path in sorted((source / "gridlab").rglob("*.py")):
        parts = list(path.relative_to(source).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        modules[".".join(parts)] = path
    if (dest / "gridlab").exists():
        raise ValueError("Paper source destination already exists")
    pending = list(_ROOTS)
    selected = set()
    while pending:
        name = pending.pop()
        if name in selected or not _allowed(name) or name not in modules:
            continue
        selected.add(name)
        if name in _EMPTY_PACKAGES:
            continue
        path = modules[name]
        if path.is_symlink():
            raise ValueError("linked Paper source")
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        pending.extend(".".join(name.split(".")[:i]) for i in range(1, len(name.split("."))))
        for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
            if isinstance(node, ast.Import):
                pending.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    parts = package.split(".")
                    base = ".".join(parts[:len(parts) - node.level + 1] + ([base] if base else []))
                pending.append(base)
                pending.extend(base + "." + alias.name for alias in node.names)
    missing = set(_ROOTS) - selected
    if missing:
        raise ValueError(f"missing Paper source roots: {sorted(missing)}")
    written = []
    for name in sorted(selected):
        path = modules[name]
        relative = path.relative_to(source)
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b'"""Standalone Paper package."""\n' if name in _EMPTY_PACKAGES else path.read_bytes())
        written.append(relative.as_posix())
    return tuple(sorted(written))
