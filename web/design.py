"""Помощник по оформлению: аудит своего канала и макет канала под нишу.

Оба режима работают по одному принципу: сначала цифры и картинки из базы, потом модель,
потом кэш по хешу входа. Модель не видит ничего, кроме переданного.
"""
import base64
import hashlib
import json
import statistics
import urllib.request

from collector import innertube as yt
from db import store
from llm import client as llm

AUDIT_SYSTEM = """Ты специалист по оформлению YouTube-каналов. Тебе дают данные канала:
название, описание, ключевые слова, аватар, заголовки сильных и слабых роликов с просмотрами.

Задача: аудит оформления. Что мешает зрителю понять, о чём канал, и что мешает находить его в поиске.

Правила:
1. Опирайся только на переданные тексты и картинки. Не придумывай факты о канале.
2. Каждый вывод подкрепляй цитатой из описания, названием канала или конкретным роликом.
3. Предлагай готовые формулировки, а не советы «добавьте ключевые слова».
4. По-русски, коротко, без общих слов.

Ответ строго JSON:
{
  "verdict": "2-3 предложения: что канал сообщает о себе сейчас и что с этим не так",
  "name": {"problems": "что не так с названием", "ideas": ["3 варианта названия"]},
  "description": {"problems": "что не так с описанием", "ideas": ["3 готовых варианта описания, 2-3 предложения каждый"]},
  "avatar": "что видно на аватарке и что поменять",
  "keywords": ["какие ключевые слова добавить"],
  "priorities": ["3 первых действия по порядку"],
  "limits": "чего не хватает для точного вывода"
}"""

NICHE_SYSTEM = """Ты специалист по запуску YouTube-каналов под конкретную нишу.
Тебе дают нишу и живую выдачу: ролики, которые реально собирают просмотры, с названиями каналов.

Задача: собрать макет канала под эту нишу — как назвать, как описать, что на баннере, какие плейлисты, как оформлять обложки.

Правила:
1. Опирайся на реальные названия и заголовки из выдачи. Не придумывай ниш, которых нет в данных.
2. В каждом пункте показывай, на что опираешься: конкретный канал или ролик.
3. Готовые формулировки, а не советы.
4. По-русски, коротко.

Ответ строго JSON:
{
  "verdict": "2-3 предложения: что за ниша и что в ней работает по выдаче",
  "name_ideas": ["5 вариантов названия канала под нишу"],
  "description_ideas": ["3 варианта описания канала, 2-3 предложения"],
  "banner": "что изобразить на баннере и какой текст",
  "playlists": ["5 плейлистов: название и что в них"],
  "thumbnail_rules": ["4 правила обложек, выведенные из сильных роликов выдачи"],
  "audience": "кто смотрит и что ему обещать",
  "limits": "чего не хватает в данных"
}"""


def _img(url, limit_mb=6):
    if not url:
        return None
    req = urllib.request.Request(url.replace("=s900", "=s240").replace("=s800", "=s240"),
                                 headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    if len(data) > limit_mb * 1024 * 1024:
        return None
    return base64.b64encode(data).decode()


def _cached(con, kind, key, payload, call, force, model=None):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    h = hashlib.sha256(raw.encode()).hexdigest()[:16]
    row = con.execute("""SELECT result, created_at, model, tokens FROM analyses
                         WHERE subject_type=? AND subject_id=? AND input_hash=?""",
                      (kind, key, h)).fetchone()
    if row and not force:
        return {"result": json.loads(row["result"]), "created_at": row["created_at"],
                "model": row["model"], "tokens": row["tokens"], "cached": True}
    txt, usage = call()
    result = llm.parse_json(txt)
    ts = store.now()
    con.execute("""INSERT OR REPLACE INTO analyses
                   (subject_type, subject_id, input_hash, model, created_at, tokens, result)
                   VALUES (?,?,?,?,?,?,?)""",
                (kind, key, h, model or llm.MODEL, ts, usage.get("total_tokens"),
                 json.dumps(result, ensure_ascii=False)))
    con.commit()
    return {"result": result, "created_at": ts, "model": model or llm.MODEL,
            "tokens": usage.get("total_tokens"), "cached": False}


def _channel_rows(con, cid, limit=40):
    subs = con.execute("SELECT subs FROM channels WHERE id=?", (cid,)).fetchone()
    subs = subs["subs"] if subs else None
    rows = con.execute("""
        SELECT v.id, v.title, v.duration_s, v.is_short, v.published_at,
               (SELECT s.views FROM snapshots s WHERE s.video_id=v.id
                ORDER BY s.ts DESC LIMIT 1) AS views
        FROM videos v WHERE v.channel_id=? AND v.published_at IS NOT NULL""", (cid,)).fetchall()
    out = []
    for r in rows:
        if not r["views"]:
            continue
        out.append({"id": r["id"], "title": r["title"], "views": r["views"],
                    "minutes": round(r["duration_s"] / 60) if r["duration_s"] else None,
                    "x": round(r["views"] / subs, 2) if subs else None})
    out.sort(key=lambda i: i["x"] or 0, reverse=True)
    return out


def audit(con, cid, force=False, model=None):
    """Аудит оформления канала."""
    videos = _channel_rows(con, cid)
    if len(videos) < 3:
        return {"error": "мало данных: нужно минимум 3 ролика с просмотрами"}
    brand = yt.channel_branding(cid)
    payload = {
        "title": brand.get("title"),
        "description": brand.get("description"),
        "keywords": brand.get("keywords"),
        "videos_best": videos[:5],
        "videos_worst": videos[-5:] if len(videos) > 5 else [],
    }

    def call():
        content: list[dict] = [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]
        img = _img(brand.get("avatar"))
        if img:
            content.append({"type": "text", "text": "Аватар канала:"})
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}})
        for v in videos[:3]:
            thumb = _img(f"https://i.ytimg.com/vi/{v['id']}/mqdefault.jpg")
            if thumb:
                content.append({"type": "text", "text": f"Обложка ролика «{v['title']}»:"})
                content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{thumb}"}})
        return llm.chat([{"role": "system", "content": AUDIT_SYSTEM},
                         {"role": "user", "content": content}], model=model, timeout=240)

    res = _cached(con, "audit", cid, payload, call, force, model)
    if "banner" not in res:
        res["banner_note"] = "баннер YouTube не отдаёт в данных, посмотри его глазами"
    return res


def niche_rows(con, query, limit=12, params=None):
    """Выдача по нише из базы: последний поиск по этому запросу и региону."""
    if params is None:
        row = con.execute("SELECT id FROM searches WHERE query=? ORDER BY id DESC LIMIT 1",
                          (query,)).fetchone()
    else:
        row = con.execute("""SELECT id FROM searches
                             WHERE query=? AND (params=? OR (?='ru:RU' AND params IS NULL))
                             ORDER BY id DESC LIMIT 1""", (query, params, params)).fetchone()
    if not row:
        return []
    out = []
    for r in con.execute("""
            SELECT v.id, v.title, v.channel_id, c.title AS channel, v.duration_s, v.is_short,
                   (SELECT s.views FROM snapshots s WHERE s.video_id=v.id
                    ORDER BY s.ts DESC LIMIT 1) AS views
            FROM search_results sr
            JOIN videos v ON v.id = sr.video_id
            LEFT JOIN channels c ON c.id = v.channel_id
            WHERE sr.search_id=?""", (row["id"],)):
        if r["views"]:
            out.append(dict(r))
    return out


def niche(con, query, force=False, model=None, limit=12, key=None, params=None):
    """Макет канала под нишу."""
    rows = niche_rows(con, query, limit, params=params)
    if len(rows) < 5:
        return {"error": "мало данных по этому запросу: сначала собери выдачу в поиске"}
    rows.sort(key=lambda r: r["views"], reverse=True)
    top = rows[:limit]
    views = [r["views"] for r in top]
    payload = {
        "niche": query,
        "median_views": int(statistics.median(views)),
        "shorts_share": round(100 * sum(1 for r in top if r["is_short"]) / len(top)),
        "videos": [{"title": r["title"], "channel": r["channel"], "views": r["views"],
                    "minutes": round(r["duration_s"] / 60) if r["duration_s"] else None,
                    "is_short": bool(r["is_short"])} for r in top],
        "channels": sorted({r["channel"] for r in top if r["channel"]}),
    }

    def call():
        return llm.chat([{"role": "system", "content": NICHE_SYSTEM},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                        model=model, timeout=240)

    return _cached(con, "niche", key or query, payload, call, force, model)


def latest(con, kind, key):
    row = con.execute("""SELECT result, created_at, model, tokens FROM analyses
                         WHERE subject_type=? AND subject_id=?
                         ORDER BY created_at DESC LIMIT 1""", (kind, key)).fetchone()
    if not row:
        return None
    return {"result": json.loads(row["result"]), "created_at": row["created_at"],
            "model": row["model"], "tokens": row["tokens"]}
