# app/cv_files.py
"""Finds a generated CV's PDF, rebuilding it from the database if the file has gone missing."""
import logging
import os

from . import database
from .pdf_generator import generate_cv_pdf_from_json_string

logger = logging.getLogger(__name__)


def ensure_cv_pdf(cv_filename: str, folder: str) -> str | None:
    """Returns the PDF's path, or None if there is no file and nothing to rebuild it from."""
    if not cv_filename or os.path.basename(cv_filename) != cv_filename:
        return None
    path = os.path.join(folder, cv_filename)
    if os.path.isfile(path) and os.path.getsize(path):
        return path
    record = database.get_cv_by_filename(cv_filename)
    if not record:
        return None
    logger.info("Rebuilding missing PDF %s", cv_filename)
    # Built under another name first, so a half-written file is never served.
    temp_path = f"{path}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    try:
        if not generate_cv_pdf_from_json_string(record["tailored_cv_json"], temp_path):
            return None
        os.replace(temp_path, path)
        return path
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)
