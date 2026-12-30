"""Searching companies' own careers pages."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from app import company_boards as boards, database
from app.company_boards import BoardError, board_in, location_matches, same_company, title_matches

GREENHOUSE = {"name": "Acme", "jobs": [
    {"id": 1, "title": "Policy Analyst", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1", "location": {"name": "New York, NY"},
     "content": "&lt;p&gt;Read &amp;amp; write.&lt;/p&gt;", "first_published": "2026-01-01T00:00:00Z"},
    {"id": 2, "title": "Chef", "absolute_url": "https://boards.greenhouse.io/acme/jobs/2", "location": {"name": "New York, NY"}, "content": "Cook"},
    {"id": 3, "title": "Policy Analyst", "absolute_url": "https://boards.greenhouse.io/acme/jobs/3", "location": {"name": "London, UK"}, "content": "Read"}]}


@pytest.mark.parametrize("text, board", [
    ("https://job-boards.greenhouse.io/acme/jobs/12?gh_src=x", ("greenhouse", "acme")),
    ('<script src="https://boards.greenhouse.io/embed/job_board/js?for=acme"></script>', ("greenhouse", "acme")),
    ("https://jobs.lever.co/acme/123-abc", ("lever", "acme")),
    ("https://jobs.eu.lever.co/acme", ("lever", "eu:acme")),
    ("https://jobs.ashbyhq.com/acme-labs/1", ("ashby", "acme-labs")),
    ("https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/X/Y_1", ("workday", "acme.wd5.myworkdayjobs.com|Careers")),
    ("https://apply.workable.com/acme/", ("workable", "acme")),
    ("https://acme.recruitee.com/o/x", ("recruitee", "acme")),
    ("https://careers.smartrecruiters.com/Acme", ("smartrecruiters", "Acme")),
    ("https://acme.com/careers", None), ("https://www.recruitee.com", None),
])
def test_careers_systems_are_recognised(text, board):
    assert board_in(text) == board


@pytest.mark.parametrize("wanted, place, remote, expected", [
    ("New York, NY", "New York, NY; London", False, True), ("New York", "Boston, MA", False, False), ("NYC", "New York City", False, True),
    ("USA", "Austin, TX", False, True), ("USA", "US, CA, Santa Clara", False, True), ("USA", "Paris, France", False, False), ("USA", "Remote", True, True),
    ("USA", "Remote - EMEA", True, False), ("California", "San Diego, CA", False, True), ("London", "Remote", True, True), ("New York, NY", "Remote - US", True, True),
    ("", "Anywhere", False, True), ("New York", "2 Locations", False, True), ("USA", "Tbilisi, Georgia", False, False),
])
def test_locations(wanted, place, remote, expected):
    assert location_matches(wanted, place, remote) is expected


def test_titles():
    assert title_matches("policy analyst", "Senior Policy Analyst II") and title_matches("policy analysts", "Policy Analyst")
    assert not title_matches("policy analyst", "Data Analyst") and not title_matches("policy", "Police Officer")
    assert title_matches("policy analyst, researcher", "User Researcher") and title_matches("chef OR cook", "Cook")
    assert not title_matches("it", "Audit Lead")


def test_company_names():
    assert same_company("Acme Inc.", "ACME") and same_company("Oscar Health", "OscarHealth")
    assert not same_company("Acme", "Acne") and not same_company("Box", "Boxer") and not same_company("", "")


def test_large_boards_do_not_crowd_out_small_ones():
    now = datetime.now(timezone.utc)

    def read(provider, token, words):
        if token == "broken":
            raise BoardError("The careers page couldn't be reached.")
        return [{"title": f"Analyst {n}", "url": f"https://x/{token}/{n}", "location": "", "description": "d", "posted": now - timedelta(days=n * 5)}
                for n in range(5 if token == "big" else 1)]
    companies = [{"id": i, "name": t, "provider": "lever", "token": t} for i, t in enumerate(["big", "broken", "small"])]
    seen = MagicMock()
    with patch("app.company_boards.read_board", side_effect=read):
        jobs = boards.search_companies(companies, {"search_term": "analyst", "location": "", "hours_old": 200}, seen)
    assert [(j["company"], j["title"]) for j in jobs] == [("big", "Analyst 0"), ("small", "Analyst 0"), ("big", "Analyst 1")]
    assert seen.call_count == 3


@pytest.mark.usefixtures("test_db", "mock_google_api_key")
class TestCompanySearch:
    @pytest.fixture(autouse=True)
    def no_network(self):
        def get(url, **kwargs):
            if "greenhouse.io/v1/boards/acme" in url:
                return next((j for j in GREENHOUSE["jobs"] if url.endswith(f"/jobs/{j['id']}")), GREENHOUSE)
            raise BoardError("This careers page doesn't exist any more.")
        with patch("app.company_boards._get_json", side_effect=get):
            yield

    def follow(self, client, text="https://job-boards.greenhouse.io/acme"):
        return client.post("/api/companies", json={"text": text})

    def test_follow_by_link_or_name(self, client):
        response = self.follow(client)
        assert response.status_code == 201 and response.get_json()["company"]["open_jobs"] == 3
        assert self.follow(client, "Acme Inc").status_code == 201
        assert len(client.get("/api/companies").get_json()["companies"]) == 1  # the same board, once
        assert "Paste the link" in self.follow(client, "Nobody Knows Them").get_json()["error"]
        assert client.get("/api/workspace").get_json()["following"] == 1

    @patch("app.main.scrape_online_jobs")
    def test_search_saves_matching_openings_with_the_employers_link(self, scrape, client):
        self.follow(client)
        url = "/api/scrape-jobs?site_names=company&search_term=policy+analyst&location=New+York,+NY"
        jobs = client.get(url).get_json()["jobs"]
        assert [(j["title"], j["location"], j["source"]) for j in jobs] == [("Policy Analyst", "New York, NY", "company website")]
        scrape.assert_not_called()
        assert database.get_job_apply_url(jobs[0]["id"]) == "https://boards.greenhouse.io/acme/jobs/1"
        assert database.get_job(jobs[0]["id"])["description"] == "Read & write."
        assert client.get(url).get_json()["jobs"] == []  # nothing new the second time

    def test_job_already_found_elsewhere_gets_the_better_link(self, client):
        self.follow(client)
        job_id = database.save_job({"title": "Policy Analyst", "company": "Acme", "location": "New York, NY, US", "url": "https://linkedin.com/1", "source": "linkedin", "raw_job_data": {}})
        assert client.get("/api/scrape-jobs?site_names=company&search_term=policy+analyst&location=New+York").get_json()["jobs"] == []
        assert database.get_job_apply_url(job_id) == "https://boards.greenhouse.io/acme/jobs/1"

    @patch("app.main.scrape_online_jobs", return_value=None)
    def test_blocked_job_site_does_not_hide_company_results(self, _scrape, client):
        self.follow(client)
        response = client.get("/api/scrape-jobs?site_names=company,indeed&search_term=chef&location=")
        assert response.status_code == 200 and [j["title"] for j in response.get_json()["jobs"]] == ["Chef"]

    def test_suggestions_come_from_saved_jobs(self, client):
        from tests.test_workspace import wait_for_task
        database.save_job({"title": "a", "company": "Acme", "url": "https://i/1", "source": "indeed", "raw_job_data": {"job_url_direct": "https://boards.greenhouse.io/acme/jobs/1"}})
        database.save_job({"title": "b", "company": "Unknown Ltd", "url": "https://i/2", "source": "indeed", "raw_job_data": "odd"})
        task = client.post("/api/tasks/discover-companies").get_json()["task"]
        assert wait_for_task(client, task["id"])["result"] == {"found": 1}
        [company] = client.get("/api/companies").get_json()["companies"]
        assert (company["name"], company["status"]) == ("Acme", "suggested")
        client.patch("/api/companies", json={"ids": [company["id"]], "status": "ignored"})
        task = client.post("/api/tasks/discover-companies").get_json()["task"]
        assert wait_for_task(client, task["id"])["result"] == {"found": 0}  # hidden ones stay hidden

    def test_searching_only_companies_needs_one(self, client):
        response = client.post("/api/tasks/find-jobs", json={"search_term": "x", "site_names": ["company"]})
        assert response.status_code == 400 and "Follow some companies" in response.get_json()["error"]
