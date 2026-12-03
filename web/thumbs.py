"""Разбор обложек: модель смотрит картинки вместе с цифрами.

Берём самые сильные и самые слабые ролики канала (по просмотрам к подписчикам),
отдаём обложки парами «подпись + картинка» и просим найти разницу.
"""
import base64
import hashlib
import json
import urllib.request

from db import store
from llm import client as llm

THUMB = "https://i.ytimg.com/vi/{}/hqdefault.jpg"
PAIRS = 5          # по столько сильных и слабых роликов
PROMPT_V = "v2"    # меняем, когда меняются правила промпта: сбрасывает кэш
MIN_VIEWS = 500    # ниже этого шум, случайные просмотры

SYSTEM = """Ты специалист по обложкам YouTube. Тебе показывают обложки роликов одного канала.
Под каждой подписью: название, просмотры и во сколько раз ролик обогнал канал по просмотрам.

Задача: понять, что общего у сильных обложек, что отличает слабые, и что конкретно исправить.

Правила:
1. Опирайся только на то, что видно на картинке и написано в подписи. Не выдумывай деталей.
2. Ссылайся на конкретный ролик из списка, а не на «некоторые видео».
3. Говори про то, что можно изменить: размер и читаемость текста, лицо и эмоция, контраст, фон, количество объектов, цвет.
4. Если сильные и слабые обложки ничем не отличаются, так и напиши в поле limits.
5. По-русски, коротко, без общих слов вроде «привлекательный дизайн».

Ответ строго JSON:
{
  "hits": [{"pattern": "что общего у сильных", "proof": "ролик и цифры"}],
  "flops": [{"pattern": "что отличает слабые", "proof": "ролик и цифры"}],
  "fixes": [{"video": "название ролика", "what": "что поменять в его обложке"}],
  "text_rules": ["правило про текст на обложке, проверенное на этих данных"],
  "next_three": ["идея обложки под 3 будущих ролика"],
  "limits": "чего не хватает, чтобы вывод был точнее"
}"""


def pick(con, cid, pairs=PAIRS):
    """Сильные и слабые ролики канала по просмотрам к подписчикам."""
    subs = con.execute("SELECT subs FROM channels WHERE id=?", (cid,)).fetchone()
    subs = subs["subs"] if subs else None
    rows = con.execute("""
        SELECT v.id, v.title,
               (SELECT s.views FROM snapshots s WHERE s.video_id=v.id
                ORDER BY s.ts DESC LIMIT 1) AS views
        FROM videos v WHERE v.channel_id=? AND v.published_at IS NOT NULL""", (cid,)).fetchall()
    items = []
    for r in rows:
        if not r["views"] or r["views"] < MIN_VIEWS:
            continue
        items.append({"id": r["id"], "title": r["title"], "views": r["views"],
                      "x": (r["views"] / subs) if subs else None})
    if len(items) < 4:
        return [], []
    items.sort(key=lambda i: i["x"] or 0, reverse=True)
    return items[:pairs], list(reversed(items[-pairs:]))  # слабые: худший первым


def _image(vid):
    with urllib.request.urlopen(THUMB.format(vid), timeout=30) as r:
        return base64.b64encode(r.read()).decode()


def _caption(item, mark):
    x = f", обогнал канал в {item['x']:.1f} раза" if item["x"] else ""
    return f"{mark} «{item['title']}» — {item['views']} просмотров{x}"


def analyze(con, cid, force=False, model=None, pairs=PAIRS):
    good, bad = pick(con, cid, pairs)
    if not good or not bad:
        return {"error": "мало данных: нужно минимум 4 ролика с просмотрами"}
    h = hashlib.sha256(json.dumps([[i["id"], i["views"]] for i in good + bad]).encode()).hexdigest()[:16]
    row = con.execute("""SELECT result, created_at, model, tokens FROM analyses
                         WHERE subject_type='thumbs' AND subject_id=? AND input_hash=?""",
                      (cid, h)).fetchone()
    if row and not force:
        return {"result": json.loads(row["result"]), "created_at": row["created_at"],
                "model": row["model"], "tokens": row["tokens"], "cached": True}

    content: list[dict] = [{"type": "text", "text": "Сильные обложки канала:"}]
    for item in good:
        content.append({"type": "text", "text": _caption(item, "СИЛЬНАЯ")})
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{_image(item['id'])}"}})
    content.append({"type": "text", "text": "Слабые обложки того же канала:"})
    for item in bad:
        content.append({"type": "text", "text": _caption(item, "СЛАБАЯ")})
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{_image(item['id'])}"}})

    txt, usage = llm.chat([{"role": "system", "content": SYSTEM},
                           {"role": "user", "content": content}], model=model, timeout=240)
    result = llm.parse_json(txt)
    ts = store.now()
    con.execute("""INSERT OR REPLACE INTO analyses
                   (subject_type, subject_id, input_hash, model, created_at, tokens, result)
                   VALUES ('thumbs', ?, ?, ?, ?, ?, ?)""",
                (cid, h, model or llm.MODEL, ts, usage.get("total_tokens"),
                 json.dumps(result, ensure_ascii=False)))
    con.commit()
    return {"result": result, "created_at": ts, "model": model or llm.MODEL,
            "tokens": usage.get("total_tokens"), "cached": False}


def latest(con, cid):
    row = con.execute("""SELECT result, created_at, model, tokens FROM analyses
                         WHERE subject_type='thumbs' AND subject_id=?
                         ORDER BY created_at DESC LIMIT 1""", (cid,)).fetchone()
    if not row:
        return None
    return {"result": json.loads(row["result"]), "created_at": row["created_at"],
            "model": row["model"], "tokens": row["tokens"]}


PROMPT_SYSTEM = """Ты пишешь промпты для генерации обложек YouTube в нейросетях (Imagen, GPT Image, Midjourney).
Тебе дают разбор обложек канала и сами обложки его сильных роликов.

Шаг 1. Разбери стиль по картинкам: техника рисования, контур, палитра, из чего состоит кадр, где стоит текст.
Шаг 2. Собери промпт под новую обложку в этом же стиле.

Правила:
1. Стиль, технику, палитру и схему кадра копируй свободно. Обложка должна выглядеть как у этого канала, иначе она выпадает из ленты.
2. Не копируй конкретный сюжет, страну, позу и надпись с чужой обложки: придумай свой кадр под тему ролика.
3. Текст в картинку не вписывай, но оставь полосу под него там, где он стоит у канала.
4. Историческая и военная тематика канала разрешена: лидеры эпохи, карты, стрелки наступления, техника. Без крови, трупов и графичного насилия.
5. Если генератор откажется рисовать реального политика, опиши обобщённую фигуру в форме и с характерным силуэтом эпохи.
6. 16:9 и читаемость в мелком размере: крупные формы, толстый контур, высокий контраст, 2-3 цвета.
7. Промпт на английском, конкретно: стиль, объекты, композиция, свет, цвета.

Ответ строго JSON:
{
  "style": "какой стиль у канала, по-русски, 2-3 предложения",
  "prompt": "готовый английский промпт одним абзацем",
  "negative": "что запретить, по-английски",
  "zones": "где оставить место под текст, по-русски",
  "ru": "то же самое по-русски, 2-3 предложения",
  "why": ["приём из разбора", "как он применён в этом промпте"]
}"""


def prompt(con, cid, topic="", force=False, model=None, pairs=PAIRS):
    """Промпт для новой обложки: приёмы из разбора, сюжет свой, не копия конкурента."""
    base = latest(con, cid)
    if not base:
        return {"error": "no_analysis"}
    good, _ = pick(con, cid, pairs)
    titles = [i["title"] for i in good]
    h = hashlib.sha256((PROMPT_V + base["created_at"] + "|" + topic + "|" + "|".join(titles)).encode()).hexdigest()[:16]
    row = con.execute("""SELECT result, created_at, model, tokens FROM analyses
                         WHERE subject_type='thumb_prompt' AND subject_id=? AND input_hash=?""",
                      (cid, h)).fetchone()
    if row and not force:
        return {"result": json.loads(row["result"]), "created_at": row["created_at"],
                "model": row["model"], "tokens": row["tokens"], "cached": True}

    lines = ["Разбор обложек канала:", json.dumps(base["result"], ensure_ascii=False)]
    if topic:
        lines.append("Тема будущего ролика: " + topic)
    if titles:
        lines.append("Сильные ролики канала: " + "; ".join(titles))
    lines.append("Ниже сами обложки сильных роликов, стиль брать с них.")
    content: list[dict] = [{"type": "text", "text": "\n".join(lines)}]
    for item in good[:3]:
        try:
            content.append({"type": "text", "text": _caption(item, "ОБЛОЖКА")})
            content.append({"type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{_image(item['id'])}"}})
        except Exception:
            continue
    txt, usage = llm.chat([{"role": "system", "content": PROMPT_SYSTEM},
                           {"role": "user", "content": content}],
                          model=model, timeout=180)
    result = llm.parse_json(txt)
    ts = store.now()
    con.execute("""INSERT OR REPLACE INTO analyses
                   (subject_type, subject_id, input_hash, model, created_at, tokens, result)
                   VALUES ('thumb_prompt', ?, ?, ?, ?, ?, ?)""",
                (cid, h, model or llm.MODEL, ts, usage.get("total_tokens"),
                 json.dumps(result, ensure_ascii=False)))
    con.commit()
    return {"result": result, "created_at": ts, "model": model or llm.MODEL,
            "tokens": usage.get("total_tokens"), "cached": False}


def latest_prompt(con, cid):
    row = con.execute("""SELECT result, created_at, model, tokens FROM analyses
                         WHERE subject_type='thumb_prompt' AND subject_id=?
                         ORDER BY created_at DESC LIMIT 1""", (cid,)).fetchone()
    if not row:
        return None
    return {"result": json.loads(row["result"]), "created_at": row["created_at"],
            "model": row["model"], "tokens": row["tokens"]}
