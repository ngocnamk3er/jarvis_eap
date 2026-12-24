import app


def test_health_reports_env_and_version(monkeypatch):
    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("APP_VERSION", "abc1234")
    assert app.health() == {"env": "dev", "version": "abc1234"}


def test_page_shows_the_version(monkeypatch):
    monkeypatch.setenv("APP_VERSION", "abc1234")
    assert "abc1234" in app.page()
