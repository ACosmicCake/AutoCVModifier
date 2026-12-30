# app/companies.py
"""The companies whose careers pages are searched, and finding them."""
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests
from flask import jsonify, request

from . import database
from .company_boards import (PROVIDER_NAMES, BoardError, board_by_name, board_from_url, board_in, board_url, name_from_token, read_board, same_company)

logger = logging.getLogger(__name__)

STATUSES = ("following", "suggested", "ignored")


def add(text: str) -> dict:
    """Follows a company given by name or link. Raises BoardError if its careers page can't be read."""
    text = text.strip()
    is_link = bool(re.match(r"^https?://", text, re.I)) or bool(re.fullmatch(r"[\w-]+(\.[\w-]+)+(/\S*)?", text))
    if is_link:
        board = board_from_url(text if re.match(r"^https?://", text, re.I) else f"https://{text}")
        if not board:
            raise BoardError("That site's careers page isn't on a system the app can read. Use \"Paste a job\" for its openings.")
        name = name_from_token(*board)
    else:
        board, name = board_by_name(text), text
        if not board:
            raise BoardError(f"Couldn't find {text}'s careers page by name. Paste the link to it instead.")
    count = len(read_board(*board))
    return database.save_company(name, *board, "following", count)


def discover(task) -> dict:
    """Suggests companies from the user's own job list: first from links to careers pages, then by name."""
    known = database.list_companies()
    boards = {(c["provider"], c["token"].lower()) for c in known}
    names = [c["name"] for c in known]
    links, by_name = {}, []
    for company, raw in database.job_companies():
        try:
            data = json.loads(raw or "{}")
        except json.JSONDecodeError:
            data = {}
        link = (data.get("job_url_direct") if isinstance(data, dict) else "") or ""
        if company and any(same_company(company, n) for n in names):
            continue
        if board_in(link) or "grnh.se/" in link:
            links.setdefault(link if "grnh.se/" in link else board_in(link), company)
        elif company and company not in by_name:
            by_name.append(company)
    work = [(k, v) for k, v in links.items()] + [(None, name) for name in by_name]
    done = found = 0

    def look(item):
        nonlocal done, found
        where, company = item
        try:
            if task.cancelled:
                return
            if isinstance(where, str):  # Greenhouse's short links have to be followed
                where = board_in(requests.get(where, timeout=(8, 15), stream=True).url)
            board = where or board_by_name(company)
            if board and (board[0], board[1].lower()) not in boards:
                boards.add((board[0], board[1].lower()))
                count = len(read_board(*board))
                if count:
                    database.save_company(company or name_from_token(*board), *board, "suggested", count)
                    found += 1
        except (BoardError, requests.exceptions.RequestException):
            pass
        finally:
            done += 1
            task.message = f"Checked {done} of {len(work)}, found {found}"

    if work:
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(look, work))
    return {"found": found}


def followed() -> list[dict]:
    return [c for c in database.list_companies() if c["status"] == "following"]


def record_check(company: dict, count: int | None, problem: str | None):
    database.update_company(company["id"], last_checked_at=datetime.now(), last_error=problem,
                            **({} if count is None else {"open_jobs": count}))


def register(app, tasks):
    def error(message, status_code):
        return jsonify({"error": message}), status_code

    def listing():
        return jsonify({"companies": [{**c, "system": PROVIDER_NAMES[c["provider"]], "url": board_url(c["provider"], c["token"])}
                                      for c in database.list_companies() if c["status"] != "ignored"]})

    @app.route("/api/companies", methods=["GET"])
    def api_companies():
        return listing()

    @app.route("/api/companies", methods=["POST"])
    def api_add_company():
        text = str((request.get_json(silent=True) or {}).get("text") or "").strip()
        if not text:
            return error("Type a company's name, or paste the link to its careers page.", 400)
        try:
            company = add(text)
        except BoardError as e:
            return error(str(e), 422)
        return jsonify({"company": company}), 201

    @app.route("/api/companies", methods=["PATCH"])
    def api_update_companies():
        """Follows, or stops showing, several companies at once."""
        data = request.get_json(silent=True) or {}
        ids = [i for i in data.get("ids") or [] if isinstance(i, int)]
        if data.get("status") not in STATUSES or not ids:
            return error("Pick a company first.", 400)
        for company_id in ids:
            database.update_company(company_id, status=data["status"])
        return listing()

    @app.route("/api/tasks/discover-companies", methods=["POST"])
    def api_discover_companies():
        if any(t["kind"] == "companies" and t["status"] == "running" for t in tasks.all()):
            return error("Already looking.", 409)
        task = tasks.run("companies", "Looking for the careers pages of companies in your list", discover)
        return jsonify({"task": task.to_dict()}), 202
