"""Smoke-Tests: kritische Public-Routes antworten."""


def test_home_200(client):
    assert client.get('/').status_code == 200


def test_login_page_200(client):
    assert client.get('/login').status_code == 200


def test_register_page_200(client):
    assert client.get('/register').status_code == 200


def test_forgot_password_page_200(client):
    assert client.get('/forgot-password').status_code == 200


def test_health_returns_healthy(client):
    r = client.get('/health')
    assert r.status_code == 200
    body = r.get_json()
    assert body['status'] == 'healthy'


def test_404_renders(client):
    r = client.get('/this-route-does-not-exist-xyz')
    assert r.status_code == 404
