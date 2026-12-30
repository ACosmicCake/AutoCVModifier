"""Autopilot: scheduled search, scoring, and applying within its limits."""
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app import database
from app.autoapply import store
from app.autopilot import CannotRun, score_job
from tests.test_workspace import CV, wait_for_task

LONG = "A proper description of the work. " * 10


def found(n, title="Job", company=None):
    return {"site": "indeed", "job_url": f"https://e.example/{title}/{n}", "title": f"{title} {n}", "company": company or f"Co {n}", "description": LONG}


@pytest.fixture
def pilot(app, client, test_db, mock_google_api_key, monkeypatch):
    """Autopilot with a CV, details and one search; the browser worker is replaced by a queue nobody reads."""
    import json
    autopilot = app.extensions["autopilot"]
    client.put("/api/base-cv", data={"cv_text": "My CV"})
    client.patch("/api/profile", json={"first_name": "A", "last_name": "B", "email": "a@b.c", "phone": "1", "city": "X"})
    client.patch("/api/autopilot", json={"searches": [{"search_term": "analyst", "site_names": ["indeed"], "results_wanted": 10}]})
    monkeypatch.setattr(app.extensions["autoapply"], "enqueue", lambda app_id: None)
    monkeypatch.setattr("app.main.process_cv_and_jd", MagicMock(return_value=json.dumps(CV)))
    monkeypatch.setattr("app.main.scrape_online_jobs", MagicMock(return_value=[]))
    monkeypatch.setattr("app.autopilot.score_job", MagicMock(return_value=(90, "Good match.")))
    return autopilot


def run(client):
    response = client.post("/api/autopilot/run")
    assert response.status_code == 202, response.get_json()
    return wait_for_task(client, response.get_json()["task"]["id"])


def test_applies_to_good_matches_only(pilot, client, monkeypatch):
    monkeypatch.setattr("app.main.scrape_online_jobs", MagicMock(return_value=[found(1), found(2)]))
    monkeypatch.setattr("app.autopilot.score_job", lambda cv, job, model: (90, "Yes") if job["title"] == "Job 1" else (30, "Wrong field"))
    task = run(client)
    assert (task["result"]["found"], task["result"]["matches"], task["result"]["prepared"]) == (2, 1, 1), task
    applications = store.list_applications()
    assert [a["job_title"] for a in applications] == ["Job 1"]
    assert applications[0]["auto_submit"] is False  # waits for review unless the user chose otherwise
    scores = {j["title"]: j["fit_score"] for j in client.get("/api/workspace").get_json()["jobs"]}
    assert scores == {"Job 1": 90, "Job 2": 30}
    assert run(client)["result"]["prepared"] == 0  # nothing is applied to twice
    assert "0 applications started" in client.get("/api/autopilot").get_json()["autopilot"]["last_result"]


def test_stays_within_the_limits_and_continues_next_time(pilot, client, monkeypatch):
    monkeypatch.setattr("app.main.scrape_online_jobs", MagicMock(return_value=[found(n) for n in range(5)]))
    client.patch("/api/autopilot", json={"per_run": 2})
    assert run(client)["result"]["prepared"] == 2
    client.patch("/api/profile", json={"daily_application_limit": "3"})
    result = run(client)["result"]
    assert result["prepared"] == 1 and "daily limit" in result["message"]


def test_same_job_on_another_site_is_not_applied_to_twice(pilot, client, monkeypatch):
    first = {**found(1), "title": "Data Analyst", "company": "Acme"}
    second = {**found(2), "title": "Data analyst", "company": "ACME"}
    monkeypatch.setattr("app.main.scrape_online_jobs", MagicMock(return_value=[first, second]))
    assert run(client)["result"]["prepared"] == 1


def test_jobs_saved_by_hand_are_left_alone(pilot, client):
    client.post("/api/jobs", json={"title": "Mine", "description": LONG, "url": "https://e.example/mine"})
    assert run(client)["result"]["prepared"] == 0
    assert store.list_applications() == []


def test_one_failure_does_not_stop_the_rest(pilot, client, monkeypatch):
    import json
    monkeypatch.setattr("app.main.scrape_online_jobs", MagicMock(return_value=[found(1), found(2)]))
    monkeypatch.setattr("app.main.process_cv_and_jd", MagicMock(side_effect=[None, json.dumps(CV)]))
    result = run(client)["result"]
    assert result["prepared"] == 1 and "usable CV" in result["message"]


def test_failures_are_reported(pilot, client, monkeypatch):
    monkeypatch.setattr("app.main.scrape_online_jobs", MagicMock(return_value=None))
    task = run(client)
    assert task["status"] == "failed"
    assert "stopped" in client.get("/api/autopilot").get_json()["autopilot"]["last_result"]


def test_schedule(pilot, client, monkeypatch):
    start = MagicMock()
    monkeypatch.setattr(pilot, "start", start)
    assert pilot.run_if_due() is False  # off
    client.patch("/api/autopilot", json={"enabled": True, "every_hours": 6})
    assert pilot.run_if_due() is True  # never run before
    pilot.save(last_run_at=(datetime.now() - timedelta(hours=5)).isoformat())
    assert pilot.run_if_due() is False
    pilot.save(last_run_at=(datetime.now() - timedelta(hours=7)).isoformat())
    assert pilot.run_if_due() is True
    client.patch("/api/autopilot", json={"searches": []})  # nothing left to look for
    assert client.get("/api/autopilot").get_json()["autopilot"]["enabled"] is False


def test_needs_setting_up_first(app, client, test_db, mock_google_api_key):
    assert "Add your CV" in client.patch("/api/autopilot", json={"enabled": True}).get_json()["error"]
    with pytest.raises(CannotRun):
        app.extensions["autopilot"].start()


def test_score_is_kept_in_range():
    with patch("app.autopilot.call_llm", return_value='{"score": 140, "reason": "Great"}'):
        assert score_job("cv", {"title": "T", "description": "D"}, None) == (100, "Great")


def test_uncertain_answers_are_never_sent_automatically():
    from app.autoapply.engine import Engine
    ctx = MagicMock(auto_submit=True, filled=[{"label": "Clearance?", "status": "filled", "confidence": "low", "required": True}])
    engine = Engine(ctx)
    engine.screenshot, engine.submit = MagicMock(), MagicMock()
    outcome, message = engine.finish(MagicMock(), {}, {"text": "Submit"})
    assert outcome == "review" and "Clearance?" in message
    engine.submit.assert_not_called()
