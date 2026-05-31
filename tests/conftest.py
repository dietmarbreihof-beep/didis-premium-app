"""
Pytest fixtures fuer Didis Trading Academy.

Strategie:
- App wird aus app.py importiert; Config wird fuer Tests ueberschrieben (in-memory SQLite, CSRF off).
- Models werden via db.create_all() in jeder Test-Session frisch angelegt.
- Fixtures liefern Test-User in den drei wichtigsten Rollen: free, premium, admin.

Scope-Entscheidung:
- Session-scope fuer app (teuer zu bauen).
- Function-scope fuer db + client (frischer Zustand pro Test, keine Test-Reihenfolge-Abhaengigkeit).
"""
import os
import sys

# .env darf Tests nicht beeinflussen
os.environ['FLASK_ENV'] = 'testing'
os.environ['SECRET_KEY'] = 'test-secret-key-not-for-production'
os.environ.pop('DATABASE_URL', None)

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import pytest
from app import app as flask_app, db, User, SubscriptionType, limiter


@pytest.fixture(scope='session')
def app():
    """Flask-App mit Test-Config."""
    flask_app.config.update(
        TESTING=True,
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
        WTF_CSRF_ENABLED=False,
        RATELIMIT_ENABLED=False,
        SERVER_NAME='localhost.test',
    )
    # Limiter wurde beim Import bereits initialisiert; flag direkt setzen
    limiter.enabled = False
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
        db.drop_all()


@pytest.fixture(autouse=True)
def _clean_db(app):
    """Vor jedem Test: Tabellen leeren, danach Session schliessen."""
    with app.app_context():
        for table in reversed(db.metadata.sorted_tables):
            db.session.execute(table.delete())
        db.session.commit()
    yield
    with app.app_context():
        db.session.remove()


@pytest.fixture
def client(app):
    return app.test_client()


def _make_user(username, email, password='TestPw123!', sub=SubscriptionType.FREE):
    user = User(username=username, email=email, subscription_type=sub, is_active=True, email_verified=True)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def free_user(app):
    with app.app_context():
        return _make_user('free_test', 'free@test.local')


@pytest.fixture
def premium_user(app):
    with app.app_context():
        return _make_user('premium_test', 'premium@test.local', sub=SubscriptionType.PREMIUM)


@pytest.fixture
def admin_user(app):
    """Admin-Erkennung in app.py:388 prueft auf username == 'admin' oder 'didi'."""
    with app.app_context():
        return _make_user('admin', 'admin@test.local')


def _login(client, email, password='TestPw123!'):
    return client.post('/login', data={'email_or_username': email, 'password': password}, follow_redirects=False)


@pytest.fixture
def free_client(client, free_user):
    _login(client, 'free@test.local')
    return client


@pytest.fixture
def premium_client(client, premium_user):
    _login(client, 'premium@test.local')
    return client


@pytest.fixture
def admin_client(client, admin_user):
    _login(client, 'admin@test.local')
    return client
