"""Клиент LLM. OpenAI-совместимый, ключ берём из окружения Hermes."""
import json
import os
import re
import urllib.request
from pathlib import Path

BASE = os.environ.get("YTQ_LLM_BASE", "https://cheapvibecode.ru/v1")
MODEL = os.environ.get("YTQ_LLM_MODEL", "deepseek-v4.1-flash")
ENV_FILE = Path("/root/.hermes/.env")


def api_key():
    key = os.environ.get("CVC_API_KEY")
    if key:
        return key
    if ENV_FILE.exists():
        m = re.search(r"^CVC_API_KEY=(.+)$", ENV_FILE.read_text(), re.M)
        if m:
            return m.group(1).strip().strip('"').strip("'")
    raise RuntimeError("нет CVC_API_KEY")


def chat(messages, model=None, timeout=180, json_mode=True):
    """Возвращает (текст, usage). Бросает исключение на любую ошибку транспорта."""
    body = {"model": model or MODEL, "messages": messages, "temperature": 0.4}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(
        BASE.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + api_key()})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read())
    msg = data["choices"][0]["message"]["content"]
    return msg, data.get("usage", {})


def parse_json(text):
    """Модель иногда оборачивает JSON в ```. Вытаскиваем объект."""
    text = (text or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        return json.loads(m.group(0))
    raise ValueError("ответ не JSON")


if __name__ == "__main__":
    txt, usage = chat([{"role": "user",
                        "content": 'Верни JSON {"ok": true, "число": 42} и больше ничего'}])
    d = parse_json(txt)
    assert d.get("ok") is True
    print(f"ok: модель ответила, токенов {usage.get('total_tokens')}")
