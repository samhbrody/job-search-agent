"""Ask Parallel's Task API for the best email address for one person at one company.

Reads PARALLEL_API_KEY from .env. Only the person's name and company are sent.
"""
import os

from dotenv import load_dotenv
from parallel import Parallel

PROCESSOR = "base"
TIMEOUT_SECONDS = 3600

FIELDS = ("email", "email_type", "source_url", "confidence")
EMAIL_TYPES = {"published", "pattern_guess", "not_found"}
CONFIDENCES = {"high", "medium", "low"}

OUTPUT_SCHEMA = {
    "type": "json",
    "json_schema": {
        "type": "object",
        "properties": {
            "email": {
                "type": "string",
                "description": "Best email address found for this person at this company, or an empty string if none.",
            },
            "email_type": {
                "type": "string",
                "description": (
                    '"published" if the address was found on a page, "pattern_guess" if it was built '
                    'from the company\'s email pattern, "not_found" if nothing was found.'
                ),
            },
            "source_url": {
                "type": "string",
                "description": "URL where the address or the email pattern was found, or an empty string.",
            },
            "confidence": {
                "type": "string",
                "description": 'Confidence in the address: "high", "medium" or "low".',
            },
        },
        "required": list(FIELDS),
        "additionalProperties": False,
    },
}


def make_client() -> Parallel:
    load_dotenv()
    key = os.environ.get("PARALLEL_API_KEY")
    if not key:
        raise RuntimeError("PARALLEL_API_KEY is not set. Add it to .env.")
    return Parallel(api_key=key)


def find_email(person: str, company: str, client: Parallel | None = None) -> dict:
    """Return {"email", "email_type", "source_url", "confidence"} for `person` at `company`."""
    client = client or make_client()
    run = client.task_run.create(
        input={"person": person, "company": company},
        task_spec={"output_schema": OUTPUT_SCHEMA},
        processor=PROCESSOR,
    )
    result = client.task_run.result(run.run_id, api_timeout=TIMEOUT_SECONDS)
    return _validate(result.output.content)


def _validate(content) -> dict:
    if not isinstance(content, dict):
        raise ValueError(f"Expected a JSON object from the Task API, got: {content!r}")
    missing = [f for f in FIELDS if f not in content]
    if missing:
        raise ValueError(f"Task API output is missing fields: {missing}")
    out = {f: content[f] for f in FIELDS}
    if out["email_type"] not in EMAIL_TYPES:
        raise ValueError(f"Unexpected email_type: {out['email_type']!r}")
    if out["confidence"] not in CONFIDENCES:
        raise ValueError(f"Unexpected confidence: {out['confidence']!r}")
    return out
