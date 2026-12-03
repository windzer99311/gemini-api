import json
import random
import re
import uuid

from action_token import DEFAULT_USER_AGENT, gemini_base_url, gemini_source_path


def get_models(session, action_token: dict, auth_user: str = "", language: str = "en") -> list[dict]:
    """
    Calls batchexecute (rpcids=otAQ7b) using dynamic bl and f.sid from WIZ_global_data
    and returns each model's full routing info (model_id, name, capacity, capacity_field, model_number).
    """
    url = f"{gemini_base_url(auth_user)}/_/BardChatUi/data/batchexecute"

    batch_header = [None] * 17
    batch_header[0] = 1
    batch_header[8] = [4, 5, 6, 8]
    batch_header[16] = str(uuid.uuid4())

    headers = {
        "Content-Type": "application/x-www-form-urlencoded;charset=utf-8",
        "Origin": "https://gemini.google.com",
        "Referer": "https://gemini.google.com/",
        "User-Agent": DEFAULT_USER_AGENT,
        "X-Same-Domain": "1",
        "x-goog-ext-525001261-jspb": json.dumps(batch_header, separators=(",", ":")),
        "x-goog-ext-73010989-jspb": "[0]",
    }

    params = {
        "rpcids": "otAQ7b",
        "source-path": gemini_source_path(auth_user),
        "hl": language,
        "_reqid": str(random.randint(10000, 99999)),
        "rt": "c",
    }
    if action_token.get("bl"):
        params["bl"] = action_token["bl"]
    if action_token.get("f_sid"):
        params["f.sid"] = action_token["f_sid"]

    data = {
        "at": action_token["at"],
        "f.req": '[[["otAQ7b","[]",null,"generic"]]]',
    }

    response = session.post(url, params=params, data=data, headers=headers, timeout=30)
    response.raise_for_status()
    return parse_models_response(response.text)


def _compute_capacity(tiers, capabilities) -> tuple[int, int]:
    tiers_set = {x for x in (tiers or []) if isinstance(x, int)}
    caps_set = {x for x in (capabilities or []) if isinstance(x, int)}

    if 21 in tiers_set:
        return 1, 13
    if 22 in tiers_set:
        return 2, 13
    if 115 in caps_set:
        return 4, 12
    if 16 in tiers_set or 106 in caps_set:
        return 3, 12
    if 8 in tiers_set or 19 in caps_set:
        return 2, 12
    return 1, 12


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9.]+", "-", value.strip().lower()).strip("-")


def parse_models_response(raw_text: str) -> list[dict]:
    cleaned = raw_text.strip()
    if cleaned.startswith(")]}'"):
        cleaned = cleaned[4:].strip()

    models = []
    seen_ids = set()

    # Decode JSON chunks (handles length-prefixed batchexecute frames)
    blocks = re.split(r"\n\d+\n", re.sub(r"^\d+\s*", "", cleaned))
    for block in blocks:
        block = block.strip()
        if not block.startswith("["):
            continue
        try:
            outer = json.loads(block)
        except json.JSONDecodeError:
            continue

        for entry in outer if isinstance(outer, list) else []:
            if not (isinstance(entry, list) and len(entry) >= 3 and entry[0] == "wrb.fr" and entry[1] == "otAQ7b"):
                continue
            if not isinstance(entry[2], str):
                continue
            try:
                payload = json.loads(entry[2])
            except json.JSONDecodeError:
                continue

            if not isinstance(payload, list) or len(payload) < 16:
                continue

            capacity, capacity_field = _compute_capacity(
                payload[1] if len(payload) > 1 else None,
                payload[2] if len(payload) > 2 else None,
            )
            raw_models = payload[15] if isinstance(payload[15], list) else []

            for m_entry in raw_models:
                if not isinstance(m_entry, list) or not m_entry:
                    continue
                fields = m_entry[0] if isinstance(m_entry[0], list) else m_entry
                if not fields or not isinstance(fields[0], str) or not fields[0]:
                    continue

                model_id = fields[0]
                if model_id in seen_ids:
                    continue
                seen_ids.add(model_id)

                category = _first_str(fields, [1, 10])
                display = _first_str(fields, [11, 19, 1])
                raw_num = fields[17] if len(fields) > 17 and fields[17] is not None else (fields[9] if len(fields) > 9 else None)
                model_number = raw_num if isinstance(raw_num, int) and raw_num > 0 else 1

                name_src = display or category or model_id
                slug_name = _slug(name_src)
                public_name = slug_name if slug_name.startswith("gemini-") else f"gemini-{slug_name}"

                models.append({
                    "name": public_name,
                    "display_name": display or category or model_id,
                    "category": category,
                    "model_id": model_id,
                    "capacity": capacity,
                    "capacity_field": capacity_field,
                    "model_number": model_number,
                })

    return models


def _first_str(arr: list, indices: list[int]) -> str:
    for idx in indices:
        if idx < len(arr) and isinstance(arr[idx], str) and arr[idx].strip():
            return arr[idx].strip()
    return ""
