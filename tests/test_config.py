"""
SECRET_KEY Regression-Guards (PR 1.1).

Sichern den Audit-Befund ab:
- Code liest SECRET_KEY nur aus ENV.
- Kein File-Fallback (.secret_key) im Code.
- Production ohne ENV -> ValueError beim App-Boot.
- Dev ohne ENV -> generierter Fallback (App startet, aber Warning).
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent


def test_secret_key_is_set(app):
    """app.secret_key ist gesetzt und ausreichend lang."""
    assert app.secret_key, "app.secret_key darf nicht leer sein"
    assert len(app.secret_key) >= 32, f"secret_key zu kurz: {len(app.secret_key)}"


def test_no_file_fallback_in_source():
    """app.py darf keinen .secret_key-File-Fallback enthalten (Regression-Guard).

    `app.secret_key` (Flask-Attribut) ist ok; geblockt wird nur die String-Literal
    ".secret_key" als Datei-Pfad (open(), Path-Konkatenation etc.).
    """
    source = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
    # File-Pfad-Muster: Quote + .secret_key (z.B. open('.secret_key'), '.secret_key' in Path-Bau)
    forbidden = re.findall(r"""['"]\.secret_key['"]""", source)
    assert not forbidden, (
        "app.py darf nicht auf .secret_key-Datei zugreifen (Plan PR 1.1). "
        f"Treffer: {forbidden!r}"
    )


def _boot_app_subprocess(env_overrides):
    """Bootet app.py in einem Subprozess mit gegebenen ENV-Overrides.

    Returns (returncode, stdout, stderr).
    """
    env = os.environ.copy()
    # Sicherstellen, dass kein bestehender SECRET_KEY durchrutscht
    env.pop("SECRET_KEY", None)
    env.pop("FLASK_ENV", None)
    env.update(env_overrides)
    # DATABASE_URL muss leer sein, damit init nicht versucht PG zu erreichen
    env.pop("DATABASE_URL", None)
    # Windows-Console (cp1252) crasht an Emoji-prints in app.py - UTF-8 erzwingen
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, "-c", "import app"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    return result.returncode, result.stdout, result.stderr


def test_production_without_secret_key_raises():
    """FLASK_ENV=production ohne SECRET_KEY -> Import schlaegt fehl (ValueError)."""
    rc, _stdout, stderr = _boot_app_subprocess({"FLASK_ENV": "production"})
    assert rc != 0, "Production ohne SECRET_KEY muss App-Boot abbrechen"
    assert "SECRET_KEY" in stderr, f"Erwartete SECRET_KEY-Fehlermeldung; stderr={stderr!r}"


def test_development_without_secret_key_uses_fallback():
    """FLASK_ENV=development ohne SECRET_KEY -> App startet mit Warning."""
    rc, _stdout, stderr = _boot_app_subprocess({"FLASK_ENV": "development"})
    assert rc == 0, f"Development ohne SECRET_KEY sollte starten; stderr={stderr!r}"
    assert "WARNING" in stderr or "WARNING" in _stdout, (
        "Dev-Fallback muss Warning ausgeben (Plan: fail loud)"
    )
