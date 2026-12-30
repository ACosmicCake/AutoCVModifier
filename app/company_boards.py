# app/company_boards.py
"""
Reads job openings straight from companies' own careers pages.

Most employers run those pages on one of a few systems that publish their openings as data for anyone to read.
A board is (provider, token), such as ("greenhouse", "figma").
"""
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .job_reader import html_to_text

logger = logging.getLogger(__name__)

SITE = "company"  # the "site" name in a search
SOURCE = "company website"  # what a saved job's source says
TIMEOUT = (8, 25)
MAX_PAGE_BYTES = 4 * 1024 * 1024
PROVIDER_NAMES = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "workable": "Workable", "recruitee": "Recruitee",
                  "smartrecruiters": "SmartRecruiters", "workday": "Workday"}


_local = threading.local()


def _session() -> requests.Session:
    """One per thread, so repeated requests to a system reuse the connection."""
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
    return _local.session


class BoardError(Exception):
    """The message is safe to show to the user."""


def _get_json(url: str, **kwargs):
    try:
        response = _session().request(kwargs.pop("method", "GET"), url, timeout=TIMEOUT, **kwargs)
        if response.status_code == 404:
            raise BoardError("This careers page doesn't exist any more.")
        if response.status_code >= 400:
            raise BoardError(f"The careers page returned an error ({response.status_code}).")
        return response.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        logger.info("Could not read %s: %s", url, e)
        raise BoardError("The careers page couldn't be reached.")


def _date(value) -> datetime | None:
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, timezone.utc)
        parsed = datetime.fromisoformat(str(value).replace(" UTC", "+00:00").replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, OSError, OverflowError):
        return None


# --- One reader per system. Each returns jobs with: title, url, location, description, posted, remote, type ------------------

def _greenhouse(token, _words):
    api = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
    return [{"title": j["title"], "url": j["absolute_url"], "location": (j.get("location") or {}).get("name") or "",
             "posted": _date(j.get("first_published") or j.get("updated_at")), "details": f"{api}/{j['id']}"} for j in _get_json(api)["jobs"]]


def _lever(token, _words):
    region, _, name = token.rpartition(":")
    data = _get_json(f"https://api.{'eu.' if region == 'eu' else ''}lever.co/v0/postings/{name}?mode=json")
    jobs = []
    for j in data:
        about = j.get("categories") or {}
        lists = "".join(f"<p>{item.get('text', '')}</p>{item.get('content') or ''}" for item in j.get("lists") or [])
        jobs.append({"title": j["text"], "url": j["hostedUrl"], "location": "; ".join(about.get("allLocations") or []) or about.get("location") or "",
                     "html": f"{j.get('description') or ''}{lists}{j.get('additional') or ''}",
                     "posted": _date(j.get("createdAt")), "remote": j.get("workplaceType") == "remote", "type": about.get("commitment") or ""})
    return jobs


def _ashby(token, _words):
    data = _get_json(f"https://api.ashbyhq.com/posting-api/job-board/{token}")
    return [{"title": j["title"], "url": j["jobUrl"],
             "location": "; ".join([j.get("location") or ""] + [s.get("location") or "" for s in j.get("secondaryLocations") or []]).strip("; "),
             "description": j.get("descriptionPlain") or "", "html": j.get("descriptionHtml") or "", "posted": _date(j.get("publishedAt")),
             "remote": j.get("workplaceType") == "Remote", "type": j.get("employmentType") or ""}
            for j in data["jobs"] if j.get("isListed", True)]


def _workable(token, _words):
    data = _get_json(f"https://apply.workable.com/api/v1/widget/accounts/{token}?details=true")
    return [{"title": j["title"], "url": j["url"], "location": ", ".join(j[k] for k in ("city", "state", "country") if j.get(k)),
             "html": j.get("description") or "", "posted": _date(j.get("published_on")), "remote": bool(j.get("telecommuting")),
             "type": j.get("employment_type") or ""} for j in data["jobs"]]


def _recruitee(token, _words):
    data = _get_json(f"https://{token}.recruitee.com/api/offers/")
    return [{"title": j["title"], "url": j["careers_url"], "location": j.get("location") or "",
             "html": f"{j.get('description') or ''}{j.get('requirements') or ''}", "posted": _date(j.get("published_at")),
             "remote": bool(j.get("remote")), "type": j.get("employment_type_code") or ""} for j in data["offers"]]


def _smartrecruiters(token, words):
    jobs = {}
    for text in words or [""]:
        data = _get_json(f"https://api.smartrecruiters.com/v1/companies/{token}/postings", params={"q": text, "limit": 100})
        for j in data["content"]:
            place = j.get("location") or {}
            jobs[j["id"]] = {"title": j["name"], "url": f"https://jobs.smartrecruiters.com/{token}/{j['id']}",
                             "location": place.get("fullLocation") or ", ".join(place[k] for k in ("city", "region", "country") if place.get(k)),
                             "remote": bool(place.get("remote")), "posted": _date(j.get("releasedDate")), "type": (j.get("typeOfEmployment") or {}).get("label") or "",
                             "details": f"https://api.smartrecruiters.com/v1/companies/{token}/postings/{j['id']}"}
    return list(jobs.values())


def _workday_posted(text: str) -> datetime | None:
    text = (text or "").lower()
    match = re.search(r"(\d+)\+? days? ago", text)
    days = 0 if "today" in text else 1 if "yesterday" in text else int(match.group(1)) if match else None
    return datetime.now(timezone.utc) - timedelta(days=days) if days is not None else None


def _workday(token, words):
    host, site = token.split("|")
    base = f"https://{host}/wday/cxs/{host.split('.')[0]}/{site}"
    jobs = {}
    for text in words or [""]:
        for offset in (0, 20, 40):
            data = _get_json(f"{base}/jobs", method="POST", json={"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": text})
            for j in data.get("jobPostings") or []:
                if j.get("externalPath"):
                    jobs[j["externalPath"]] = {"title": j.get("title") or "", "url": f"https://{host}/{site}{j['externalPath']}", "location": j.get("locationsText") or "",
                                               "posted": _workday_posted(j.get("postedOn")), "details": base + j["externalPath"]}
            if len(data.get("jobPostings") or []) < 20:
                break
    return list(jobs.values())


READERS = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby, "workable": _workable, "recruitee": _recruitee,
           "smartrecruiters": _smartrecruiters, "workday": _workday}


def read_board(provider: str, token: str, words: list[str] | None = None) -> list[dict]:
    """Every opening (or, on very large boards, those matching the words). Raises BoardError."""
    try:
        return READERS[provider](token, words)
    except (KeyError, TypeError, AttributeError) as e:
        logger.warning("Unexpected data from %s/%s: %r", provider, token, e)
        raise BoardError("The careers page sent something unexpected.")


def add_details(job: dict) -> dict:
    """Adds the description. Kept apart from reading a board, which may have hundreds of jobs nobody asked for."""
    if job.get("description"):
        return job
    if not job.get("details"):
        return {**job, "description": html_to_text(job.get("html") or "")}
    data = _get_json(job["details"])
    if "content" in data:  # Greenhouse
        return {**job, "description": html_to_text(unescape(data["content"] or ""))}
    if "jobPostingInfo" in data:  # Workday
        info = data["jobPostingInfo"]
        places = [info.get("location")] + (info.get("additionalLocations") or [])
        return {**job, "description": html_to_text(info.get("jobDescription") or ""), "location": "; ".join(p for p in places if p) or job["location"],
                "url": info.get("externalUrl") or job["url"]}
    sections = ((data.get("jobAd") or {}).get("sections") or {}).values()
    return {**job, "description": "\n\n".join(f"{s.get('title', '')}\n{html_to_text(s.get('text') or '')}" for s in sections if s.get("text"))}


# --- Finding a company's board ------------------------------------------------------------------------------------------------

LINKS = [
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/embed/job_(?:board|app)(?:/js)?\?(?:[^\"'\s]*&(?:amp;)?)?for=([\w-]+)", re.I)),
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)", re.I)),
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?!embed\b|v1\b)([\w-]+)", re.I)),
    ("lever", re.compile(r"(?:jobs|api)\.(eu\.)?lever\.co/(?:v0/postings/)?([\w.-]+)", re.I)),
    ("ashby", re.compile(r"(?:jobs\.ashbyhq\.com|api\.ashbyhq\.com/posting-api/job-board)/([\w.%-]+)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/(?:api/v1/widget/accounts/)?(?!j/|api/)([\w-]+)", re.I)),
    ("recruitee", re.compile(r"([\w-]+)\.recruitee\.com", re.I)),
    ("smartrecruiters", re.compile(r"(?:careers|jobs)\.smartrecruiters\.com/(?!oneclick-ui\b|sr-jobs\b)([\w-]+)", re.I)),
    ("workday", re.compile(r"([\w-]+\.wd\d+\.myworkdayjobs\.com)/(?:wday/cxs/[\w-]+/)?(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)")),
]


def board_in(text: str) -> tuple[str, str] | None:
    """The first careers system linked in a URL or a page's HTML."""
    for provider, pattern in LINKS:
        for match in pattern.finditer(text or ""):
            if provider == "lever":
                return provider, ("eu:" if match.group(1) else "") + match.group(2)
            if provider == "workday":
                return provider, f"{match.group(1).lower()}|{match.group(2)}"
            token = match.group(1)
            if provider == "recruitee" and token.lower() in ("www", "api", "app", "docs", "support", "careers"):
                continue
            return provider, unquote(token)
    return None


def _page(url: str) -> tuple[str, str]:
    """(final address, HTML)."""
    with requests.get(url, timeout=(6, 10), stream=True, headers={"Accept": "text/html"}) as response:
        if response.status_code >= 400:
            raise BoardError(f"The site wouldn't share that page (error {response.status_code}).")
        body, deadline = b"", time.monotonic() + 12  # some sites send a page very slowly
        for chunk in response.iter_content(65536):
            body += chunk
            if len(body) > MAX_PAGE_BYTES or time.monotonic() > deadline:
                break
        return response.url, body.decode("utf-8", errors="replace")


def board_from_url(url: str) -> tuple[str, str] | None:
    """Follows a careers page, or a company's home page, to its careers system."""
    found = board_in(url)
    if found:
        return found
    try:
        address, page = _page(url)
        found = board_in(address) or board_in(page)
        if found:
            return found
        links = []
        for a in BeautifulSoup(page, "html.parser").find_all("a", href=True):
            if re.search(r"career|\bjobs?\b|join[- ]?us|work[- ]with|openings|vacanc", f"{a.get_text(' ')} {a['href']}", re.I):
                link = urljoin(address, a["href"]).split("#")[0]
                if link.startswith("http") and link != address and link not in links:
                    links.append(link)
        deadline = time.monotonic() + 15
        for link in links[:4]:
            if time.monotonic() > deadline:
                break
            try:
                found = board_in(link)
                if not found:
                    address, page = _page(link)
                    found = board_in(address) or board_in(page)
                if found:
                    return found
            except (requests.exceptions.RequestException, BoardError):
                continue
    except requests.exceptions.RequestException as e:
        logger.info("Could not open %s: %s", url, e)
        raise BoardError("Couldn't open that page. Check the link.")
    # Many sites load their openings with scripts, so the link isn't in the page. The site's own name is a good guess.
    host = (urlparse(url).hostname or "").lower().removeprefix("www.").split(".")
    return board_by_name(host[-2]) if len(host) > 1 else None


def _key(name: str) -> str:
    name = re.sub(r"\b(inc|llc|ltd|limited|corp|corporation|co|company|plc|gmbh|the|group|holdings)\b\.?", " ", (name or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", name).strip()


def same_company(a: str, b: str) -> bool:
    a, b = _key(a).replace(" ", ""), _key(b).replace(" ", "")
    return bool(a and b) and (a == b or (min(len(a), len(b)) >= 5 and (a.startswith(b) or b.startswith(a))))


def board_by_name(name: str) -> tuple[str, str] | None:
    """Tries a company's name on the systems that can be looked up by name. Only boards with openings count."""
    words = _key(name).split()
    if not words or len("".join(words)) < 3:
        return None
    for slug in dict.fromkeys(["".join(words), "-".join(words)]):
        for provider in ("greenhouse", "lever", "ashby", "smartrecruiters"):
            try:
                if provider == "greenhouse":
                    # This one says whose board it is, so a namesake can be told apart.
                    if not same_company(_get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}").get("name"), name):
                        continue
                if provider == "smartrecruiters":
                    found = _get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1")["content"]
                    if found and same_company(found[0]["company"]["name"], name):
                        return provider, found[0]["company"]["identifier"]
                elif read_board(provider, slug):
                    return provider, slug
            except (BoardError, KeyError, TypeError):
                continue
    return None


def board_url(provider: str, token: str) -> str:
    if provider == "workday":
        return "https://" + token.replace("|", "/")
    if provider == "lever":
        region, _, name = token.rpartition(":")
        return f"https://jobs.{'eu.' if region == 'eu' else ''}lever.co/{name}"
    return {"greenhouse": "https://job-boards.greenhouse.io/{}", "ashby": "https://jobs.ashbyhq.com/{}", "workable": "https://apply.workable.com/{}",
            "recruitee": "https://{}.recruitee.com", "smartrecruiters": "https://careers.smartrecruiters.com/{}"}[provider].format(token)


def name_from_token(provider: str, token: str) -> str:
    word = token.split(".")[0] if provider == "workday" else token.rpartition(":")[2]
    return re.sub(r"[-_]+", " ", word).strip().title()


# --- Searching --------------------------------------------------------------------------------------------------------------------

US_STATES = dict(zip(
    "al ak az ar ca co ct de fl ga hi id il in ia ks ky la me md ma mi mn ms mo mt ne nv nh nj nm ny nc nd oh ok or pa ri sc sd tn tx ut vt va wa wv wi wy dc".split(),
    ["alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida", "georgia", "hawaii", "idaho", "illinois", "indiana",
     "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada",
     "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island",
     "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming", "district of columbia"]))
US_NAMES = {"us", "usa", "u.s.", "u.s", "united states", "united states of america", "america"}


def _is_us(place: str) -> bool:
    if re.search(r"\b(united states|usa|u\.s\.a?|us)\b", place, re.I):
        return True
    return bool(re.search(r"(?:,|-)\s*(?:" + "|".join(US_STATES) + r")\b", place, re.I)) or \
        any(re.search(rf"\b{state}\b", place, re.I) for state in US_STATES.values() if state != "georgia")


def location_matches(wanted: str, place: str, remote: bool = False) -> bool:
    wanted, place = wanted.strip().lower(), (place or "").strip().lower()
    if not wanted or not place or wanted in ("anywhere", "remote") and (remote or "remote" in place):
        return True
    if re.fullmatch(r"\d+ locations?", place):  # Workday: the places are listed on the job itself
        return True
    if wanted in US_NAMES:
        return _is_us(place) or bool(re.fullmatch(r"\W*(fully )?remote\W*", place))
    city = wanted.split(",")[0].strip()
    names = {city, US_STATES.get(city, city)} | ({"nyc", "new york"} if city in ("nyc", "new york city", "new york") else set())
    if any(re.search(rf"\b{re.escape(name)}\b", place) for name in names if name):
        return True
    if city in US_STATES.values() and "," not in wanted:
        short = next(k for k, v in US_STATES.items() if v == city)
        if re.search(rf",\s*{short}\b", place):
            return True
    # A remote job counts unless it's tied to somewhere else.
    if remote or "remote" in place:
        rest = re.sub(r"\b(remote|fully|work from home|anywhere|worldwide|global)\b|[^\w ]", " ", place).strip()
        return not rest or (_is_us(place) and _is_us("- " + wanted))
    return False


def search_words(term: str) -> list[str]:
    """"policy analyst, researcher" and "policy analyst OR researcher" are two searches."""
    return [t.strip(" \"'()") for t in re.split(r",|;|\bor\b|\|", term, flags=re.I) if t.strip(" \"'()")]


def title_matches(term: str, title: str) -> bool:
    words = re.findall(r"[\w+#]+", title.lower())
    for option in search_words(term):
        wanted = [w for w in re.findall(r"[\w+#]+", option.lower()) if w not in ("a", "an", "and", "of", "the", "for", "in")]
        if wanted and all(any(word == w or (len(w) > 3 and word.startswith(w.rstrip("s"))) for word in words) for w in wanted):
            return True
    return False


TYPES = {"fulltime": r"full", "parttime": r"part", "contract": r"contract|temporary|fixed", "internship": r"intern|trainee|co-?op"}


def _wanted(job: dict, search: dict) -> bool:
    remote = bool(job.get("remote")) or "remote" in job["location"].lower()
    if not title_matches(search["search_term"], job["title"]) or not location_matches(search["location"], job["location"], remote):
        return False
    if search.get("is_remote") and not remote:
        return False
    if search.get("hours_old") and job.get("posted") and job["posted"] < datetime.now(timezone.utc) - timedelta(hours=max(24, search["hours_old"])):
        return False
    kind = search.get("job_type")
    known = f"{job.get('type') or ''} {job['title'] if kind == 'internship' else ''}".strip()
    return not kind or not known or bool(re.search(TYPES[kind], known, re.I))


def search_companies(companies: list[dict], search: dict, report=lambda company, count, problem: None) -> list[dict]:
    """
    Matching openings from every company, taking turns so one large company can't fill the results.
    `report(company, number of openings, problem)` is called for each company.
    """
    def read(company):
        try:
            jobs = read_board(company["provider"], company["token"], search_words(search["search_term"]))
        except BoardError as e:
            report(company, None, str(e))
            return []
        report(company, len(jobs), None)
        return [{**job, "company": company["name"]} for job in jobs if _wanted(job, search)]

    if not companies:
        return []
    with ThreadPoolExecutor(max_workers=min(6, len(companies))) as pool:
        found = [sorted(jobs, key=lambda j: j.get("posted") or datetime.min.replace(tzinfo=timezone.utc), reverse=True) for jobs in pool.map(read, companies)]
    return [jobs[i] for i in range(max(map(len, found), default=0)) for jobs in found if i < len(jobs)]
