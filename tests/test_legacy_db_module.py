"""
Regression-Guards fuer Legacy-Module (PR 1.2).

`database.py` und `analytics_middleware.py` sind veralteter Code (siehe
DEPRECATED.md). Diese Tests sichern ab:
- Beide Module loesen beim Import DeprecationWarning aus.
- `database.db` ist NICHT `app.db` (kein versehentliches Mischen der Instanzen).
- Kein NEUER Production-Code darf aus `database` importieren.
"""
import os
import re
import subprocess
import sys
import warnings
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent


def _import_in_subprocess(module_name):
    """Importiert ein Modul in frischem Python-Subprozess mit Warning-Capture.

    Returns (returncode, stdout, stderr).
    """
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    # SECRET_KEY noetig, falls Submodul indirekt app importiert
    env.setdefault("SECRET_KEY", "test-key-for-subprocess")
    env.setdefault("FLASK_ENV", "testing")
    env.pop("DATABASE_URL", None)
    result = subprocess.run(
        [sys.executable, "-W", "always", "-c", f"import {module_name}"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    return result.returncode, result.stdout, result.stderr


def test_database_module_emits_deprecation_warning():
    rc, _stdout, stderr = _import_in_subprocess("database")
    assert rc == 0, f"Import sollte gelingen; stderr={stderr!r}"
    assert "DeprecationWarning" in stderr and "database.py" in stderr, (
        f"Erwartete DeprecationWarning fuer database.py; stderr={stderr!r}"
    )


def test_analytics_middleware_emits_deprecation_warning():
    # rc nicht erzwingen: analytics_middleware importiert optionale Library
    # `user_agents` (nicht in requirements.txt) — bestaerkt nur, dass es Legacy ist.
    # Pruefen: DeprecationWarning erscheint, bevor der Import scheitert.
    _rc, _stdout, stderr = _import_in_subprocess("analytics_middleware")
    assert (
        "DeprecationWarning" in stderr and "analytics_middleware" in stderr
    ), f"Erwartete DeprecationWarning fuer analytics_middleware; stderr={stderr!r}"


def test_database_db_is_not_app_db(app):
    """database.db ist eine separate SQLAlchemy-Instanz, nicht die aktive App-Instanz."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        import database  # noqa: F401  (test verifiziert Trennung der Instanzen)
    from app import db as app_db
    assert database.db is not app_db, (
        "database.db und app.db duerfen NICHT dieselbe Instanz sein"
    )


# Explizite Whitelist: nur diese Files duerfen aus `database` importieren.
# Erweitern nur, wenn ein neuer Legacy-Pfad bewusst toleriert wird.
_DATABASE_IMPORT_WHITELIST = {
    "database.py",                                  # selbst
    "analytics_middleware.py",                      # Legacy, isoliert via DeprecationWarning
    "migrate_analytics.py",                         # Einmaliges Legacy-Migrations-Script
    "migrations/register_trading_mit_risiko.py",    # Legacy-Migration (Phase 2: legacy_migrations/)
}

# Pfad-Prefixe, die ueberhaupt nicht gescannt werden (Tests, venvs, Worktrees)
_SCAN_EXCLUDED_PREFIXES = (
    "tests/",
    "flask-env",
    "flask-env-new",
    ".claude",
    ".venv",
    "venv",
)


def test_no_new_production_imports_from_database():
    """Regression-Guard: kein neues Production-File importiert aus database."""
    pattern = re.compile(
        r"^\s*(?:from\s+database\s+import|import\s+database)\b", re.MULTILINE
    )
    offenders = []
    for py in REPO_ROOT.rglob("*.py"):
        rel = py.relative_to(REPO_ROOT).as_posix()
        if rel in _DATABASE_IMPORT_WHITELIST:
            continue
        if any(rel.startswith(p) for p in _SCAN_EXCLUDED_PREFIXES):
            continue
        try:
            text = py.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if pattern.search(text):
            offenders.append(rel)
    assert not offenders, (
        f"Diese Files importieren aus database (nicht whitelisted): {offenders}. "
        "Stattdessen aus app.py importieren, oder bewusst die Whitelist erweitern."
    )
