import json
import random
import re

from action_token import DEFAULT_USER_AGENT, gemini_base_url, gemini_source_path


def get_chat_resume_setting(session, action_token: dict, conversation_id: str, auth_user: str = "", language: str = "en") -> dict:
    """
    Calls batchexecute (rpcids=hNvQHb) to fetch the latest turn's (c_id, r_id, rc_id)
    for an existing Gemini Web conversation so it can be continued.
    Accepts conversation_id with or without the 'c_' prefix.
    """
    conv_id = conversation_id.strip()
    if not conv_id.startswith("c_"):
        conv_id = f"c_{conv_id}"
    bare_id = conv_id[2:]

    url = f"{gemini_base_url(auth_user)}/_/BardChatUi/data/batchexecute"
    params = {
        "rpcids": "hNvQHb",
        "source-path": f"{gemini_source_path(auth_user)}/{bare_id}",
        "hl": language,
        "_reqid": str(random.randint(10000, 99999)),
        "rt": "c",
    }
    if action_token.get("bl"):
        params["bl"] = action_token["bl"]
    if action_token.get("f_sid"):
        params["f.sid"] = action_token["f_sid"]

    inner_req = json.dumps([conv_id, 10, None, 1, [1], [4], None, 1], separators=(",", ":"))
    f_req = json.dumps([[["hNvQHb", inner_req, None, "generic"]]], separators=(",", ":"))

    headers = {
        "Content-Type": "application/x-www-form-urlencoded;charset=utf-8",
        "Origin": "https://gemini.google.com",
        "Referer": "https://gemini.google.com/",
        "User-Agent": DEFAULT_USER_AGENT,
        "X-Same-Domain": "1",
    }
    data = {
        "at": action_token["at"],
        "f.req": f_req,
    }

    response = session.post(url, params=params, data=data, headers=headers, timeout=30)
    response.raise_for_status()
    return parse_response_ids(response.text)


def parse_response_ids(raw_payload: str) -> dict:
    cleaned = raw_payload.strip()
    if cleaned.startswith(")]}'"):
        cleaned = cleaned[4:].strip()
    cleaned = re.sub(r"^\d+\s*", "", cleaned)
    json_chunks = re.split(r"\n\d+\n", cleaned)

    c_id = None
    r_id = None
    rc_id = None

    for chunk in json_chunks:
        chunk = chunk.strip()
        if not chunk.startswith("["):
            continue
        try:
            outer = json.loads(chunk)
        except json.JSONDecodeError:
            continue

        for item in outer if isinstance(outer, list) else []:
            if not (isinstance(item, list) and len(item) >= 3 and item[0] == "wrb.fr" and item[2]):
                continue
            try:
                inner_data = json.loads(item[2])
            except (json.JSONDecodeError, TypeError):
                continue

            if not (isinstance(inner_data, list) and inner_data and isinstance(inner_data[0], list)):
                continue

            turns = inner_data[0]
            if not turns or not isinstance(turns[0], list):
                continue

            current_turn = turns[0]
            if current_turn and isinstance(current_turn[0], list):
                header_pair = current_turn[0]
                if len(header_pair) > 0 and isinstance(header_pair[0], str) and header_pair[0].startswith("c_"):
                    c_id = header_pair[0]
                if len(header_pair) > 1 and isinstance(header_pair[1], str) and header_pair[1].startswith("r_"):
                    r_id = header_pair[1]

            if len(current_turn) > 3 and isinstance(current_turn[3], list) and current_turn[3]:
                level1 = current_turn[3][0]
                if isinstance(level1, list) and level1 and isinstance(level1[0], list) and level1[0]:
                    rc_candidate = level1[0][0]
                    if isinstance(rc_candidate, str) and rc_candidate.startswith("rc_"):
                        rc_id = rc_candidate

    return {"c_id": c_id or "", "r_id": r_id or "", "rc_id": rc_id or ""}
