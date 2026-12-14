#!/usr/bin/env python3
"""Strict SPDX AND/OR license compliance checker with PEP 508 markers & missing-package failure."""

from __future__ import annotations

import argparse
import importlib.metadata
import re
import sys
import tomllib
from pathlib import Path

ALLOWED_IDS = {
    "MIT",
    "MIT-0",
    "APACHE-2.0",
    "APACHE 2.0",
    "APACHE SOFTWARE LICENSE",
    "BSD",
    "BSD-2-CLAUSE",
    "BSD-3-CLAUSE",
    "BSD-3-CLAUSE-CLEAR",
    "BSD LICENSE",
    "ISC",
    "0BSD",
    "PSF-2.0",
    "PYTHON-2.0",
    "POSTGRESQL",
    "UNLICENSE",
    "CC0-1.0",
    "ZLIB",
    "BLUEOAK-1.0.0",
}

FORBIDDEN_SUBSTRINGS = ("GPL", "AGPL", "LGPL", "MPL", "CDDL", "SSPL", "CPAL", "EPL")
TOOLING_EXCLUDES = {"pip", "setuptools", "wheel"}


def _normalize_atom(raw: str) -> str:
    s = raw.strip().strip("()").strip()
    upper = s.upper()
    aliases = {
        "MIT LICENSE": "MIT",
        "THE MIT LICENSE (MIT)": "MIT",
        "APACHE LICENSE 2.0": "APACHE-2.0",
        "APACHE LICENSE, VERSION 2.0": "APACHE-2.0",
        "APACHE-2": "APACHE-2.0",
        "BSD 3-CLAUSE": "BSD-3-CLAUSE",
        "BSD 3-CLAUSE LICENSE": "BSD-3-CLAUSE",
        "3-CLAUSE BSD LICENSE": "BSD-3-CLAUSE",
        "NEW BSD LICENSE": "BSD-3-CLAUSE",
        "BSD 2-CLAUSE": "BSD-2-CLAUSE",
        "2-CLAUSE BSD LICENSE": "BSD-2-CLAUSE",
        "ISC LICENSE (ISCL)": "ISC",
        "ISC LICENSE": "ISC",
        "PYTHON SOFTWARE FOUNDATION LICENSE": "PSF-2.0",
    }
    return aliases.get(upper, upper)


def evaluate_spdx(expr: str) -> bool:
    if not expr or not expr.strip():
        return False
    raw_tokens = re.findall(r"\(|\)|\bAND\b|\bOR\b|(?:(?!\(|\)|\bAND\b|\bOR\b).)+", expr.strip())
    norm_tokens = [t.strip() for t in raw_tokens if t.strip()]
    pos = 0

    def parse_or() -> bool:
        nonlocal pos
        val = parse_and()
        while pos < len(norm_tokens) and norm_tokens[pos] == "OR":
            pos += 1
            rhs = parse_and()
            val = val or rhs
        return val

    def parse_and() -> bool:
        nonlocal pos
        val = parse_primary()
        while pos < len(norm_tokens) and norm_tokens[pos] == "AND":
            pos += 1
            rhs = parse_primary()
            val = val and rhs
        return val

    def parse_primary() -> bool:
        nonlocal pos
        if pos >= len(norm_tokens):
            return False
        tok = norm_tokens[pos]
        if tok == "(":
            pos += 1
            val = parse_or()
            if pos < len(norm_tokens) and norm_tokens[pos] == ")":
                pos += 1
            return val
        pos += 1
        atom = _normalize_atom(tok)
        if any(bad in atom for bad in FORBIDDEN_SUBSTRINGS):
            return False
        return atom in ALLOWED_IDS

    return parse_or() and pos == len(norm_tokens)


def extract_python_license(dist: importlib.metadata.Distribution) -> str:
    meta = dist.metadata
    spdx = (meta.get("License-Expression") or "").strip()
    if spdx:
        return spdx
    classifiers = [
        c.split("::")[-1].strip()
        for c in (meta.get_all("Classifier") or [])
        if c.startswith("License ::")
    ]
    if classifiers:
        return " OR ".join(classifiers)
    lic = (meta.get("License") or "").strip()
    if lic and len(lic) <= 120 and "\n" not in lic:
        return lic
    if lic:
        first = lic.splitlines()[0].strip().upper()
        if "MIT" in first:
            return "MIT"
        if "APACHE" in first:
            return "Apache-2.0"
        if "BSD" in first:
            return "BSD-3-Clause"
    return "UNKNOWN"


def _parse_req(req: str) -> tuple[str, list[str], str | None]:
    base, sep, marker = req.partition(";")
    marker_expr = marker.strip() if sep else None
    m = re.match(r"^\s*([A-Za-z0-9_.-]+)(?:\[([^\]]+)\])?", base.strip())
    if not m:
        return "", [], marker_expr
    name = m.group(1).lower().replace("_", "-")
    extras = [e.strip().lower() for e in (m.group(2) or "").split(",") if e.strip()]
    return name, extras, marker_expr


def _marker_active(marker_expr: str | None, enabled_extras: set[str]) -> bool:
    if not marker_expr:
        return True
    try:
        from packaging.markers import Marker  # type: ignore[import-not-found]

        marker = Marker(marker_expr)
        if "extra" in marker_expr:
            return any(marker.evaluate({"extra": ex}) for ex in enabled_extras)
        return marker.evaluate()
    except ImportError:
        extra_matches = re.findall(r"extra\s*==\s*['\"]([^'\"]+)['\"]", marker_expr)
        if extra_matches:
            return any(ex.lower() in enabled_extras for ex in extra_matches)
        py_lt = re.search(r"python_version\s*<\s*['\"](\d+)\.(\d+)['\"]", marker_expr)
        if py_lt:
            req_ver = (int(py_lt.group(1)), int(py_lt.group(2)))
            if sys.version_info[:2] >= req_ver:
                return False
        if "sys_platform == 'win32'" in marker_expr or 'sys_platform == "win32"' in marker_expr:
            return sys.platform == "win32"
        return True


def _collect_prod_python_names(pyproject_path: Path) -> tuple[set[str], list[str]]:
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    queue: list[tuple[str, set[str]]] = []
    for raw_req in data.get("project", {}).get("dependencies", []):
        name, extras, _ = _parse_req(raw_req)
        if name:
            queue.append((name, set(extras)))
    visited: dict[str, set[str]] = {}
    missing: list[str] = []
    while queue:
        cur, req_extras = queue.pop()
        prev_extras = visited.get(cur)
        if prev_extras is not None and req_extras.issubset(prev_extras):
            continue
        merged_extras = (prev_extras or set()) | req_extras
        visited[cur] = merged_extras
        try:
            dist = importlib.metadata.distribution(cur)
        except importlib.metadata.PackageNotFoundError:
            if cur not in missing:
                missing.append(cur)
            continue
        for req in dist.requires or []:
            dep_name, dep_extras, marker_expr = _parse_req(req)
            if not dep_name or not _marker_active(marker_expr, merged_extras):
                continue
            queue.append((dep_name, set(dep_extras)))
    return set(visited.keys()), missing


def check_python_packages(min_count: int, prod_pyproject: Path | None = None) -> list[str]:
    violations: list[str] = []
    allowed_names: set[str] | None = None
    if prod_pyproject is not None:
        allowed_names, missing = _collect_prod_python_names(prod_pyproject)
        for pkg in sorted(missing):
            violations.append(f"[python] required production package missing from environment: '{pkg}'")
    checked = 0
    for dist in sorted(importlib.metadata.distributions(), key=lambda d: (d.metadata.get("Name") or "").lower()):
        name = (dist.metadata.get("Name") or "unknown").strip()
        norm = name.lower().replace("_", "-")
        if norm in TOOLING_EXCLUDES or norm == "rider-recruit-agent-engine":
            continue
        if allowed_names is not None and norm not in allowed_names:
            continue
        checked += 1
        lic = extract_python_license(dist)
        if not evaluate_spdx(lic):
            violations.append(f"[python] {name}: disallowed/unknown license '{lic}'")
    if checked < min_count:
        violations.append(f"[python] expected >= {min_count} packages, found only {checked} (guard against empty env)")
    mode = "prod-graph" if prod_pyproject else "all-installed"
    print(f"Python license audit ({mode}) checked {checked} packages; violations={len(violations)}")
    return violations


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--prod-from", type=Path, default=None, help="Audit runtime dependency graph from pyproject.toml")
    parser.add_argument("--all-installed", action="store_true", help="Audit all installed packages (for prod container)")
    parser.add_argument("--min-count", type=int, default=10)
    args = parser.parse_args()

    prod_path = None if args.all_installed else args.prod_from
    violations = check_python_packages(min_count=args.min_count, prod_pyproject=prod_path)
    if violations:
        for v in violations:
            print("FAIL:", v, file=sys.stderr)
        return 1
    print("OK: All checked dependencies satisfy MIT / Apache-2.0 / BSD / ISC / PSF / PostgreSQL policy.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
