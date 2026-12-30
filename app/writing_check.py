# app/writing_check.py
"""Checks a tailored CV against the original: nothing made up, and no stock phrases that read as machine-written."""
import re

STOCK_PHRASES = [
    "leverag", "spearhead", "passionate about", "proven track record", "results-driven", "results-oriented", "detail-oriented", "dynamic environment",
    "fast-paced environment", "cutting-edge", "state-of-the-art", "synerg", "seamless", "delve", "testament to", "utiliz", "holistic", "robust",
    "game-chang", "best-in-class", "thought leader", "visionary", "transformative", "tapestry", "ever-evolving", "underscor", "pivotal", "orchestrat",
    "foster a culture", "fostered a", "honed", "adept at", "well-versed", "demonstrated ability", "strong foundation in", "drive innovation", "driving innovation",
]
# "..., ensuring high quality" and the like: a clause that adds a claim but no fact.
EMPTY_ENDING = re.compile(r",\s+(?:thereby |thus )?(?:ensuring|resulting in|demonstrating|showcasing|highlighting|enabling|fostering|driving|enhancing|contributing to|"
                          r"leading to|reinforcing|underscoring)\b[^,.;]*[.]?$", re.I)


def _numbers(text: str) -> set[str]:
    return {re.sub(r"[,\s]", "", n).rstrip(".") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def _plain(text) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


def _sentences(cv: dict):
    """(where, sentence) for everything the model phrased itself."""
    summary = cv.get("SummaryOrObjective")
    summary = summary.get("Statement") if isinstance(summary, dict) else summary
    if summary:
        yield "Summary", str(summary)
    for section, name, lists in (("ProfessionalExperience", "CompanyName", ("ResponsibilitiesAndAchievements",)),
                                 ("Projects", "ProjectName", ("Description", "KeyContributionsOrTechnologiesUsed"))):
        for item in cv.get(section) or []:
            if isinstance(item, dict):
                for key in lists:
                    value = item.get(key) or []
                    for line in value if isinstance(value, list) else [value]:
                        yield str(item.get(name) or section), str(line)


def invented_facts(cv_json: dict, original: str) -> list[str]:
    """Employers, schools and figures in the tailored CV that the original doesn't contain."""
    cv = cv_json.get("CV", cv_json) if isinstance(cv_json, dict) else {}
    source, known = _plain(original), _numbers(original)
    problems = []
    for section, key, what in (("ProfessionalExperience", "CompanyName", "employer"), ("Education", "InstitutionName", "school"),
                               ("Certifications", "CertificationName", "certification")):
        for item in cv.get(section) or []:
            name = _plain(item.get(key)) if isinstance(item, dict) else ""
            if name and name not in source:
                problems.append(f"The {what} \"{item[key]}\" isn't in your own CV.")
    for where, line in _sentences(cv):
        for number in sorted(_numbers(line) - known):
            problems.append(f"The figure {number} under {where} isn't in your own CV: \"{line[:140]}\"")
    return problems


def style_problems(cv_json: dict, original: str) -> list[str]:
    cv = cv_json.get("CV", cv_json) if isinstance(cv_json, dict) else {}
    source, problems, openings = original.lower(), [], {}
    for where, line in _sentences(cv):
        lower = line.lower()
        for phrase in STOCK_PHRASES:
            if phrase in lower and phrase not in source:  # the candidate's own words are fine
                problems.append(f"Stock phrase \"{phrase}...\" in: \"{line[:140]}\"")
        if EMPTY_ENDING.search(line):
            problems.append(f"Ends with a claim that adds no fact: \"{line[-120:]}\"")
        if "\u2014" in line and "\u2014" not in original:
            problems.append(f"Uses a long dash: \"{line[:140]}\"")
        first = lower.split()[0] if lower.split() else ""
        openings.setdefault(first, []).append(line)
    problems += [f"{len(lines)} points start with \"{word}\"" for word, lines in openings.items() if word and len(lines) > 3]
    return problems
