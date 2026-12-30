# app/workspace.py
"""The API behind the app's screens: jobs with everything that belongs to them, plus background work."""
import json
import re
import sqlite3
import uuid

from flask import jsonify, request, send_file

from . import autopilot as autopilot_module
from . import database
from .autoapply import store as application_store
from .autoapply.manager import write_text_pdf
from .autoapply.profile import get_profile, job_rule_violation, profile_completeness, save_profile
from .cv_files import ensure_cv_pdf
from .cv_utils import normalize_cv_data
from .job_reader import JobReadError, fetch_job, name_job
from .llm import DEFAULT_MODEL, LLMConfigError, LLMError, provider_status, resolve_model
from .posting_check import find_by_pattern, parse_notes
from .tasks import TaskManager
from .writing_check import invented_facts

OUTCOMES = ("interview", "offer", "rejected")
PASTED_URL_PREFIX = "pasted:"


def job_stage(job: dict, application: dict | None) -> str:
    """saved -> cv_ready -> review -> applied -> interview / offer / rejected"""
    if job.get("outcome") in OUTCOMES:
        return job["outcome"]
    if job.get("applied"):
        return "applied"
    if application and application["status"] in ("needs_attention", "ready_for_review"):
        return "review"
    return "cv_ready" if job.get("has_cv") else "saved"


def register(app, autoapply, services):
    """Adds the workspace routes. `services` holds the helpers shared with the older endpoints in main.py."""
    tasks = TaskManager(app.config["BATCH_MAX_WORKERS"])
    app.extensions["tasks"] = tasks
    services["companies"].register(app, tasks)
    autopilot = autopilot_module.register(app, tasks, autoapply, services)
    if not app.config.get("TESTING"):
        autopilot.start_schedule()

    def error(message, status_code):
        return jsonify({"error": message}), status_code

    def body() -> dict:
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    def current_model(profile=None) -> str:
        return (profile or get_profile()).get("model") or DEFAULT_MODEL

    def job_ids_from(data) -> list[int]:
        ids = data.get("job_ids")
        return list(dict.fromkeys(i for i in ids if isinstance(i, int))) if isinstance(ids, list) else []

    def public_url(job) -> str:
        return job["url"] if re.match(r"^https?://", job["url"] or "", re.I) else ""

    def latest_cv(job_id) -> dict | None:
        record = database.get_generated_cv_by_job_id(job_id)
        return json.loads(record["tailored_cv_json"]) if record else None

    def questions_for(job_id) -> list[dict]:
        try:
            return json.loads(database.get_document(job_id, "questions") or "[]")
        except json.JSONDecodeError:
            return []

    def job_details(job_id) -> dict | None:
        job = database.get_job(job_id)
        if not job:
            return None
        cvs = database.list_cvs(job_id)
        summary = application_store.application_summaries_by_job().get(job_id)
        application = application_store.get_application(summary["id"]) if summary else None
        if application:
            application["tab_open"] = autoapply.tab_open(application["id"])
        job["has_cv"] = bool(cvs)
        cv, base = latest_cv(job_id), database.get_base_cv()
        # Older jobs were never checked by the model; patterns are instant.
        job["posting_notes"] = find_by_pattern(job["description"]) if job["posting_notes"] is None else parse_notes(job["posting_notes"])
        return {**job, "url": public_url(job), "apply_url": database.get_job_apply_url(job_id) or "",
                "stage": job_stage(job, application), "cvs": cvs, "cv": cv, "cv_warnings": invented_facts(cv, base["content"])[:12] if cv and base else [],
                "cover_letter": database.get_document(job_id, "cover_letter") or "", "questions": questions_for(job_id),
                "application": application, "tailoring": job_id in tasks.busy_job_ids("tailor"),
                "rule_violation": job_rule_violation(job, get_profile())}

    def person_name(cv) -> str:
        info = ((cv or {}).get("CV") or {}).get("PersonalInformation")
        name = str((info if isinstance(info, dict) else {}).get("Name") or "")
        return re.sub(r"[^\w]+", "_", name).strip("_") or "My"

    def download_name(kind, job, cv) -> str:
        employer = re.sub(r"[^\w]+", "_", job.get("company") or job.get("title") or "").strip("_")
        return "_".join(part for part in (person_name(cv), kind, employer[:50]) if part) + ".pdf"

    # --- Overview -------------------------------------------------------------------
    @app.route("/api/workspace", methods=["GET"])
    def api_workspace():
        """The job list, and what is still missing from the setup."""
        applications = application_store.application_summaries_by_job()
        tailoring = tasks.busy_job_ids("tailor")
        jobs = database.list_job_summaries()
        for job in jobs:
            job["application"] = applications.get(job["id"])
            job["stage"] = job_stage(job, job["application"])
            job["tailoring"] = job["id"] in tailoring
        base = database.get_base_cv()
        return jsonify({"jobs": jobs, "base_cv": {"filename": base["filename"], "updated_at": base["updated_at"]} if base else None,
                        "missing": profile_completeness(get_profile()), "providers": provider_status(),
                        "following": len(services["companies"].followed())})

    @app.route("/api/activity", methods=["GET"])
    def api_activity():
        """Small enough to poll: background tasks and applications."""
        applications = application_store.list_applications(30)
        for application in applications:
            application["tab_open"] = autoapply.tab_open(application["id"])
        return jsonify({"tasks": tasks.all(), "applications": applications, "worker": autoapply.status(),
                        "autopilot": autopilot.status()})

    # --- The user's own CV ------------------------------------------------------------
    @app.route("/api/base-cv", methods=["GET"])
    def api_get_base_cv():
        return jsonify({"base_cv": database.get_base_cv()})

    @app.route("/api/base-cv", methods=["PUT"])
    def api_save_base_cv():
        content, problem = services["read_cv_input"]()
        if problem:
            return problem
        upload = request.files.get("cv_file")
        name = upload.filename if upload and upload.filename else (request.form.get("filename") or "Pasted CV")
        database.save_base_cv(name[:200], content)
        return jsonify({"base_cv": database.get_base_cv()})

    # --- Profile: change only what was edited -------------------------------------------
    @app.route("/api/profile", methods=["PATCH"])
    def api_patch_profile():
        changes = body()
        if not changes:
            return error("Nothing to save", 400)
        profile = save_profile({**get_profile(), **changes})
        return jsonify({"profile": profile, "missing": profile_completeness(profile)})

    # --- Jobs ---------------------------------------------------------------------------
    @app.route("/api/jobs/search", methods=["GET"])
    def api_search_jobs():
        text = (request.args.get("q") or "").strip()
        return jsonify({"ids": database.search_job_ids(text) if text else []})

    @app.route("/api/jobs/read", methods=["POST"])
    def api_read_job():
        """Turns a link or pasted text into job details the user can check before saving."""
        data = body()
        text, url = str(data.get("text") or "").strip(), str(data.get("url") or "").strip()
        if not text and not url:
            return error("Paste a job description or a link.", 400)
        if text:
            job = {"title": "", "company": "", "location": "", "description": text}
        else:
            try:
                job = fetch_job(url)
            except JobReadError as e:
                return error(str(e), 422)
        if not job["title"] or not job["company"]:
            named = name_job(job["description"], current_model())
            job.update({k: job[k] or v for k, v in named.items()})
        return jsonify({"job": {**job, "url": url}})

    @app.route("/api/jobs", methods=["POST"])
    def api_add_job():
        data = {k: str(body().get(k) or "").strip() for k in ("title", "company", "location", "description", "url")}
        if not data["title"] or not data["description"]:
            return error("A job needs a title and a description.", 400)
        if data["url"] and not re.match(r"^https?://", data["url"], re.I):
            return error("The link should start with https://.", 400)
        job_id = database.save_job({**data, "url": data["url"] or f"{PASTED_URL_PREFIX}{uuid.uuid4().hex}", "source": "added by you",
                                    "raw_job_data": {}})
        if job_id is None:
            return error("You've already saved a job with that link.", 409)
        return jsonify({"job": job_details(job_id)}), 201

    @app.route("/api/jobs/<int:job_id>/details", methods=["GET"])
    def api_job_details(job_id):
        job = job_details(job_id)
        return jsonify({"job": job}) if job else error("Job not found", 404)

    @app.route("/api/jobs/<int:job_id>", methods=["PATCH"])
    def api_update_job(job_id):
        data = body()
        job = database.get_job(job_id)
        if not job:
            return error("Job not found", 404)
        fields = {k: str(data[k] or "").strip() for k in ("title", "company", "location", "description", "notes", "url") if k in data}
        if "title" in fields and not fields["title"]:
            return error("A job needs a title.", 400)
        if "url" in fields:
            if fields["url"] and not re.match(r"^https?://", fields["url"], re.I):
                return error("The link should start with https://.", 400)
            if not fields["url"]:  # keep the internal id of a job that has no link
                fields["url"] = job["url"] if not public_url(job) else f"{PASTED_URL_PREFIX}{uuid.uuid4().hex}"
        if "outcome" in data:
            if data["outcome"] not in (*OUTCOMES, None, ""):
                return error("Unknown outcome", 400)
            fields["outcome"] = data["outcome"] or None
        try:
            database.update_job(job_id, fields)
        except sqlite3.IntegrityError:
            return error("Another saved job already has that link.", 409)
        if fields.get("outcome"):
            database.set_applied(job_id, True)
        elif "applied" in data:
            database.set_applied(job_id, bool(data["applied"]))
            if not data["applied"]:
                database.update_job(job_id, {"outcome": None})
        return jsonify({"job": job_details(job_id)})

    @app.route("/api/jobs/delete", methods=["POST"])
    def api_delete_jobs():
        ids = job_ids_from(body())
        if not ids:
            return error("No jobs selected", 400)
        for job_id in ids:
            active = application_store.active_application_for_job(job_id)
            if active:
                autoapply.send_command(active["id"], "cancel")
        return jsonify({"deleted": sum(database.delete_job(job_id) for job_id in ids)})

    # --- CVs -----------------------------------------------------------------------------
    @app.route("/api/tasks/tailor", methods=["POST"])
    def api_tailor():
        """Tailors a CV for each job in the background, then optionally applies."""
        data = body()
        ids, then_apply = job_ids_from(data), bool(data.get("then_apply"))
        profile = get_profile()
        model = current_model(profile)
        base = database.get_base_cv()
        if not ids:
            return error("No jobs selected", 400)
        if not base:
            return error("Add your CV first, so there's something to tailor.", 400)
        if then_apply:
            problem = services["check_apply_prerequisites"](model)
            if problem:
                return problem
        try:
            resolve_model(model)
            template = services["read_template"](profile["include_summary"])
        except LLMConfigError as e:
            return error(str(e), 400)
        except services["TemplateError"] as e:
            return error(str(e), 500)

        busy = tasks.busy_job_ids("tailor")
        jobs = [job for job in map(database.get_job, ids) if job and job["id"] not in busy]
        if not jobs:
            return error("Those jobs are already being tailored.", 409)
        has_cv = {job["id"]: bool(database.list_cvs(job["id"])) for job in jobs}

        def work(task, item):
            job = database.get_job(item["job_id"])
            if not job:
                raise ValueError("This job was deleted.")
            if not (then_apply and has_cv[job["id"]]):
                if not (job["description"] or "").strip():
                    raise ValueError("This job has no description. Add one, then try again.")
                services["tailor_for_job"](job, base["content"], template, model, profile["include_summary"])
            if then_apply and not task.cancelled:
                _, problem = services["queue_application"](job["id"], profile["auto_submit"], model, profile)
                if problem:
                    raise ValueError(problem[0])
                return "Application queued"
            return "CV ready"

        label = f"Tailoring a CV for {jobs[0]['title']}" if len(jobs) == 1 else f"Tailoring {len(jobs)} CVs"
        if then_apply:
            label = f"Preparing {len(jobs)} application{'' if len(jobs) == 1 else 's'}"
        task = tasks.run_items("tailor", label, [{"job_id": j["id"], "title": j["title"]} for j in jobs], work)
        return jsonify({"task": task.to_dict()}), 202

    @app.route("/api/jobs/<int:job_id>/cv", methods=["PUT"])
    def api_save_cv(job_id):
        """Saves an edited CV (or an older version) as the job's newest version."""
        data = body()
        job = database.get_job(job_id)
        if not job:
            return error("Job not found", 404)
        cv_json = data.get("cv")
        if data.get("version"):
            record = database.get_cv(int(data["version"])) if str(data["version"]).isdigit() else None
            cv_json = json.loads(record["tailored_cv_json"]) if record and record["job_id"] == job_id else None
        if not isinstance(cv_json, dict) or not cv_json:
            return error("Missing CV", 400)
        cv_text = json.dumps(normalize_cv_data(cv_json), indent=2, ensure_ascii=False)
        outputs = services["save_outputs"](cv_text, services["cv_title"](job))
        if not outputs["pdf_ok"]:
            return error("Couldn't turn that CV into a PDF.", 500)
        database.save_generated_cv(job_id, outputs["pdf_filename"], cv_text)
        return jsonify({"job": job_details(job_id)})

    @app.route("/api/cvs/<int:cv_id>", methods=["GET"])
    def api_get_cv(cv_id):
        record = database.get_cv(cv_id)
        return jsonify({"cv": json.loads(record["tailored_cv_json"])}) if record else error("CV not found", 404)

    @app.route("/api/cvs/<int:cv_id>/pdf", methods=["GET"])
    def api_cv_pdf(cv_id):
        record = database.get_cv(cv_id)
        path = ensure_cv_pdf(record["cv_filename"], app.config["GENERATED_PDFS_FOLDER"]) if record else None
        if not path:
            return error("CV not found", 404)
        name = download_name("CV", database.get_job(record["job_id"]) or {}, json.loads(record["tailored_cv_json"]))
        return send_file(path, mimetype="application/pdf", as_attachment="download" in request.args, download_name=name)

    # --- Cover letter and questions ----------------------------------------------------------
    def writing_context(job_id):
        """(job, cv, None) or (None, None, error response)."""
        job = database.get_job(job_id)
        if not job:
            return None, None, error("Job not found", 404)
        cv = latest_cv(job_id)
        if not cv:
            return None, None, error("Tailor a CV for this job first.", 400)
        if not (job["description"] or "").strip():
            return None, None, error("This job has no description yet.", 400)
        return job, cv, None

    @app.route("/api/jobs/<int:job_id>/cover-letter", methods=["POST"])
    def api_write_cover_letter(job_id):
        job, cv, problem = writing_context(job_id)
        if problem:
            return problem
        try:
            text = services["generate_cover_letter"](cv, services["safe_description"](job, current_model()), current_model())
        except LLMConfigError as e:
            return error(str(e), 400)
        except LLMError as e:
            return error(f"Couldn't write the letter: {e}", 502)
        database.save_document(job_id, "cover_letter", text)
        return jsonify({"cover_letter": text})

    @app.route("/api/jobs/<int:job_id>/cover-letter", methods=["PUT"])
    def api_save_cover_letter(job_id):
        if not database.get_job(job_id):
            return error("Job not found", 404)
        text = str(body().get("cover_letter") or "").strip()
        database.save_document(job_id, "cover_letter", text)
        return jsonify({"cover_letter": text})

    @app.route("/api/jobs/<int:job_id>/cover-letter.pdf", methods=["GET"])
    def api_cover_letter_pdf(job_id):
        import io
        text = database.get_document(job_id, "cover_letter")
        if not text:
            return error("No cover letter yet", 404)
        buffer = io.BytesIO()
        write_text_pdf(text, buffer)
        buffer.seek(0)
        return send_file(buffer, mimetype="application/pdf", as_attachment=True,
                         download_name=download_name("Cover_Letter", database.get_job(job_id), latest_cv(job_id)))

    @app.route("/api/jobs/<int:job_id>/questions", methods=["POST"])
    def api_ask_question(job_id):
        question = str(body().get("question") or "").strip()
        if not question:
            return error("Type a question first.", 400)
        job, cv, problem = writing_context(job_id)
        if problem:
            return problem
        try:
            answer = services["answer_question"](cv, services["safe_description"](job, current_model()), question, current_model())
        except LLMConfigError as e:
            return error(str(e), 400)
        except LLMError as e:
            return error(f"Couldn't write an answer: {e}", 502)
        items = [q for q in questions_for(job_id) if q["question"] != question] + [{"question": question, "answer": answer}]
        database.save_document(job_id, "questions", json.dumps(items, ensure_ascii=False))
        return jsonify({"questions": items})

    @app.route("/api/jobs/<int:job_id>/questions", methods=["PUT"])
    def api_save_questions(job_id):
        if not database.get_job(job_id):
            return error("Job not found", 404)
        given = body().get("questions")
        items = [{"question": str(q["question"]), "answer": str(q.get("answer") or "")}
                 for q in (given if isinstance(given, list) else []) if isinstance(q, dict) and q.get("question")]
        database.save_document(job_id, "questions", json.dumps(items, ensure_ascii=False) if items else "")
        return jsonify({"questions": items})

    # --- Finding jobs and background work ------------------------------------------------------
    @app.route("/api/tasks/find-jobs", methods=["POST"])
    def api_find_jobs():
        data = body()
        search = services["search_params"](data)
        if not str(data.get("search_term") or "").strip():
            return error("What kind of job are you looking for?", 400)
        if not search["site_names"]:
            return error("Pick at least one site.", 400)
        if search["site_names"] == ["company"] and not services["companies"].followed():
            return error("Follow some companies first, under Me, Companies.", 400)
        if any(t["kind"] == "find" and t["status"] == "running" for t in tasks.all()):
            return error("A search is already running. You can follow it on Today.", 409)
        label = f"Searching for {search['search_term']}" + (f" in {search['location']}" if search["location"] else "")
        task = tasks.run("find", label, lambda t: services["find_jobs"](search, t))
        return jsonify({"task": task.to_dict()}), 202

    @app.route("/api/tasks/<int:task_id>/cancel", methods=["POST"])
    def api_cancel_task(task_id):
        return jsonify({"ok": True}) if tasks.cancel(task_id) else error("That has already finished.", 409)

    # --- Reviewing a filled form -----------------------------------------------------------------
    @app.route("/api/applications/<int:app_id>/answer", methods=["PUT"])
    def api_change_answer(app_id):
        data = body()
        application = application_store.get_application(app_id)
        if not application:
            return error("Application not found", 404)
        if application["status"] != "ready_for_review":
            return error("Answers can be changed once the form is waiting for your review.", 409)
        if not any(f["id"] == data.get("field_id") for f in application["fields"]):
            return error("That question isn't part of this form.", 404)
        problem = autoapply.send_command(app_id, {"set_field": data["field_id"], "value": str(data.get("value") or "")})
        return error(problem, 409) if problem else (jsonify({"ok": True}), 202)
