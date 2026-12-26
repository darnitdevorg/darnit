"""Dependency manifest parsing for threat model confidence scoring.

Parses pyproject.toml, package.json, requirements.txt, and go.mod to
determine what the project actually depends on.  This provides a
high-confidence signal that a technology is genuinely *used* (vs merely
referenced in a regex or comment).
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from typing import Any

from darnit.core.logging import get_logger
from darnit.core.repo_files import open_in_repository

logger = get_logger("threat_model.dependencies")

# Maps dependency names (lowercase) to the datastore / framework / auth
# identifiers used elsewhere in the threat-model patterns module.
# A single dependency may map to multiple identifiers (e.g. "prisma" relates
# to both the prisma ORM and whatever DB it targets).
_DEPENDENCY_MAP: dict[str, list[str]] = {
    # --- Databases / datastores ---
    "psycopg": ["postgresql"],
    "psycopg2": ["postgresql"],
    "psycopg2-binary": ["postgresql"],
    "asyncpg": ["postgresql"],
    "pg": ["postgresql"],
    "postgres": ["postgresql"],
    "pg-promise": ["postgresql"],
    "github.com/lib/pq": ["postgresql"],
    "github.com/jackc/pgx": ["postgresql"],
    "pq": ["postgresql"],
    "pgx": ["postgresql"],
    "pymysql": ["mysql"],
    "mysqlclient": ["mysql"],
    "mysql2": ["mysql"],
    "mysql": ["mysql"],
    "github.com/go-sql-driver/mysql": ["mysql"],
    "pymongo": ["mongodb"],
    "mongoose": ["mongodb"],
    "mongodb": ["mongodb"],
    "go.mongodb.org/mongo-driver": ["mongodb"],
    "mongo-driver": ["mongodb"],
    "redis": ["redis"],
    "ioredis": ["redis"],
    "aioredis": ["redis"],
    "github.com/redis/go-redis": ["redis"],
    "github.com/go-redis/redis": ["redis"],
    "go-redis": ["redis"],
    "sqlite3": ["sqlite"],
    "better-sqlite3": ["sqlite"],
    "aiosqlite": ["sqlite"],
    "github.com/mattn/go-sqlite3": ["sqlite"],
    "go-sqlite3": ["sqlite"],
    "modernc.org/sqlite": ["sqlite"],
    "boto3": ["s3"],
    "@aws-sdk/client-s3": ["s3"],
    "@prisma/client": ["prisma"],
    "prisma": ["prisma"],
    "drizzle-orm": ["drizzle"],
    "gorm.io/gorm": ["gorm"],
    "gorm": ["gorm"],
    "entgo.io/ent": ["ent"],
    "ent": ["ent"],
    "@supabase/supabase-js": ["supabase"],
    "supabase": ["supabase"],
    # --- Frameworks ---
    "next": ["nextjs"],
    "express": ["express"],
    "fastapi": ["fastapi"],
    "django": ["django"],
    "flask": ["flask"],
    "react": ["react"],
    "vue": ["vue"],
    "nuxt": ["vue"],
    "github.com/gin-gonic/gin": ["gin"],
    "gin": ["gin"],
    "github.com/labstack/echo": ["echo"],
    "echo": ["echo"],
    "github.com/gofiber/fiber": ["fiber"],
    "fiber": ["fiber"],
    "github.com/go-chi/chi": ["chi"],
    "chi": ["chi"],
    "github.com/gorilla/mux": ["gorilla"],
    "mux": ["gorilla"],
    "github.com/julienschmidt/httprouter": ["httprouter"],
    "httprouter": ["httprouter"],
    "github.com/valyala/fasthttp": ["fasthttp"],
    "fasthttp": ["fasthttp"],
    "github.com/beego/beego": ["beego"],
    "beego": ["beego"],
    # --- Auth ---
    "next-auth": ["nextauth"],
    "@clerk/nextjs": ["clerk"],
    "passport": ["passport"],
    "jsonwebtoken": ["jwt"],
    "jose": ["jwt"],
    "@auth/core": ["jwt"],
    "firebase": ["firebase_auth"],
    "@auth0/nextjs-auth0": ["auth0"],
    "auth0": ["auth0"],
}


def parse_dependency_manifests(repo_path: str) -> set[str]:
    """Return the set of technology identifiers declared in dependency manifests.

    Scans pyproject.toml, setup.cfg, requirements*.txt, package.json, and
    go.mod.  Returns identifiers like ``"postgresql"``, ``"fastapi"`` etc. that
    can be compared against pattern-based detection results to assign confidence.
    """
    declared: set[str] = set()

    _parse_pyproject_toml(repo_path, declared)
    _parse_requirements_txt(repo_path, declared)
    _parse_package_json(repo_path, declared)
    _parse_go_mod(repo_path, declared)

    if declared:
        logger.debug("Dependencies from manifests: %s", sorted(declared))
    return declared


# ---------------------------------------------------------------------------
# Individual parsers
# ---------------------------------------------------------------------------


def _normalise_dep_name(raw: str) -> str:
    """Normalise a dependency name for lookup (lowercase, strip extras/version)."""
    name = raw.strip()
    # Preserve scoped npm packages like @prisma/client
    if name.startswith("@"):
        # Strip version specifier after the package name
        name = re.split(r"[\[>=<~!;\s]", name)[0]
        return name.lower()
    # Strip extras like psycopg2[binary] or version specifiers
    name = re.split(r"[\[>=<~!;@\s]", name)[0]
    return name.lower().replace("_", "-")


def _add_matches(dep_name: str, declared: set[str]) -> None:
    norm = _normalise_dep_name(dep_name)
    if norm in _DEPENDENCY_MAP:
        declared.update(_DEPENDENCY_MAP[norm])


def _table(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _pyproject_dependencies(data: dict[str, Any]) -> list[str]:
    """Dependencies a ``pyproject.toml`` declares: PEP 621 and PEP 735 specifiers, and Poetry package names."""
    project = _table(data.get("project"))
    lists = [
        project.get("dependencies"),
        *_table(project.get("optional-dependencies")).values(),
        *_table(data.get("dependency-groups")).values(),
    ]
    declared = [item for items in lists if isinstance(items, list) for item in items if isinstance(item, str)]

    poetry = _table(_table(data.get("tool")).get("poetry"))
    groups = [_table(group) for group in _table(poetry.get("group")).values()]
    for table in (poetry, *groups):
        declared += _table(table.get("dependencies"))
    declared += _table(poetry.get("dev-dependencies"))
    return declared


def _parse_pyproject_toml(repo_path: str, declared: set[str]) -> None:
    """Parse pyproject.toml for dependencies."""
    # Walk to find pyproject.toml files (monorepos may have several)
    for root, dirs, files in os.walk(repo_path):
        dirs[:] = [
            d
            for d in dirs
            if d
            not in {
                "node_modules",
                ".git",
                "venv",
                ".venv",
                "__pycache__",
                "dist",
                "build",
                "env",
            }
        ]
        if "pyproject.toml" not in files:
            continue
        path = os.path.join(root, "pyproject.toml")
        try:
            content = _read_file(repo_path, path)
        except OSError:
            continue

        try:
            data = tomllib.loads(content.removeprefix("\ufeff"))
        except tomllib.TOMLDecodeError as e:
            logger.debug("could not parse %s: %s", path, e)
            continue
        for dependency in _pyproject_dependencies(data):
            _add_matches(dependency, declared)


def _parse_requirements_txt(repo_path: str, declared: set[str]) -> None:
    """Parse requirements*.txt files."""
    for name in os.listdir(repo_path):
        if name.startswith("requirements") and name.endswith(".txt"):
            path = os.path.join(repo_path, name)
            try:
                content = _read_file(repo_path, path)
            except OSError:
                continue
            for line in content.splitlines():
                line = line.strip()
                if not line or line.startswith("#") or line.startswith("-"):
                    continue
                _add_matches(line, declared)


def _parse_package_json(repo_path: str, declared: set[str]) -> None:
    """Parse package.json for dependencies and devDependencies."""
    path = os.path.join(repo_path, "package.json")
    if not os.path.isfile(path):
        return
    try:
        content = _read_file(repo_path, path)
        data: dict[str, Any] = json.loads(content)
    except (OSError, json.JSONDecodeError):
        return

    for section in ("dependencies", "devDependencies", "peerDependencies"):
        deps = data.get(section, {})
        if isinstance(deps, dict):
            for dep_name in deps:
                _add_matches(dep_name, declared)


def _parse_go_mod(repo_path: str, declared: set[str]) -> None:
    """Parse go.mod for require directives."""
    path = os.path.join(repo_path, "go.mod")
    if not os.path.isfile(path):
        return
    try:
        content = _read_file(repo_path, path)
    except OSError:
        return

    in_require_block = False
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        if line.startswith("require") and "(" in line:
            if ")" not in line:
                in_require_block = True
            continue
        if in_require_block:
            if line.startswith(")"):
                in_require_block = False
                continue
            match = re.match(r"^(?:require\s+)?([a-zA-Z0-9.\-_/]+)\s+v[0-9]", line)
        else:
            match = re.match(r"^require\s+([a-zA-Z0-9.\-_/]+)\s+v[0-9]", line)
        if match:
            raw_module = match.group(1)
            unversioned = re.sub(r"/v[0-9]+$", "", raw_module)
            base = unversioned.split("/")[-1]
            _add_matches(raw_module, declared)
            _add_matches(unversioned, declared)
            _add_matches(base, declared)


def _read_file(repo_path: str, path: str) -> str:
    with open_in_repository(repo_path, path, errors="ignore", encoding="utf-8") as f:
        return f.read()


__all__ = ["parse_dependency_manifests"]
