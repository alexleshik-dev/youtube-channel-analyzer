"""Слепок канала в один текст: разборы ИИ, промпт и ссылки на обложки.

Кнопка «Скопировать всё» отдаёт этот текст, чтобы целиком передать его нейросети.
"""
import json
import statistics

from . import thumbs

IMG = "https://i.ytimg.com/vi/{}/maxresdefault.jpg"


def _fmt(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return " — ".join(str(v) for v in value.values() if v not in (None, "", []))
    if isinstance(value, list):
        return ", ".join(_fmt(v) for v in value)
    return str(value)


def _section(title, data):
    if not data:
        return []
    out = ["", f"## {title}"]
    if isinstance(data, str):
        out.append(data)
    elif isinstance(data, dict):
        for key, value in data.items():
            if not value:
                continue
            if isinstance(value, list):
                out.append(f"{key}:")
                out += [f"- {_fmt(i)}" for i in value]
            else:
                out.append(f"{key}: {_fmt(value)}")
    else:
        out += [f"- {_fmt(i)}" for i in data]
    return out


def _analysis(con, kind, cid):
    row = con.execute("""SELECT result, model, created_at FROM analyses
                         WHERE subject_type=? AND subject_id=?
                         ORDER BY created_at DESC LIMIT 1""", (kind, cid)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["result"]), row["model"], row["created_at"]
    except json.JSONDecodeError:
        return None


def build(con, cid):
    ch = con.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
    name = (ch["title"] if ch else None) or cid
    videos = con.execute("""SELECT v.title, (SELECT s.views FROM snapshots s WHERE s.video_id=v.id
                            ORDER BY s.ts DESC LIMIT 1) AS views
                            FROM videos v WHERE v.channel_id=?""", (cid,)).fetchall()
    views = [v["views"] for v in videos if v["views"]]
    out = [f"# Обложка для канала: {name}",
           f"Канал: https://www.youtube.com/channel/{cid}",
           f"Подписчиков: {(ch['subs'] if ch else None) or 'неизвестно'}, "
           f"роликов в базе: {len(videos)}, медиана просмотров: "
           f"{int(statistics.median(views)) if views else 'нет данных'}"]

    sections = (("channel", "Разбор канала от ИИ"), ("thumbs", "Разбор обложек от ИИ"),
                ("audit", "Аудит оформления"))
    for kind, title in sections:
        got = _analysis(con, kind, cid)
        if got:
            data, model, ts = got
            out += _section(f"{title} ({model}, {ts[:16].replace('T', ' ')})", data)

    p = thumbs.latest_prompt(con, cid)
    if p:
        r = p["result"]
        prompt = [f"prompt: {r.get('prompt', '')}"]
        for key in ("negative", "zones", "style", "ru"):
            if r.get(key):
                prompt.append(f"{key}: {r[key]}")
        out += _section(f"Готовый промпт ({p['model']}, {p['created_at'][:16].replace('T', ' ')})",
                        "\n".join(prompt))

    good, bad = thumbs.pick(con, cid)
    for title, group in (("Сильные обложки канала", good), ("Слабые обложки канала", bad)):
        if not group:
            continue
        out += ["", f"## {title}"]
        for i, v in enumerate(group, 1):
            x = f" · {v['x']:.1f}× к подписчикам" if v.get("x") else ""
            out.append(f"{i}. «{v['title']}» — {v['views']} просмотров{x} — {IMG.format(v['id'])}")

    top = sorted([v for v in videos if v["views"]], key=lambda v: v["views"], reverse=True)[:8]
    if top:
        out += ["", "## Топ ролики канала"]
        out += [f"- «{v['title']}» — {v['views']}" for v in top]
    return "\n".join(out)
