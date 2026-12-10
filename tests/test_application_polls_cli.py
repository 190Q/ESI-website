from unittest.mock import MagicMock

import pytest
import requests

from scripts import application_polls

APP_ID = "00000000-0000-0000-0000-000000000001"
TOKEN = "test-only-secret"


@pytest.fixture
def session(monkeypatch):
    session = MagicMock()
    session.__enter__.return_value = session
    monkeypatch.setattr(application_polls.requests, "Session", lambda: session)
    monkeypatch.setattr(application_polls, "get_token", lambda: TOKEN)
    return session


@pytest.mark.parametrize("args", [
    ["link", APP_ID, "123", "456"],
    ["clear", APP_ID],
])
def test_modifications_require_manual_verification(args, session):
    with pytest.raises(SystemExit):
        application_polls.main(args)
    session.request.assert_not_called()


@pytest.mark.parametrize(("args", "result", "method", "suffix", "payload"), [
    (["list"], {"applications": [{"id": APP_ID, "title": TOKEN, "answers": ["private"]}]},
     "GET", "/unlinked", None),
    (["link", APP_ID, "123", "456", "--verified"], {"ok": True, "linked": True},
     "POST", f"/{APP_ID}/link", {"channel_id": "123", "poll_message_id": "456"}),
    (["clear", APP_ID, "--verified"], {"ok": True, "removed": True},
     "POST", f"/{APP_ID}/clear-unlinked", {"confirm": True}),
])
def test_recovery_requests_are_local_and_do_not_print_token(
    args, result, method, suffix, payload, session, capsys,
):
    session.request.return_value.status_code = 200
    session.request.return_value.json.return_value = result

    assert application_polls.main(args) == 0
    session.request.assert_called_once_with(
        method, application_polls.POLL_URL + suffix, json=payload,
        headers={"X-ESI-Application-Token": TOKEN}, timeout=15, allow_redirects=False,
    )
    assert session.trust_env is False
    output = capsys.readouterr()
    assert TOKEN not in output.out + output.err
    assert "private" not in output.out


def test_dotenv_precedence_matches_website(tmp_path, monkeypatch):
    monkeypatch.setattr(application_polls, "ROOT", tmp_path)
    monkeypatch.setenv(application_polls.TOKEN_NAME, "environment-token")
    (tmp_path / ".env").write_text("ESI_APPLICATION_BOT_TOKEN=default-token\n", encoding="utf-8")
    local = tmp_path / ".env.local"
    local.write_text("ESI_APPLICATION_BOT_TOKEN=local-token\n", encoding="utf-8")
    assert application_polls.get_token() == "local-token"

    local.unlink()
    monkeypatch.setenv(application_polls.TOKEN_NAME, "environment-token")
    assert application_polls.get_token() == "environment-token"
    monkeypatch.delenv(application_polls.TOKEN_NAME)
    assert application_polls.get_token() == "default-token"


def test_failed_or_stale_operations_are_reported_without_secrets(session, capsys):
    session.request.return_value.status_code = 200
    session.request.return_value.json.return_value = {"ok": True, "removed": False}
    assert application_polls.main(["clear", APP_ID, "--verified"]) == 1
    assert "No eligible" in capsys.readouterr().err

    session.request.side_effect = requests.ConnectionError(TOKEN)
    assert application_polls.main(["list"]) == 1
    assert TOKEN not in capsys.readouterr().err
