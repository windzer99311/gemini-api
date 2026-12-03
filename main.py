import base64
import json
import os
import random
import re
import uuid
from typing import Optional

import requests
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import JSONResponse

from action_token import DEFAULT_USER_AGENT, gemini_base_url, get_action_token
from add_attachment import upload_attachment
from available_models import get_models
from continue_old_chat import get_chat_resume_setting

app = FastAPI(title="New Version Gemini Web Reverse API")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
COOKIE_FILE = os.path.join(BASE_DIR, "cookies.json")
MODEL_FILE = os.path.join(BASE_DIR, "models.json")
CONV_FILE = os.path.join(BASE_DIR, "conversation_state.json")

THINKING_LEVELS = {
    "low": 1,
    "medium": 4,
    "high": 2,
}

IMAGE_URL_RE = re.compile(r"^https://lh3\.googleusercontent\.com/(?:gg-dl|gg)/")
PLACEHOLDER_RE = re.compile(r"^https?://googleusercontent\.com/(?:image_generation_content|img_gen)/\d+\s*$")


def _parse_cookie_header(cookie_header: str) -> dict:
    cookies = {}
    for part in cookie_header.split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            cookies[k.strip()] = v.strip()
    return cookies


def _build_session(cookie_data: dict) -> requests.Session:
    session = requests.Session()
    cookies = cookie_data.get("cookies", {})
    for k, v in cookies.items():
        session.cookies.set(k, v, domain=".google.com")
    return session


def _load_json(path: str, default=None):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def _save_json(path: str, data) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def build_model_headers(model_info: dict, request_id: str, generation_id: str, thinking_level: int = 1) -> dict:
    """
    Builds the new Gemini Web request headers:
      - x-goog-ext-525001261-jspb (model_id, capacity at index 11 or 12, model_number, thinking_level, generation_id)
      - x-goog-ext-525005358-jspb ([request_id, 1])
      - x-goog-ext-73010989-jspb  ("[0]")
      - x-goog-ext-73010990-jspb  ("[0,0,0]")
    """
    cap_field = model_info.get("capacity_field", 12)
    offset = cap_field - 12
    header_arr = [None] * (17 + offset)
    header_arr[0] = 1
    header_arr[4] = model_info["model_id"]
    header_arr[7] = 0
    header_arr[8] = [4, 5, 6, 8]
    header_arr[cap_field - 1] = model_info.get("capacity", 1)
    header_arr[14 + offset] = model_info.get("model_number", 1)
    header_arr[15 + offset] = thinking_level
    header_arr[16 + offset] = generation_id

    return {
        "Content-Type": "application/x-www-form-urlencoded;charset=utf-8",
        "Origin": "https://gemini.google.com",
        "Referer": "https://gemini.google.com/",
        "User-Agent": DEFAULT_USER_AGENT,
        "X-Same-Domain": "1",
        "x-goog-ext-525001261-jspb": json.dumps(header_arr, separators=(",", ":")),
        "x-goog-ext-525005358-jspb": json.dumps([request_id, 1], separators=(",", ":")),
        "x-goog-ext-73010989-jspb": "[0]",
        "x-goog-ext-73010990-jspb": "[0,0,0]",
    }


def build_generate_inner(
    prompt: str,
    attachment_data: Optional[list],
    model_number: int,
    language: str,
    request_id: str,
    conversation_id: str = "",
    response_id: str = "",
    choice_id: str = "",
) -> list:
    """
    Builds the new 81-element StreamGenerate inner payload.
    """
    if attachment_data:
        message_content = [prompt, 0, None, attachment_data, None, None, 0]
    else:
        message_content = [prompt]

    metadata = [conversation_id, response_id, choice_id, None, None, None, None, None, None, ""]

    inner = [None] * 81
    inner[0] = message_content
    inner[1] = [language]
    inner[2] = metadata
    inner[6] = [1]
    inner[7] = 1
    inner[10] = 1
    inner[11] = 0
    inner[17] = [[0]]
    inner[18] = 0
    inner[27] = 1
    inner[30] = [4]
    inner[41] = [1]
    inner[53] = 0
    inner[59] = request_id
    inner[61] = []
    inner[68] = 1
    inner[79] = model_number
    inner[80] = 1
    return inner


def _find_image_urls(node, urls: list) -> None:
    if isinstance(node, str):
        if IMAGE_URL_RE.match(node):
            urls.append(node)
    elif isinstance(node, list):
        for item in node:
            _find_image_urls(item, urls)
    elif isinstance(node, dict):
        for v in node.values():
            _find_image_urls(v, urls)


def parse_stream_response(raw_text: str) -> dict:
    blocks = re.split(r"\n\d+\n", raw_text)
    result = {"conversation_id": "", "response_id": "", "choice_id": "", "text": "", "image_urls": []}
    image_urls = []

    for block in blocks:
        block = block.strip()
        if not block or not block.startswith('[["wrb.fr"'):
            continue
        try:
            outer = json.loads(block)
        except json.JSONDecodeError:
            continue

        for entry in outer if isinstance(outer, list) else []:
            if not (isinstance(entry, list) and len(entry) >= 3 and entry[0] == "wrb.fr" and entry[2]):
                continue
            try:
                inner = json.loads(entry[2])
            except (json.JSONDecodeError, TypeError):
                continue

            if isinstance(inner, list) and len(inner) > 1 and isinstance(inner[1], list) and len(inner[1]) >= 2:
                if isinstance(inner[1][0], str):
                    result["conversation_id"] = inner[1][0]
                if isinstance(inner[1][1], str):
                    result["response_id"] = inner[1][1]

            if isinstance(inner, list) and len(inner) > 4 and isinstance(inner[4], list) and inner[4]:
                candidate = inner[4][0]
                if isinstance(candidate, list) and len(candidate) > 1:
                    if isinstance(candidate[0], str):
                        result["choice_id"] = candidate[0]
                    text_field = candidate[1]
                    if isinstance(text_field, list) and text_field and isinstance(text_field[0], str):
                        text = text_field[0]
                        if not PLACEHOLDER_RE.match(text.strip()):
                            result["text"] = text

            _find_image_urls(inner, image_urls)

    if image_urls:
        result["image_urls"] = list(dict.fromkeys(image_urls))
    return result


def _download_image_b64(session: requests.Session, img_url: str) -> str:
    """Downloads a Google-hosted generated image with authenticated cookies and returns base64."""
    sized_url = img_url if "=s" in img_url else f"{img_url}=s1024-rj"
    resp = session.get(sized_url, headers={"User-Agent": DEFAULT_USER_AGENT}, timeout=60, allow_redirects=True)
    if resp.status_code == 200 and resp.headers.get("content-type", "").startswith("image/"):
        return base64.b64encode(resp.content).decode("ascii")
    return ""


def _resolve_model(models: list[dict], requested: str) -> dict:
    if not models:
        raise ValueError("No models available. Call POST /set_cookies first.")
    req = (requested or "").strip().lower()
    if req.isdigit():
        idx = int(req) - 1
        if 0 <= idx < len(models):
            return models[idx]
    for m in models:
        if m["name"].lower() == req or m["model_id"].lower() == req or m["display_name"].lower() == req:
            return m
    return models[0]


@app.get("/")
def root():
    return {"status": "New Version Gemini Web Reverse API running"}


@app.get("/models")
def list_models():
    models = _load_json(MODEL_FILE, [])
    return {"models": models}


@app.post("/set_cookies")
def api_set_cookies(data: dict):
    """
    Accepts either:
      {"cookie_header": "SID=...; __Secure-1PSID=...; __Secure-1PSIDTS=..."}
    or:
      {"__Secure-1PSID": "...", "__Secure-1PSIDTS": "...", "auth_user": ""}
    """
    cookie_header = (data.get("cookie_header") or "").strip()
    if cookie_header:
        cookies = _parse_cookie_header(cookie_header)
    else:
        cookies = {k: v for k, v in data.items() if k != "auth_user" and isinstance(v, str) and v.strip()}

    if not cookies.get("__Secure-1PSID") or not cookies.get("__Secure-1PSIDTS"):
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": "Both __Secure-1PSID and __Secure-1PSIDTS are required (or pass full cookie_header)."},
        )

    auth_user = str(data.get("auth_user") or "").strip()
    cookie_payload = {"auth_user": auth_user, "cookies": cookies}
    _save_json(COOKIE_FILE, cookie_payload)

    try:
        session = _build_session(cookie_payload)
        action_token = get_action_token(session, auth_user=auth_user)
        models = get_models(session, action_token, auth_user=auth_user)
        _save_json(MODEL_FILE, models)
        return {
            "success": True,
            "message": "Cookies verified and models discovered.",
            "available_models": models,
        }
    except Exception as e:
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@app.post("/chat")
def chat(
    message: str = Form(...),
    previous_chat_continue: str = Form("false"),
    model: str = Form("gemini-auto"),
    attachment: Optional[UploadFile] = File(None),
    old_conversation: Optional[str] = Form(None),
    thinking_level: str = Form("low"),
    include_image_b64: str = Form("false"),
):
    cookie_data = _load_json(COOKIE_FILE)
    if not cookie_data:
        return JSONResponse(status_code=400, content={"success": False, "error": "Cookies not set. Call POST /set_cookies first."})

    models = _load_json(MODEL_FILE, [])
    auth_user = cookie_data.get("auth_user", "")
    session = _build_session(cookie_data)

    try:
        action_token = get_action_token(session, auth_user=auth_user)
        if not models:
            models = get_models(session, action_token, auth_user=auth_user)
            _save_json(MODEL_FILE, models)
        selected_model = _resolve_model(models, model)
    except Exception as e:
        return JSONResponse(status_code=500, content={"success": False, "error": f"Session init failed: {e}"})

    # Optional attachment upload via new content-push.googleapis.com endpoint
    attachment_data = None
    if attachment is not None:
        file_bytes = attachment.file.read()
        if file_bytes:
            try:
                attachment_data = upload_attachment(
                    session,
                    file_bytes,
                    filename=attachment.filename or "reference.png",
                    mime_type=attachment.content_type or "",
                )
            except Exception as e:
                return JSONResponse(status_code=500, content={"success": False, "error": f"Attachment upload failed: {e}"})

    # Conversation state / resume
    should_continue = previous_chat_continue.strip().lower() == "true"
    conv_id, resp_id, choice_id = "", "", ""
    if should_continue:
        if old_conversation and old_conversation.strip():
            resumed = get_chat_resume_setting(session, action_token, old_conversation.strip(), auth_user=auth_user)
            conv_id, resp_id, choice_id = resumed["c_id"], resumed["r_id"], resumed["rc_id"]
        else:
            saved = _load_json(CONV_FILE, {})
            conv_id = saved.get("conversation_id", "")
            resp_id = saved.get("response_id", "")
            choice_id = saved.get("choice_id", "")
    else:
        _save_json(CONV_FILE, {"conversation_id": "", "response_id": "", "choice_id": ""})

    language = "en"
    request_id = str(uuid.uuid4())
    generation_id = str(uuid.uuid4())
    t_level = THINKING_LEVELS.get(thinking_level.strip().lower(), 1)

    headers = build_model_headers(selected_model, request_id, generation_id, thinking_level=t_level)
    inner = build_generate_inner(
        prompt=message,
        attachment_data=attachment_data,
        model_number=selected_model.get("model_number", 1),
        language=language,
        request_id=request_id,
        conversation_id=conv_id,
        response_id=resp_id,
        choice_id=choice_id,
    )

    outer = [None, json.dumps(inner, separators=(",", ":"))]
    form_data = {
        "at": action_token["at"],
        "f.req": json.dumps(outer, separators=(",", ":")),
    }

    params = {
        "at": action_token["at"],
        "hl": language,
        "_reqid": str(random.randint(10000, 99999)),
        "rt": "c",
    }
    if action_token.get("bl"):
        params["bl"] = action_token["bl"]
    if action_token.get("f_sid"):
        params["f.sid"] = action_token["f_sid"]

    gen_url = f"{gemini_base_url(auth_user)}/_/BardChatUi/data/assistant.lamda.BardFrontendService/StreamGenerate"
    resp = session.post(gen_url, params=params, data=form_data, headers=headers, timeout=180)
    resp.raise_for_status()

    parsed = parse_stream_response(resp.text)
    new_conv = parsed["conversation_id"] or conv_id
    new_resp = parsed["response_id"] or resp_id
    new_choice = parsed["choice_id"] or choice_id
    _save_json(CONV_FILE, {"conversation_id": new_conv, "response_id": new_resp, "choice_id": new_choice})

    images_b64 = []
    if include_image_b64.strip().lower() == "true":
        for img_url in parsed["image_urls"]:
            b64 = _download_image_b64(session, img_url)
            if b64:
                images_b64.append(b64)

    result = {
        "success": True,
        "model": selected_model["name"],
        "text": parsed["text"],
        "image_urls": parsed["image_urls"],
        "conversation_id": new_conv,
    }
    if images_b64:
        result["images_b64"] = images_b64
    return result
