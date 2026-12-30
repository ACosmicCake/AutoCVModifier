"""Drives the real page in a headless browser: the path from a pasted job to an edited CV and letter."""
import json
import threading
from unittest.mock import patch

import pytest
from werkzeug.serving import make_server

from tests.test_autoapply import browser_pool  # noqa: F401  (fixture)

NASTY = '<img src=x onerror="window.hacked=1">'
CV = {"CV": {"PersonalInformation": {"Name": "Jane Doe"}, "ProfessionalExperience": [{"JobTitle": NASTY, "CompanyName": "A & B"}],
             "Skills": [{"SkillCategory": "Tools", "Skill": ["Excel (pivot, lookup)"]}]}}


@pytest.mark.usefixtures("test_db", "mock_google_api_key")
@patch("app.main.generate_cover_letter", return_value="Dear team")
@patch("app.workspace.name_job", return_value={"title": NASTY, "company": "Acme", "location": ""})
@patch("app.main.process_cv_and_jd", return_value=json.dumps(CV))
def test_from_pasted_job_to_letter(_process, _name, _letter, app, client, browser_pool):  # noqa: F811
    from playwright.sync_api import expect
    client.put("/api/base-cv", data={"cv_text": "My CV"})
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page = browser_pool.page()
    page.set_default_timeout(10000)
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    try:
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        page.get_by_role("button", name="Paste a job").click()
        page.fill("dialog textarea", "A long description")
        page.get_by_role("button", name="Continue").click()
        page.get_by_role("button", name="Save job").click()
        expect(page.locator("#job-detail h1")).to_have_text(NASTY)

        page.locator(".next").get_by_role("button", name="Tailor my CV").click()
        expect(page.locator(".next .btn.primary")).to_have_text("Mark as applied")  # no link, so no form to fill
        page.locator(".tabs").get_by_text("CV", exact=True).click()
        page.get_by_role("button", name="Edit", exact=True).click()
        page.fill("[data-path='ProfessionalExperience.0.CompanyName']", "Changed Ltd")
        page.get_by_role("link", name="Today").click()  # unsaved work is protected
        page.locator("dialog").get_by_role("button", name="Cancel").click()
        page.get_by_role("button", name="Save CV").click()
        expect(page.locator("#cv-version option")).to_have_count(2)

        page.locator(".tabs").get_by_text("Cover letter").click()
        page.get_by_role("button", name="Write a draft").click()
        page.fill("#letter", "My letter")
        expect(page.locator("#letter-status")).to_have_text("Saved")
        page.reload()
        expect(page.locator("#letter")).to_have_value("My letter")

        job = client.get("/api/workspace").get_json()["jobs"][0]
        saved = client.get(f"/api/jobs/{job['id']}/details").get_json()["job"]["cv"]["CV"]
        assert saved["ProfessionalExperience"][0] == {"JobTitle": NASTY, "CompanyName": "Changed Ltd"}
        assert saved["Skills"] == CV["CV"]["Skills"]  # skills with commas stay whole
        assert page.evaluate("window.hacked") is None and problems == []
    finally:
        page.context.close()
        server.shutdown()
