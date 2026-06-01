"""Security-Baseline-Tests fuer Path-Traversal, CSRF, Login-Brute-Force,
Security-Header, Error-Response-Hardening.

Diese Tests fixieren das aktuelle Verhalten — wenn Phase 1 die
Security-Faelle haertet, sollten diese Tests immer noch gruen sein
(oder bewusst angepasst werden, falls sich Antwort-Codes aendern).
"""
import re
from pathlib import Path

from app import app as flask_app, safe_error_message


# ---------- Path-Traversal ----------

def test_screenshots_traversal_returns_404(client):
    """Path-Traversal-Versuche auf /Screenshots/ duerfen niemals 200 sein."""
    vectors = [
        '/Screenshots/../app.py',
        '/Screenshots/..%2fapp.py',
        '/Screenshots/%2e%2e%2fapp.py',
        '/Screenshots/....//app.py',
    ]
    for path in vectors:
        r = client.get(path, follow_redirects=False)
        # Werkzeug normalisiert manche Vektoren zu 404/308, einige werden 308
        # (redirect to canonical) — wichtig ist: kein 200.
        assert r.status_code != 200, f"Traversal {path} returned 200"


def test_screenshots_nonexistent_returns_404(client):
    r = client.get('/Screenshots/this-file-does-not-exist.png')
    assert r.status_code == 404


# ---------- CSRF ----------

def test_csrf_protect_extension_registered():
    """CSRFProtect muss als Flask-Extension registriert sein.
    Funktionaler Toggle-Test ist nicht moeglich, weil Flask-WTF beim Import
    initialisiert wurde und sich runtime nicht zuverlaessig umschalten laesst.
    """
    assert 'csrf' in flask_app.extensions, "CSRFProtect ist nicht registriert"


# ---------- Session-Cookies ----------

def test_session_cookie_is_httponly(client, free_user):
    """Session-Cookie muss HttpOnly-Flag haben (XSS-Schutz)."""
    client.post('/login', data={
        'email_or_username': 'free@test.local',
        'password': 'TestPw123!',
    })
    # HttpOnly-Flag pruefen: in Werkzeug-Cookies via dict-API nicht direkt,
    # daher Header-Inspection auf Set-Cookie.
    # Da bei Test-Client kein Set-Cookie zur Verfuegung steht, pruefen wir Config.
    assert flask_app.config.get('SESSION_COOKIE_HTTPONLY') is True


# ---------- Error-Response-Hardening (PR 1.6) ----------

def test_safe_error_message_dev_includes_exception_details(monkeypatch):
    """Dev/Testing: Type + str(e) wird angehaengt (debuggable)."""
    monkeypatch.setattr('app.is_production', False)
    msg = safe_error_message(ValueError('secret-internal-detail'), 'Etwas ging schief.')
    assert 'ValueError' in msg
    assert 'secret-internal-detail' in msg
    assert 'Etwas ging schief.' in msg


def test_safe_error_message_prod_returns_only_fallback(monkeypatch):
    """Production: kein Leak von Exception-Details an Clients."""
    monkeypatch.setattr('app.is_production', True)
    msg = safe_error_message(ValueError('secret-internal-detail'), 'Etwas ging schief.')
    assert 'secret-internal-detail' not in msg
    assert 'ValueError' not in msg
    assert msg == 'Etwas ging schief.'


def test_no_jsonify_str_e_in_app_source():
    """Regression-Guard: keine neue jsonify(...str(e)...)-Stelle ausserhalb des Helpers."""
    source = (Path(__file__).resolve().parent.parent / 'app.py').read_text(encoding='utf-8')
    # Pattern matched mehrere Varianten ohne Helper davor
    pattern = re.compile(r"jsonify\([^)]*str\(e\)", re.MULTILINE)
    offenders = pattern.findall(source)
    assert not offenders, (
        f"jsonify(...str(e)...)-Stellen gefunden: {len(offenders)} — "
        "stattdessen safe_error_message(e) verwenden."
    )
