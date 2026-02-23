from __future__ import annotations

import re
from email import policy
from email.parser import BytesParser
from html import unescape
from typing import Any
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel


app = FastAPI(title="Simple Email Intake")

URL_PATTERN = re.compile(r"(https?://[^\s<>\"]+)")
HTML_TAG_PATTERN = re.compile(r"<[^>]+>")


class EmailIntakeRequest(BaseModel):
    raw_email: str


def _extract_urls(text: str) -> list[str]:
    urls = [match.group(1).rstrip(".,;:!?)]}") for match in URL_PATTERN.finditer(text)]
    # Preserve order while removing duplicates.
    return list(dict.fromkeys(urls))


def _html_to_text(html: str) -> str:
    return unescape(HTML_TAG_PATTERN.sub(" ", html))


def parse_email_bytes(raw_email_bytes: bytes) -> dict[str, Any]:
    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw_email_bytes)
    except Exception as exc:
        raise ValueError("Invalid email format") from exc

    sender = msg.get("From", "")
    subject = msg.get("Subject", "")

    text_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, Any]] = []

    for part in msg.walk():
        if part.is_multipart():
            continue

        content_type = part.get_content_type()
        content_disposition = (part.get_content_disposition() or "").lower()
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""

        if content_disposition == "attachment" or filename:
            attachments.append(
                {
                    "filename": filename or "unknown",
                    "content_type": content_type,
                    "size_bytes": len(payload),
                }
            )
            continue

        charset = part.get_content_charset() or "utf-8"
        try:
            decoded = payload.decode(charset, errors="replace")
        except LookupError:
            decoded = payload.decode("utf-8", errors="replace")

        if content_type == "text/plain":
            text_parts.append(decoded)
        elif content_type == "text/html":
            html_parts.append(decoded)

    body_text = "\n".join(p.strip() for p in text_parts if p.strip())
    if not body_text and html_parts:
        body_text = "\n".join(_html_to_text(h).strip() for h in html_parts if h.strip())

    urls = _extract_urls(body_text)
    if html_parts:
        html_urls = _extract_urls("\n".join(html_parts))
        urls = list(dict.fromkeys(urls + html_urls))

    return {
        "sender": sender,
        "subject": subject,
        "body": body_text,
        "attachments": attachments,
        "urls": urls,
    }


def parse_email(raw_email: str) -> dict[str, Any]:
    return parse_email_bytes(raw_email.encode("utf-8", errors="replace"))


@app.post("/intake")
def intake_email(payload: EmailIntakeRequest) -> dict[str, Any]:
    if not payload.raw_email.strip():
        raise HTTPException(status_code=400, detail="raw_email is required")

    try:
        return parse_email(payload.raw_email)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/intake/upload")
async def intake_email_upload(
    file: Optional[UploadFile] = File(default=None),
    raw_email: Optional[str] = Form(default=None),
) -> dict[str, Any]:
    raw_bytes = b""

    if file is not None:
        raw_bytes = await file.read()
    elif raw_email is not None:
        raw_bytes = raw_email.encode("utf-8", errors="replace")
    else:
        raise HTTPException(
            status_code=400,
            detail="Provide either 'file' (multipart file) or 'raw_email' (form text).",
        )

    if not raw_bytes.strip():
        raise HTTPException(status_code=400, detail="Email content is empty")

    try:
        return parse_email_bytes(raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
