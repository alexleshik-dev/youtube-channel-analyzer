"""Ключевые слова: спрос из подсказок YouTube, конкуренция из живой выдачи.

Официальной статистики запросов у нас нет, поэтому спрос это оценка по подсказкам,
а не число запросов в месяц. В интерфейсе так и подписано.
"""
import re
import statistics
from concurrent.futures import ThreadPoolExecutor

from collector import innertube as yt
from db import store

SEEDS = ("{}", "{} ", "как {}", "{} 2026", "{} для")
STRONG_VIEWS = 100_000     # запасной порог, когда подписчики канала неизвестны
CANDIDATES = 8


def _relevant(seed, phrase):
    """Запрос должен стоять в фразе целым словом: иначе «авто» тянет «автоматически»."""
    seed = seed.strip()
    return bool(seed) and len(phrase) <= 70 and re.search(
        rf"(?<!\w){re.escape(seed)}(?!\w)", phrase, re.I) is not None


def collect(seed):
    """Фразы из подсказок по нескольким заготовкам. Чем выше в подсказке, тем больше спрос."""
    found = {}
    for pattern in SEEDS:
        for pos, phrase in enumerate(yt.suggest(pattern.format(seed))):
            found.setdefault(phrase, []).append(pos)
    ranked = []
    for phrase, positions in found.items():
        if not _relevant(seed, phrase):
            continue
        # первая подсказка весит 10, десятая 1
        raw = sum(max(0, 10 - p) for p in positions)
        ranked.append({"phrase": phrase, "raw": raw, "in_seeds": len(positions)})
    ranked.sort(key=lambda x: x["raw"], reverse=True)
    top = ranked[:CANDIDATES]
    if not top:
        return []
    mx = max(r["raw"] for r in top) or 1
    for r in top:
        r["demand"] = round(100 * r["raw"] / mx)
    return top


def measure(phrase, rows, subs=None):
    """Занятость топа по обычным видео. Shorts не в счёт: другой формат, другая конкуренция.

    Сильный ролик это 100 тыс просмотров и больше. Порог абсолютный намеренно: новому
    каналу такой ролик трудно обойти, чей бы он ни был. Масштаб конкурентов показывает
    отдельная медиана подписчиков, её и читаем вместе с занятостью.
    """
    subs = subs or {}
    with_views = [r for r in rows if r.get("views")]
    longs = [r for r in with_views if not r.get("is_short")]
    pool = longs or with_views          # только Shorts в выдаче тоже бывает
    if not pool:
        return None
    views = [r["views"] for r in pool]
    strong = sum(1 for v in views if v >= STRONG_VIEWS)
    known = [subs[r["channel_id"]] for r in pool if subs.get(r.get("channel_id"))]
    return {"median_views": int(statistics.median(views)),
            "strong": strong, "total": len(views),
            "shorts": len(with_views) - len(longs),
            "subs_median": int(statistics.median(known)) if known else None,
            "competition": round(100 * strong / len(views))}


def score(demand, competition):
    """Балл: спрос минус занятость. 100 значит спрос есть, а топ слабый."""
    return int(round(demand * (1 - competition / 100)))


def verdict(points):
    if points >= 50:
        return "стоит"
    if points >= 25:
        return "тесно"
    return "не лезть"


def run(con, seed, fetch=None, limit=CANDIDATES, subs_fn=None):
    """Полный прогон: подсказки, выдача по каждой фразе, запись в базу."""
    fetch = fetch or (lambda q: yt.search(q, pages=1))
    cands = collect(seed)[:limit]
    # выдача по фразам независима, тянем параллельно: 8 фраз по 2 секунды подряд это 16 секунд ожидания
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(lambda c: _safe(fetch, c["phrase"]), cands))
    # подписчики нужны, чтобы сила ролика считалась относительно канала
    ids = [r.get("channel_id") for rows in results if rows for r in rows]
    subs = subs_fn(con, ids) if subs_fn else {}
    out = []
    for cand, rows in zip(cands, results):
        phrase = cand["phrase"]
        if not rows:
            continue
        m = measure(phrase, rows, subs)
        if not m:
            continue
        pts = score(cand["demand"], m["competition"])
        row = {**cand, **m, "score": pts, "verdict": verdict(pts)}
        out.append(row)
        con.execute("""INSERT INTO keywords(phrase, source, volume_est, competition, score,
                            median_views, strong, total, shorts, subs_median, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(phrase) DO UPDATE SET source=excluded.source,
                           volume_est=excluded.volume_est, competition=excluded.competition,
                           score=excluded.score, median_views=excluded.median_views,
                           strong=excluded.strong, total=excluded.total,
                           shorts=excluded.shorts, subs_median=excluded.subs_median,
                           updated_at=excluded.updated_at""",
                    (phrase, seed, cand["demand"], m["competition"], pts,
                     m["median_views"], m["strong"], m["total"], m["shorts"], m["subs_median"],
                     store.now()))
    con.commit()
    # фразы, выпавшие из нового прогона, в базе не держим: иначе в таблице висит старьё
    if out:
        marks = ",".join("?" * len(out))
        con.execute(f"DELETE FROM keywords WHERE source=? AND phrase NOT IN ({marks})",
                    (seed, *(r["phrase"] for r in out)))
    else:
        con.execute("DELETE FROM keywords WHERE source=?", (seed,))
    con.commit()
    out.sort(key=lambda r: r["score"], reverse=True)
    return out


def _safe(fetch, phrase):
    try:
        return fetch(phrase)
    except Exception:
        return None


def summary(rows):
    """Фраза словами: сколько свободных и сколько занятых."""
    if not rows:
        return ""
    free = [r for r in rows if r["verdict"] == "стоит"]
    tight = [r for r in rows if r["verdict"] == "тесно"]
    top = rows[0]
    parts = [f"Проверили {len(rows)} фраз вокруг запроса."]
    if free:
        parts.append(f"Свободных {len(free)}, лучшая: «{top['phrase']}», балл {top['score']} из 100.")
    else:
        parts.append(f"Ни одна из {len(rows)} фраз не свободна: топ держат сильные ролики. "
                     f"Ближе всех «{top['phrase']}», балл {top['score']} из 100.")
    if tight:
        parts.append(f"Ещё {len(tight)} в тесноте, но зайти можно.")
    parts.append("Оценка относительная: она сравнивает фразы между собой, а не считает запросы.")
    return " ".join(parts)
