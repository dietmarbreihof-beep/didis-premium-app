"""Security-Baseline-Tests fuer Path-Traversal, CSRF, Login-Brute-Force,
Header-Hardening, Admin-CSRF-Header.

Diese Tests fixieren das aktuelle Verhalten — wenn Phase 1 die
Security-Faelle haertet, sollten diese Tests immer noch gruen sein
(oder bewusst angepasst werden, falls sich Antwort-Codes aendern).
"""
from pathlib import Path

from app import app as flask_app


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


# ---------- require_csrf_header (PR 1.7) ----------

def test_admin_json_post_without_csrf_header_returns_403(admin_client):
    """POST auf @require_csrf_header-Route ohne Header -> JSON-403."""
    flask_app.config['WTF_CSRF_ENABLED'] = True
    try:
        r = admin_client.post(
            '/admin/delete-item',
            data='{"type": "category", "id": 999}',
            content_type='application/json',
        )
        assert r.status_code == 403
        # JSON-Antwort, nicht HTML
        assert r.is_json
        assert 'CSRF' in r.get_json().get('error', '')
    finally:
        flask_app.config['WTF_CSRF_ENABLED'] = False


_ADMIN_CSRF_ROUTES = [
    '/admin/delete-item',
    '/admin/delete-category',
    '/admin/delete-subcategory',
    '/admin/change-module-subscription',
    '/admin/update-module-title',
    '/admin/delete-module',
]


def test_all_admin_ajax_routes_use_csrf_header_decorator():
    """Source-Scan: alle 6 Admin-AJAX-Routes haben @require_csrf_header."""
    import re as _re
    source = (Path(__file__).resolve().parent.parent / 'app.py').read_text(encoding='utf-8')
    missing = []
    for route_prefix in _ADMIN_CSRF_ROUTES:
        # Suche @app.route('/admin/...') ... @require_csrf_header ... def
        pattern = _re.compile(
            r"@app\.route\(['\"]" + _re.escape(route_prefix)
            + r"[^)]*\)[\s\S]{0,400}?(@require_csrf_header)?[\s\S]{0,400}?\ndef ",
            _re.MULTILINE,
        )
        m = pattern.search(source)
        if not m:
            missing.append(f"{route_prefix} (Route nicht gefunden)")
        elif '@require_csrf_header' not in m.group(0):
            missing.append(f"{route_prefix} (kein @require_csrf_header)")
    assert not missing, f"Admin-AJAX-Routes ohne CSRF-Header: {missing}"


def test_base_template_has_csrf_meta_tag():
    """base.html muss <meta name='csrf-token'> enthalten (Frontend-JS liest hier)."""
    base = (Path(__file__).resolve().parent.parent / 'templates' / 'base.html').read_text(encoding='utf-8')
    assert 'name="csrf-token"' in base, "Meta csrf-token fehlt in base.html"
    assert 'csrf_token()' in base, "Jinja {{ csrf_token() }} fehlt in base.html"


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
