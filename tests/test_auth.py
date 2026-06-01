"""Auth-Flow: Register, Login, Logout, Forgot-Password."""
from app import User


def test_register_creates_user(client, app):
    r = client.post('/register', data={
        'email': 'newuser@test.local',
        'username': 'newuser',
        'password': 'TestPw123!',
        'password_confirm': 'TestPw123!',
        'first_name': 'New',
        'last_name': 'User',
    }, follow_redirects=False)
    # Erfolgreiche Registrierung redirected zu /login
    assert r.status_code in (200, 302)
    with app.app_context():
        u = User.query.filter_by(email='newuser@test.local').first()
        assert u is not None
        assert u.check_password('TestPw123!')


def test_register_rejects_weak_password(client, app):
    client.post('/register', data={
        'email': 'weak@test.local',
        'username': 'weakuser',
        'password': 'weak',
        'password_confirm': 'weak',
    })
    with app.app_context():
        assert User.query.filter_by(email='weak@test.local').first() is None


def test_register_rejects_mismatched_passwords(client, app):
    client.post('/register', data={
        'email': 'mismatch@test.local',
        'username': 'mismatchuser',
        'password': 'TestPw123!',
        'password_confirm': 'OtherPw123!',
    })
    with app.app_context():
        assert User.query.filter_by(email='mismatch@test.local').first() is None


def test_register_rejects_duplicate_email(client, app, free_user):
    r = client.post('/register', data={
        'email': 'free@test.local',
        'username': 'someother',
        'password': 'TestPw123!',
        'password_confirm': 'TestPw123!',
    })
    assert r.status_code == 200  # Re-render Form mit Flash


def test_login_sets_session(client, free_user):
    r = client.post('/login', data={
        'email_or_username': 'free@test.local',
        'password': 'TestPw123!',
    }, follow_redirects=False)
    assert r.status_code == 302
    with client.session_transaction() as sess:
        assert sess.get('logged_in') is True


def test_login_rejects_wrong_password(client, free_user):
    r = client.post('/login', data={
        'email_or_username': 'free@test.local',
        'password': 'WrongPw1!',
    }, follow_redirects=False)
    assert r.status_code == 200  # Re-render mit Flash
    with client.session_transaction() as sess:
        assert sess.get('logged_in') is None


def test_login_rejects_inactive_user(client, app, free_user):
    with app.app_context():
        u = User.query.filter_by(email='free@test.local').first()
        u.is_active = False
        from app import db
        db.session.commit()
    r = client.post('/login', data={
        'email_or_username': 'free@test.local',
        'password': 'TestPw123!',
    }, follow_redirects=False)
    with client.session_transaction() as sess:
        assert sess.get('logged_in') is None
    assert r.status_code == 200


def test_logout_clears_session(free_client):
    free_client.get('/logout', follow_redirects=False)
    with free_client.session_transaction() as sess:
        assert sess.get('logged_in') is None


def test_forgot_password_does_not_reveal_user_existence(client, free_user):
    """Wichtige Security-Eigenschaft: Forgot-Password darf NICHT verraten,
    ob die E-Mail existiert. Beide Faelle muessen identisch antworten."""
    r_existing = client.post('/forgot-password', data={'email': 'free@test.local'}, follow_redirects=False)
    r_unknown = client.post('/forgot-password', data={'email': 'unknown@test.local'}, follow_redirects=False)
    assert r_existing.status_code == r_unknown.status_code
