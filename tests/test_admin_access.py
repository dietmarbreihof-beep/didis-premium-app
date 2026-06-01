"""Admin-Routes muessen Admin-Rechte erfordern.

Aktueller Decorator (app.py:379) redirected unauthorisierte User
mit Flash zu /home (Status 302) statt 403 zu liefern.
Dieser Test fixiert das aktuelle Verhalten als Baseline.
"""
import pytest

ADMIN_ROUTES = [
    '/admin/modules',
    '/admin/init-demo-data',
    '/admin/force-reload-modules',
]


@pytest.mark.parametrize('route', ADMIN_ROUTES)
def test_admin_route_anonymous_redirects_to_login(client, route):
    r = client.get(route, follow_redirects=False)
    assert r.status_code in (301, 302)
    assert '/login' in r.headers.get('Location', '')


@pytest.mark.parametrize('route', ADMIN_ROUTES)
def test_admin_route_non_admin_redirected(free_client, route):
    """Eingeloggter Non-Admin wird zu /home redirected (siehe app.py:390)."""
    r = free_client.get(route, follow_redirects=False)
    assert r.status_code in (301, 302)
    location = r.headers.get('Location', '')
    assert '/admin' not in location


def test_admin_modules_accessible_to_admin(admin_client):
    r = admin_client.get('/admin/modules')
    assert r.status_code == 200
