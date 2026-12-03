"""ИИ-разбор канала: данные -> модель -> структурированный вывод.

Правило: модель видит только цифры из базы и обязана ссылаться на них.
Результат кэшируется по хешу входа, повторный разбор не тратит токены.
"""
import hashlib
import json
import statistics
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from db import store
from llm import client as llm

MSK = ZoneInfo("Europe/Moscow")

SYSTEM = """Ты аналитик YouTube-каналов. На вход приходит JSON с метриками канала и его роликов.

Задача: найти в данных закономерности и дать автору конкретные рекомендации, что снимать дальше.

Жёсткие правила:
1. Опирайся только на переданные цифры. Ничего не придумывай и не оценивай на глаз.
2. В каждом пункте указывай конкретный ролик (по названию) или конкретное число.
3. Если данных мало для вывода, напиши это в поле limits, а не заполняй пункты догадками.
4. Поле views_per_sub — во сколько раз просмотров больше, чем подписчиков у канала (1.0 = ровно на свою аудиторию). В тексте называй его «просмотры к подписчикам», английские имена полей не используй. Само число пиши со знаком умножения и одним знаком после запятой: 39,4× а не 39,42. Если чисел несколько, перечисляй через точку с запятой, чтобы запятые в дробях не путались со списком. Числа больше тысячи пиши с пробелом между разрядами: 406 000, а не 406000., насколько ролик выстрелил относительно размера канала. Это главный сигнал.
5. Пиши по-русски, коротко, без воды и без общих слов вроде «качественный контент».

Ответ строго JSON:
{
  "verdict": "2-3 предложения о канале по цифрам",
  "what_works": [{"pattern": "что именно работает", "proof": "ролик и числа"}],
  "what_fails": [{"pattern": "что не работает", "proof": "ролик и числа"}],
  "ideas": [{"title": "тема ролика", "why": "почему сработает", "proof": "на что опираемся в данных"}],
  "titles": ["5 вариантов заголовка под первую идею"],
  "limits": "чего не хватает в данных для более точных выводов"
}"""


def _fmt(n):
    return int(n) if n is not None else None


def channel_payload(con, cid):
    """Компактный срез канала для модели. Только то, что нужно для выводов."""
    ch = con.execute("SELECT title, subs, total_views, created_at FROM channels WHERE id=?",
                     (cid,)).fetchone()
    rows = [dict(r) for r in con.execute("""
        SELECT v.id, v.title, v.duration_s, v.is_short, v.published_at,
               (SELECT s.views FROM snapshots s WHERE s.video_id=v.id
                ORDER BY s.ts DESC LIMIT 1) AS views
        FROM videos v WHERE v.channel_id=? AND v.published_at IS NOT NULL
        ORDER BY v.published_at DESC LIMIT 40""", (cid,))]
    subs = ch["subs"] if ch else None
    vids = []
    for r in rows:
        if not r["views"]:
            continue
        hour = None
        try:
            hour = (datetime.strptime(r["published_at"], "%Y-%m-%dT%H:%M:%SZ")
                    .replace(tzinfo=timezone.utc).astimezone(
                        MSK).hour)
        except ValueError:
            pass
        vids.append({
            "title": r["title"],
            "views": _fmt(r["views"]),
            "views_per_sub": round(r["views"] / subs, 2) if subs else None,
            "minutes": round(r["duration_s"] / 60) if r["duration_s"] else None,
            "is_short": bool(r["is_short"]),
            "date": r["published_at"][:10],
            "hour_msk": hour,
        })
    if not vids:
        return None
    views = [v["views"] for v in vids]
    ratios = [v["views_per_sub"] for v in vids if v["views_per_sub"]]
    return {
        "channel": ch["title"] if ch else cid,
        "subs": subs,
        "total_views": ch["total_views"] if ch else None,
        "videos_analyzed": len(vids),
        "median_views": int(statistics.median(views)),
        "median_views_per_sub": round(statistics.median(ratios), 2) if ratios else None,
        "views_per_sub_meaning": "во сколько раз просмотров больше, чем подписчиков; 1.0 = на свою аудиторию",
        "videos": vids,
    }


def analyze_channel(con, cid, force=False, model=None):
    """Возвращает dict с разбором. Кэш по хешу данных, модель зовём только при изменении."""
    payload = channel_payload(con, cid)
    if not payload:
        return {"error": "недостаточно данных: нужны ролики с точными датами и просмотрами"}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    h = hashlib.sha256(raw.encode()).hexdigest()[:16]
    row = con.execute("""SELECT result, created_at, model FROM analyses
                         WHERE subject_type='channel' AND subject_id=? AND input_hash=?""",
                      (cid, h)).fetchone()
    if row and not force:
        return {"result": json.loads(row["result"]), "created_at": row["created_at"],
                "model": row["model"], "cached": True, "hash": h}

    txt, usage = llm.chat([
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ], model=model)
    result = llm.parse_json(txt)
    ts = store.now()
    con.execute("""INSERT OR REPLACE INTO analyses
                   (subject_type, subject_id, input_hash, model, created_at, tokens, result)
                   VALUES ('channel', ?, ?, ?, ?, ?, ?)""",
                (cid, h, model or llm.MODEL, ts, usage.get("total_tokens"), 
                 json.dumps(result, ensure_ascii=False)))
    con.commit()
    return {"result": result, "created_at": ts, "model": model or llm.MODEL,
            "cached": False, "hash": h, "tokens": usage.get("total_tokens")}


def latest(con, cid):
    """Последний сохранённый разбор канала (модель не зовём)."""
    row = con.execute("""SELECT result, created_at, model, tokens FROM analyses
                         WHERE subject_type='channel' AND subject_id=?
                         ORDER BY created_at DESC LIMIT 1""", (cid,)).fetchone()
    if not row:
        return None
    return {"result": json.loads(row["result"]), "created_at": row["created_at"],
            "model": row["model"], "tokens": row["tokens"]}


if __name__ == "__main__":
    con = store.init()
    res = analyze_channel(con, "UCDzGdB9TTgFm8jRXn1tBdoA")
    r = res["result"] if isinstance(res.get("result"), dict) else {}
    print("модель:", res.get("model"), "| из кэша:", res.get("cached"), "| токенов:", res.get("tokens"))
    print("вердикт:", r.get("verdict"))
    for k in ("what_works", "what_fails", "ideas"):
        print(f"\n{k}:")
        for item in (r.get(k) or [])[:3]:
            print("  -", item)
    print("\nзаголовки:", (r.get("titles") or [])[:5])
    print("\nограничения:", r.get("limits"))
