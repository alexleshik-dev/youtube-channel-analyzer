"""Разбор содержания ролика по субтитрам: хук, обещание, структура, удержание.

Субтитры качаются один раз и лежат в базе, разбор кэшируется по хешу цифр и текста.
"""
import hashlib
import json
import statistics

from collector import innertube as yt
from db import store
from llm import client as llm

SYSTEM = """Ты разбираешь YouTube-ролики по субтитрам. Задача: показать, как ролик устроен, чтобы автор мог снять свой по этой схеме.

Правила:
1. Опирайся только на субтитры. Цитируй дословно короткими кусками.
2. Все приёмы привязывай к таймкодам из субтитров (формат м:сс).
3. Не придумывай кадры и монтаж: субтитры их не показывают. Про картинку говори только если это следует из речи.
4. По-русски, коротко, без общих слов.

Ответ строго JSON:
{
 "hook": {"what": "что происходит в первые 15 секунд, дословно", "why": "почему это держит", "reuse": "как переснять под себя"},
 "promise": {"what": "что обещают зрителю", "at": "на какой секунде обещание прозвучало"},
 "structure": [{"at": "м:сс", "beat": "что происходит", "role": "зацеп/нагнетание/поворот/развязка"}],
 "retention": ["приём удержания с таймкодом"],
 "cta": "что просят сделать и где",
 "weak": ["где провисает, с таймкодом"],
 "outline": ["каркас своего ролика по этой схеме: 6-8 пунктов"]
}"""

MAX_CHARS = 26000      # больше модель не переваривает за раз, хвост отрезаем осознанно
GROUP_WORDS = 45       # размер абзаца в стенограмме


def load_transcript(con, vid, force=False):
    """Субтитры из базы или из YouTube. Пустой ответ значит, что их нет."""
    row = con.execute("SELECT * FROM transcripts WHERE video_id=?", (vid,)).fetchone()
    if row and not force:
        return {"segments": json.loads(row["segments"]), "text": row["text"],
                "lang": row["lang"], "auto": bool(row["auto"]), "fetched_at": row["fetched_at"]}
    got = yt.transcript(vid)
    if not got["segments"]:
        return {"segments": [], "text": "", "lang": None, "auto": None, "fetched_at": None}
    ts = store.now()
    con.execute("""INSERT OR REPLACE INTO transcripts(video_id, lang, auto, fetched_at, segments, text)
                   VALUES (?,?,?,?,?,?)""",
                (vid, got["lang"], int(bool(got["auto"])), ts,
                 json.dumps(got["segments"], ensure_ascii=False), got["text"]))
    con.commit()
    return {**got, "fetched_at": ts}


def paragraphs(segments, words=GROUP_WORDS):
    """Склеиваем реплики в абзацы по ~45 слов, чтобы читать было можно."""
    out, buf, start = [], [], None
    for seg in segments:
        if start is None:
            start = seg["t"]
        buf.append(seg["text"])
        if len(" ".join(buf).split()) >= words:
            out.append({"t": start, "text": " ".join(buf)})
            buf, start = [], None
    if buf:
        out.append({"t": start, "text": " ".join(buf)})
    return out


def _mmss(sec):
    return f"{sec // 60}:{sec % 60:02d}"


def video_meta(con, vid):
    row = con.execute("""
        SELECT v.id, v.title, v.channel_id, v.duration_s, v.published_at, c.title AS channel, c.subs,
               (SELECT s.views FROM snapshots s WHERE s.video_id=v.id
                ORDER BY s.ts DESC LIMIT 1) AS views
        FROM videos v LEFT JOIN channels c ON c.id=v.channel_id WHERE v.id=?""", (vid,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["ratio"] = round(d["views"] / d["subs"], 2) if d["views"] and d["subs"] else None
    return d


def analyze(con, vid, force=False, model=None):
    """Разбор содержания. Субтитры обязательны: без них возвращаем причину."""
    meta = video_meta(con, vid)
    if not meta:
        return {"error": "ролика нет в базе, сначала собери канал или выдачу"}
    tr = load_transcript(con, vid, force=False)
    if not tr["segments"]:
        return {"error": "субтитров нет: ролик без речи или автор их закрыл", "meta": meta}

    text = "\n".join(f"{_mmss(s['t'])} {s['text']}" for s in tr["segments"])
    payload = {"video": meta["id"], "title": meta["title"], "views": meta["views"],
               "subs": meta["subs"], "chars": len(text)}
    h = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
    row = con.execute("""SELECT result, created_at, model, tokens FROM analyses
                         WHERE subject_type='content' AND subject_id=? AND input_hash=?""",
                      (vid, h)).fetchone()
    if row and not force:
        return {"result": json.loads(row["result"]), "created_at": row["created_at"],
                "model": row["model"], "tokens": row["tokens"], "cached": True, "meta": meta}

    cut = text[:MAX_CHARS]
    tail = "" if len(text) <= MAX_CHARS else "\n\n(конец стенограммы отрезан: ролик длиннее лимита)"
    user = (f"Ролик: {meta['title']}\n"
            f"Канал: {meta['channel'] or 'неизвестен'}, {meta['subs'] or '?'} подписчиков, "
            f"у ролика {meta['views'] or '?'} просмотров"
            + (f" (обогнал канал в {meta['ratio']} раза)" if meta["ratio"] else "") + "\n"
            f"Длительность: {round((meta['duration_s'] or 0) / 60)} минут\n\n"
            f"Субтитры с таймкодами:\n{cut}{tail}")
    txt, usage = llm.chat([{"role": "system", "content": SYSTEM},
                           {"role": "user", "content": user}], model=model, timeout=300)
    result = llm.parse_json(txt)
    ts = store.now()
    con.execute("""INSERT OR REPLACE INTO analyses
                   (subject_type, subject_id, input_hash, model, created_at, tokens, result)
                   VALUES ('content', ?, ?, ?, ?, ?, ?)""",
                (vid, h, model or llm.MODEL, ts, usage.get("total_tokens"),
                 json.dumps(result, ensure_ascii=False)))
    con.commit()
    return {"result": result, "created_at": ts, "model": model or llm.MODEL,
            "tokens": usage.get("total_tokens"), "cached": False, "meta": meta}


def latest(con, vid):
    row = con.execute("""SELECT result, created_at, model, tokens FROM analyses
                         WHERE subject_type='content' AND subject_id=?
                         ORDER BY created_at DESC LIMIT 1""", (vid,)).fetchone()
    if not row:
        return None
    return {"result": json.loads(row["result"]), "created_at": row["created_at"],
            "model": row["model"], "tokens": row["tokens"]}
