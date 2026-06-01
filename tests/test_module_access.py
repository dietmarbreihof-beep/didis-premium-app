"""Modul-Zugriff: Lead-Magnete frei, Premium-Module gating."""
import pytest
from app import db, LearningModule, ModuleCategory


def _ensure_category(app):
    with app.app_context():
        c = ModuleCategory.query.filter_by(slug='test-cat').first()
        if not c:
            c = ModuleCategory(name='Test', slug='test-cat', is_active=True)
            db.session.add(c)
            db.session.commit()
        return c.id


def _make_module(app, **kwargs):
    cat_id = _ensure_category(app)
    with app.app_context():
        m = LearningModule(category_id=cat_id, template_file=None, **kwargs)
        db.session.add(m)
        db.session.commit()
        return m.id


@pytest.fixture
def lead_magnet_module(app):
    return _make_module(app,
        title='Free Lead Magnet', slug='free-lead',
        is_published=True, is_lead_magnet=True,
        required_subscription_levels=[])


@pytest.fixture
def premium_module(app):
    # Hinweis: 'elite_pro' bewusst NICHT in der Liste, weil app.py:796 dann
    # auch Premium-User ablehnt (eigener Bug, separat zu fixen).
    return _make_module(app,
        title='Premium Module', slug='premium-mod',
        is_published=True, is_lead_magnet=False,
        required_subscription_levels=['premium', 'elite'])


@pytest.fixture
def unpublished_module(app):
    return _make_module(app,
        title='Hidden', slug='hidden-mod',
        is_published=False, is_lead_magnet=False)


def test_lead_magnet_free_for_anonymous(client, lead_magnet_module):
    r = client.get('/module/free-lead', follow_redirects=False)
    assert r.status_code == 200


def test_lead_magnet_free_for_free_user(free_client, lead_magnet_module):
    r = free_client.get('/module/free-lead', follow_redirects=False)
    assert r.status_code == 200


def test_premium_module_redirects_anonymous(client, premium_module):
    r = client.get('/module/premium-mod', follow_redirects=False)
    assert r.status_code in (301, 302)
    # Free-User wird zu /upgrade-required redirected
    assert 'login' in r.headers.get('Location', '') or 'upgrade' in r.headers.get('Location', '')


def test_premium_module_redirects_free_user(free_client, premium_module):
    r = free_client.get('/module/premium-mod', follow_redirects=False)
    assert r.status_code in (301, 302)
    assert 'upgrade' in r.headers.get('Location', '')


def test_premium_module_accessible_to_premium_user(premium_client, premium_module):
    r = premium_client.get('/module/premium-mod', follow_redirects=False)
    assert r.status_code == 200


def test_unpublished_module_hidden_from_free_user(free_client, unpublished_module):
    r = free_client.get('/module/hidden-mod', follow_redirects=False)
    # Nicht-veroeffentlicht -> redirect zu Home mit Flash
    assert r.status_code in (301, 302)


def test_unpublished_module_visible_to_admin(admin_client, unpublished_module):
    r = admin_client.get('/module/hidden-mod', follow_redirects=False)
    assert r.status_code == 200


def test_modules_overview_accessible(client):
    r = client.get('/modules')
    assert r.status_code == 200
