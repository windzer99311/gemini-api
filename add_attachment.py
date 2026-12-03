import mimetypes
import uuid

from action_token import DEFAULT_USER_AGENT

UPLOAD_ENDPOINT = "https://content-push.googleapis.com/upload"
UPLOAD_AUTH = "Basic c2F2ZXM6cyNMdGhlNmxzd2F2b0RsN3J1d1U="
PUSH_ID = "feeds/mcudyrk2a4khkz"


def upload_attachment(session, file_bytes: bytes, filename: str = "reference.png", mime_type: str = "") -> list:
    """
    New Gemini Web resumable upload flow via content-push.googleapis.com:
      1. OPTIONS -> UPLOAD_ENDPOINT
      2. POST    -> UPLOAD_ENDPOINT (X-Goog-Upload-Command: start, body: "File name: <filename>")
                    returns X-Goog-Upload-Url
      3. OPTIONS -> upload_url
      4. POST    -> upload_url (X-Goog-Upload-Command: upload, finalize, body: raw file bytes)
                    returns file_id string
    Returns the attachment structure expected by StreamGenerate inner[0][3]:
      [[[file_id], filename]]
    """
    if not mime_type:
        guessed, _ = mimetypes.guess_type(filename)
        mime_type = guessed or "image/png"

    size = len(file_bytes)
    base_headers = {
        "Accept": "*/*",
        "Authorization": UPLOAD_AUTH,
        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        "Origin": "https://gemini.google.com",
        "Referer": "https://gemini.google.com/",
        "Push-ID": PUSH_ID,
        "X-Goog-Upload-Command": "start",
        "X-Goog-Upload-Header-Content-Length": str(size),
        "X-Goog-Upload-Protocol": "resumable",
        "X-Tenant-Id": "bard-storage",
        "User-Agent": DEFAULT_USER_AGENT,
    }

    # 1. Preflight OPTIONS
    opt1 = session.options(UPLOAD_ENDPOINT, headers=base_headers, timeout=60)
    opt1.raise_for_status()

    # 2. Start resumable upload
    start_headers = dict(base_headers)
    start_headers["Size"] = str(size)
    start_resp = session.post(
        UPLOAD_ENDPOINT,
        headers=start_headers,
        data=f"File name: {filename}".encode("utf-8"),
        timeout=60,
    )
    start_resp.raise_for_status()
    upload_url = (start_resp.headers.get("X-Goog-Upload-Url") or "").strip()
    if not upload_url:
        raise ValueError("Gemini upload start did not return X-Goog-Upload-Url")

    # 3. Preflight OPTIONS on upload URL
    opt2 = session.options(upload_url, headers=start_headers, timeout=60)
    opt2.raise_for_status()

    # 4. Upload and finalize bytes
    final_headers = dict(start_headers)
    final_headers["Content-Type"] = mime_type
    final_headers["X-Goog-Upload-Command"] = "upload, finalize"
    final_headers["X-Goog-Upload-Offset"] = "0"

    final_resp = session.post(upload_url, headers=final_headers, data=file_bytes, timeout=120)
    final_resp.raise_for_status()

    file_id = final_resp.text.strip()
    if not file_id:
        raise ValueError("Gemini upload finalize returned an empty file ID")

    # New inner[0][3] attachment format
    return [[[file_id], filename]]
