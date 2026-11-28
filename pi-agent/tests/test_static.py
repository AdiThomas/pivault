"""Static proof that process spawning is confined to runner.py and never goes through a shell.

AST-based, so comments and strings cannot fool it and nothing needs to be imported.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import pivault_agent

PACKAGE_DIR = Path(pivault_agent.__file__).resolve().parent
SOURCES = sorted(PACKAGE_DIR.rglob("*.py"))
RUNNER = PACKAGE_DIR / "runner.py"

# Modules that can start processes or load arbitrary code.
SPAWNING_MODULES = {"subprocess", "pty", "popen2", "commands", "multiprocessing", "ctypes"}
DYNAMIC_MODULES = {"importlib", "runpy", "code", "pickle", "marshal", "shelve"}
OS_SPAWNERS = {"system", "popen", "startfile", "posix_spawn", "posix_spawnp", "fork", "forkpty"}
OS_SPAWNER_PREFIXES = ("exec", "spawn")
FORBIDDEN_BUILTINS = {"eval", "exec", "compile", "__import__"}
ASYNCIO_SPAWNERS = {"create_subprocess_exec", "create_subprocess_shell", "subprocess_exec"}


def _is_os_spawner(name: str) -> bool:
    return name in OS_SPAWNERS or name.startswith(OS_SPAWNER_PREFIXES)


def _violations(path: Path, *, allow_subprocess: bool) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []

    def flag(node: ast.AST, what: str) -> None:
        found.append(f"{path.name}:{getattr(node, 'lineno', '?')}: {what}")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root == "subprocess" and allow_subprocess:
                    continue
                if root in SPAWNING_MODULES | DYNAMIC_MODULES:
                    flag(node, f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if node.level == 0 and root in SPAWNING_MODULES | DYNAMIC_MODULES:
                if not (root == "subprocess" and allow_subprocess):
                    flag(node, f"from {node.module} import ...")
            if node.level == 0 and root == "os":
                for alias in node.names:
                    if _is_os_spawner(alias.name):
                        flag(node, f"from os import {alias.name}")
            if node.level == 0 and root == "asyncio":
                for alias in node.names:
                    if alias.name in ASYNCIO_SPAWNERS or alias.name == "subprocess":
                        flag(node, f"from asyncio import {alias.name}")
        elif isinstance(node, ast.Attribute):
            # os.system, os.popen, os.exec*, os.spawn*, asyncio.create_subprocess_*, x.subprocess
            if isinstance(node.value, ast.Name) and node.value.id == "os":
                if _is_os_spawner(node.attr):
                    flag(node, f"os.{node.attr}")
            if node.attr in ASYNCIO_SPAWNERS:
                flag(node, f".{node.attr}")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_BUILTINS:
            flag(node, f"builtin {node.id}")
        elif isinstance(node, ast.keyword) and node.arg == "shell":
            # Not even shell=False: the keyword simply must not appear.
            flag(node, "shell= keyword")
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg is None:
                    func = ast.unparse(node.func)
                    if func.startswith("subprocess."):
                        flag(node, f"**kwargs passed to {func}")
    return found


def test_package_has_the_expected_modules() -> None:
    names = {p.name for p in SOURCES}
    assert RUNNER.exists()
    assert {"app.py", "runner.py", "config.py", "jobs.py", "status.py", "__main__.py"} <= names


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_no_process_spawning_outside_runner(path: Path) -> None:
    assert _violations(path, allow_subprocess=(path == RUNNER)) == []


def test_runner_imports_subprocess_and_never_uses_a_shell() -> None:
    tree = ast.parse(RUNNER.read_text(encoding="utf-8"))
    imports = [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ]
    assert "subprocess" in imports
    calls = [
        ast.unparse(node.func)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func).startswith("subprocess.")
    ]
    # Exactly two spawn sites, both taking a list.
    assert sorted(calls) == ["subprocess.Popen", "subprocess.run"]
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert node.value not in {"sh", "bash", "/bin/sh", "/bin/bash", "-c"}


def test_the_checker_actually_catches_violations(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text(
        "import subprocess\n"
        "import os\n"
        "from os import popen\n"
        "import asyncio\n"
        "os.system('id')\n"
        "os.execv('/bin/sh', ['sh'])\n"
        "subprocess.run('id', shell=True)\n"
        "asyncio.create_subprocess_shell('id')\n"
        "eval('1')\n"
    )
    found = "\n".join(_violations(bad, allow_subprocess=False))
    for needle in (
        "import subprocess",
        "from os import popen",
        "os.system",
        "os.execv",
        "shell= keyword",
        ".create_subprocess_shell",
        "builtin eval",
    ):
        assert needle in found
    assert "shell= keyword" in "\n".join(_violations(bad, allow_subprocess=True))


def test_noqa_suppressions_only_in_runner() -> None:
    for path in SOURCES:
        if path != RUNNER:
            assert "noqa" not in path.read_text(encoding="utf-8"), path.name
