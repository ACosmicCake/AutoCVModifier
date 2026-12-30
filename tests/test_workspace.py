"""The job workspace API: jobs with their CVs, letters and answers, plus background tasks."""
import json
import os
import time
from io import BytesIO
from unittest.mock import patch

import pytest

from app import database
from app.autoapply import store
from app.autoapply.profile import profile_from_text
from app.job_reader import JobReadError, fetch_job, parse_job_page

CV = {"CV": {"PersonalInformation": {"Name": "Jane Doe"}, "Skills": [{"SkillCategory": "Tools", "Skill": ["R"]}]}}


def wait_for_task(client, task_id, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = next(t for t in client.get("/api/activity").get_json()["tasks"] if t["id"] == task_id)
        if task["status"] != "running":
            return task
        time.sleep(0.05)
    raise AssertionError(f"Task still running: {task}")


@pytest.mark.usefixtures("test_db", "mock_google_api_key")
class TestWorkspace:
    def add(self, client, **fields):
        response = client.post("/api/jobs", json={"title": "Analyst", "company": "Acme", "description": "Do analysis.", **fields})
        assert response.status_code == 201, response.get_json()
        return response.get_json()["job"]

    def details(self, client, job_id):
        return client.get(f"/api/jobs/{job_id}/details").get_json()["job"]

    def add_cv(self, client, job_id):
        response = client.put(f"/api/jobs/{job_id}/cv", json={"cv": CV})
        assert response.status_code == 200, response.get_json()
        return response.get_json()["job"]

    def test_pasted_job_without_a_link(self, client):
        job = self.add(client)
        assert job["stage"] == "saved" and job["url"] == "" and job["apply_url"] == ""
        self.add(client)  # a second job without a link isn't a duplicate
        assert client.post("/api/jobs", json={"title": "", "description": "x"}).status_code == 400
        assert client.post("/api/jobs", json={"title": "a", "description": "x", "url": "javascript:alert(1)"}).status_code == 400

    def test_editing_a_job(self, client):
        first, second = self.add(client, url="https://a.example/1"), self.add(client)
        url = f"/api/jobs/{second['id']}"
        assert client.patch(url, json={"title": "New title"}).get_json()["job"]["title"] == "New title"
        assert client.patch(url, json={"title": " "}).status_code == 400
        assert client.patch(url, json={"url": first["url"]}).status_code == 409
        assert client.patch(f"/api/jobs/{first['id']}", json={"url": ""}).get_json()["job"]["url"] == ""

    def test_stages_follow_the_job(self, client):
        job_id = self.add(client)["id"]
        assert self.add_cv(client, job_id)["stage"] == "cv_ready"
        url = f"/api/jobs/{job_id}"
        applied = client.patch(url, json={"applied": True}).get_json()["job"]
        assert applied["stage"] == "applied" and applied["applied_at"]
        assert client.patch(url, json={"outcome": "interview"}).get_json()["job"]["stage"] == "interview"
        assert client.patch(url, json={"outcome": ""}).get_json()["job"]["stage"] == "applied"
        client.patch(url, json={"outcome": "offer"})
        assert client.patch(url, json={"applied": False}).get_json()["job"]["stage"] == "cv_ready"
        assert client.patch(url, json={"outcome": "nonsense"}).status_code == 400

    def test_list_has_no_descriptions_but_search_reads_them(self, client):
        job_id = self.add(client, description="Knows 100% about otters")["id"]
        self.add(client, title="Other")
        jobs = client.get("/api/workspace").get_json()["jobs"]
        assert "description" not in jobs[0]
        assert client.get("/api/jobs/search?q=OTTERS").get_json()["ids"] == [job_id]
        assert client.get("/api/jobs/search?q=0%25 a").get_json()["ids"] == [job_id]  # % isn't a wildcard
        assert client.get("/api/jobs/search?q=_").get_json()["ids"] == []

    def test_cv_versions_and_missing_pdf_is_rebuilt(self, client, app):
        job_id = self.add(client)["id"]
        old = self.add_cv(client, job_id)["cvs"][0]
        assert len(self.add_cv(client, job_id)["cvs"]) == 2
        path = os.path.join(app.config["GENERATED_PDFS_FOLDER"], old["cv_filename"])
        for url in (f"/api/cvs/{old['id']}/pdf?download", f"/api/download-cv/{old['cv_filename']}"):
            os.remove(path)
            response = client.get(url)
            assert response.status_code == 200 and response.data.startswith(b"%PDF"), url
            response.close()
        assert "Jane_Doe_CV_Acme.pdf" in client.get(f"/api/cvs/{old['id']}/pdf?download").headers["Content-Disposition"]
        restored = client.put(f"/api/jobs/{job_id}/cv", json={"version": old["id"]}).get_json()["job"]
        assert len(restored["cvs"]) == 3 and restored["cv"] == CV
        other = self.add(client)["id"]
        assert client.put(f"/api/jobs/{other}/cv", json={"version": old["id"]}).status_code == 400  # another job's CV

    @patch("app.main.process_cv_and_jd", return_value=json.dumps(CV))
    def test_tailoring_uses_the_saved_cv_and_settings(self, mock_process, client):
        job_id = self.add(client)["id"]
        assert "Add your CV" in client.post("/api/tasks/tailor", json={"job_ids": [job_id]}).get_json()["error"]
        client.put("/api/base-cv", data={"cv_file": (BytesIO(b"My real CV"), "me.txt")})
        client.patch("/api/profile", json={"model": "gemini/custom", "include_summary": True})
        response = client.post("/api/tasks/tailor", json={"job_ids": [job_id]})
        assert response.status_code == 202
        assert wait_for_task(client, response.get_json()["task"]["id"])["status"] == "done"
        args = mock_process.call_args.args
        assert (args[0], args[1], args[3], args[4]) == ("My real CV", "Do analysis.", "gemini/custom", True)
        assert self.details(client, job_id)["stage"] == "cv_ready"

    @patch("app.main.process_cv_and_jd", side_effect=[None, json.dumps(CV)])
    def test_one_failure_does_not_stop_the_rest(self, _process, client, app, monkeypatch):
        monkeypatch.setattr(app.extensions["tasks"], "max_workers", 1)
        client.put("/api/base-cv", data={"cv_text": "cv"})
        ids = [self.add(client)["id"], self.add(client)["id"]]
        task = wait_for_task(client, client.post("/api/tasks/tailor", json={"job_ids": ids}).get_json()["task"]["id"])
        assert [i["status"] for i in task["items"]] == ["failed", "done"]
        assert task["status"] == "done" and "usable CV" in task["message"]

    @patch("app.main.scrape_online_jobs")
    def test_finding_jobs(self, mock_scrape, client):
        mock_scrape.return_value = [{"site": "indeed", "job_url": "https://e.example/1", "title": "Found"}]
        search = {"search_term": "analyst", "site_names": ["indeed"], "is_remote": "true"}
        task = wait_for_task(client, client.post("/api/tasks/find-jobs", json=search).get_json()["task"]["id"])
        assert [j["title"] for j in task["result"]["jobs"]] == ["Found"]
        assert mock_scrape.call_args.kwargs["is_remote"] is True
        mock_scrape.return_value = None
        task = wait_for_task(client, client.post("/api/tasks/find-jobs", json=search).get_json()["task"]["id"])
        assert task["status"] == "failed" and "Try fewer sites" in task["message"]
        assert client.post("/api/tasks/find-jobs", json={"site_names": ["indeed"]}).status_code == 400

    @patch("app.main.answer_question", return_value="Because.")
    @patch("app.main.generate_cover_letter", return_value="Dear team")
    def test_letter_and_questions_stay_with_the_job(self, _letter, _answer, client):
        job_id = self.add(client)["id"]
        assert client.post(f"/api/jobs/{job_id}/cover-letter").status_code == 400  # needs a CV first
        self.add_cv(client, job_id)
        client.post(f"/api/jobs/{job_id}/cover-letter")
        assert self.details(client, job_id)["cover_letter"] == "Dear team"
        client.put(f"/api/jobs/{job_id}/cover-letter", json={"cover_letter": "Mine"})
        assert client.get(f"/api/jobs/{job_id}/cover-letter.pdf").data.startswith(b"%PDF")
        client.post(f"/api/jobs/{job_id}/questions", json={"question": "Why?"})
        client.post(f"/api/jobs/{job_id}/questions", json={"question": "Why?"})
        job = self.details(client, job_id)
        assert job["cover_letter"] == "Mine" and job["questions"] == [{"question": "Why?", "answer": "Because."}]
        assert client.post("/api/jobs/delete", json={"job_ids": [job_id]}).get_json()["deleted"] == 1
        assert database.get_document(job_id, "cover_letter") is None

    def test_profile_patch_changes_only_what_was_sent(self, client):
        client.put("/api/profile", json={"profile": {"first_name": "Ann", "answer_rules": [{"keyword": "R", "answer": "3"}]}})
        profile = client.patch("/api/profile", json={"city": "Leeds"}).get_json()["profile"]
        assert (profile["first_name"], profile["city"], len(profile["answer_rules"])) == ("Ann", "Leeds", 1)

    def test_form_whose_tab_was_closed_can_still_be_finished(self, client):
        job_id = self.add(client, url="https://e.example/form")["id"]
        self.add_cv(client, job_id)

        def closed_form():
            app_id = store.create_application(job_id, "https://e.example/form", "cv.pdf", False, None)
            store.update_application(app_id, status="ready_for_review")
            return f"/api/applications/{app_id}/action"

        url = closed_form()
        assert self.details(client, job_id)["stage"] == "review"
        assert client.post(url, json={"action": "submit"}).status_code == 409
        assert client.post(url, json={"action": "cancel"}).get_json()["application"]["status"] == "cancelled"
        assert client.post(closed_form(), json={"action": "mark_submitted"}).get_json()["application"]["status"] == "submitted"
        assert self.details(client, job_id)["stage"] == "applied"

    def test_applying_needs_a_link(self, client):
        client.patch("/api/profile", json={"first_name": "A", "last_name": "B", "email": "a@b.c", "phone": "1", "city": "X"})
        job_id = self.add(client)["id"]
        self.add_cv(client, job_id)
        assert "no application link" in client.post("/api/apply", json={"job_id": job_id}).get_json()["error"]


def test_job_page_with_structured_data():
    posting = {"@graph": [{"@type": "Organization"}, {"@type": "JobPosting", "title": "R&amp;D lead", "description": "<p>One</p><ul><li>Two</li></ul>",
               "hiringOrganization": {"name": "Acme"}, "jobLocation": [{"address": {"addressLocality": "Leeds", "addressCountry": "UK"}}]}]}
    job = parse_job_page(f'<html><script type="application/ld+json">{json.dumps(posting)}</script><body>Menu</body></html>')
    assert job == {"title": "R&D lead", "company": "Acme", "location": "Leeds, UK", "description": "One\n- Two"}


def test_links_that_are_not_web_pages_are_refused():
    with pytest.raises(JobReadError):
        fetch_job("file:///etc/passwd")


@pytest.mark.parametrize("body", [b"<p>Loading</p>", b"<div>" + b"window.config " * 5000 + b"</div>"], ids=["empty", "code"])
def test_pages_without_a_description_are_refused(body):
    with patch("app.job_reader.requests.get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code, response.headers, response.raw.read.return_value = 200, {}, body
        with pytest.raises(JobReadError, match="Paste the description"):
            fetch_job("https://e.example/job")


def test_details_from_cv_text():
    assert profile_from_text("JANE VAN DOE\njane@x.co | (555) 123-4567 | linkedin.com/in/jane\n2015 - 2020") == {
        "email": "jane@x.co", "phone": "(555) 123-4567", "linkedin_url": "linkedin.com/in/jane", "first_name": "Jane", "last_name": "Doe"}
    assert "first_name" not in profile_from_text("Curriculum Vitae\n")
