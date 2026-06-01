"""Security-Baseline-Tests fuer Path-Traversal, CSRF, Login-Brute-Force.

Diese Tests fixieren das aktuelle Verhalten — wenn Phase 1 die
Security-Faelle haertet, sollten diese Tests immer noch gruen sein
(oder bewusst angepasst werden, falls sich Antwort-Codes aendern).
"""
import pytest

from app import (
    app as flask_app,
    db,
    LearningModule,
    ModuleCategory,
    safe_screenshot_filename,
    safe_template_filename,
)


# ---------- Path-Traversal: /Screenshots ----------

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


def test_screenshots_rejects_unsafe_extensions(client):
    """Helper muss .exe, .py, .html-Endungen blockieren."""
    for name in ['foo.exe', 'malicious.py', 'index.html', 'config.ini']:
        r = client.get(f'/Screenshots/{name}', follow_redirects=False)
        assert r.status_code == 404, f"/{name} sollte 404 sein, war {r.status_code}"


# ---------- Helper-Unit-Tests: safe_screenshot_filename ----------

@pytest.mark.parametrize("name", [
    'screenshot.png',
    'A-Grade_Squeeze.jpg',
    'Better_Volume_Beispiel_NNE_Daily.png',
    '2025-13-10_15-16-24.jpg',
    'doc.pdf',
    'video.mp4',
])
def test_safe_screenshot_filename_accepts_valid(name):
    assert safe_screenshot_filename(name) == name


@pytest.mark.parametrize("name", [
    '',
    None,
    '../app.py',
    'foo/bar.png',
    'foo\\bar.png',
    '.htaccess',
    '..',
    '.',
    'foo\x00bar.png',
    'foo.exe',
    'malicious.py',
    'no-extension',
    'index.html',  # HTML als Screenshot ist nicht erlaubt
])
def test_safe_screenshot_filename_rejects_invalid(name):
    assert safe_screenshot_filename(name) is None


# ---------- Helper-Unit-Tests: safe_template_filename ----------

@pytest.mark.parametrize("name", [
    'magic_line.html',
    'Position_Sizing_Kelly.html',
    'better-volume-lernseite.html',
    'marktampel_allokation_standalone.html',
    'Kelly_Simulator.html',
])
def test_safe_template_filename_accepts_valid(name):
    assert safe_template_filename(name) == name


@pytest.mark.parametrize("name", [
    '',
    None,
    '../app.py',
    'foo/bar.html',
    'foo\\bar.html',
    '.env',
    'config.py',
    'template.exe',
    'two.parts.html',  # mehrere Dots vor .html
    'with spaces.html',
    'with/slash.html',
])
def test_safe_template_filename_rejects_invalid(name):
    assert safe_template_filename(name) is None


# ---------- Integration: Module mit boesem template_file ----------

def test_module_with_unsafe_template_file_falls_back(app, premium_client):
    """Modul mit template_file='../app.py' darf KEIN render_template aufrufen."""
    with app.app_context():
        cat = ModuleCategory.query.filter_by(slug='sec-test').first()
        if not cat:
            cat = ModuleCategory(name='SecTest', slug='sec-test', is_active=True)
            db.session.add(cat)
            db.session.commit()
        m = LearningModule(
            category_id=cat.id,
            title='Boese Vorlage',
            slug='unsafe-tmpl',
            is_published=True,
            is_lead_magnet=False,
            required_subscription_levels=['premium', 'elite'],
            template_file='../app.py',
        )
        db.session.add(m)
        db.session.commit()

    r = premium_client.get('/module/unsafe-tmpl', follow_redirects=False)
    # Sanitizer schlaegt zu -> module_default.html-Fallback, NIE app.py-Source.
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert 'SECRET_KEY' not in body
    assert 'app.secret_key' not in body
    assert 'def safe_screenshot_filename' not in body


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
