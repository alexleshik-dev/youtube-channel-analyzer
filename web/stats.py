"""Срез по выборке: какая длина, день недели и формат забирают просмотры.

Никакой модели: только медианы по группам из уже собранных цифр.
"""
import statistics
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")

BUCKETS = [(0, 60, "до 1 мин"), (60, 300, "1-5 мин"), (300, 600, "5-10 мин"),
           (600, 1200, "10-20 мин"), (1200, None, "больше 20 мин")]
DAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
MIN_GROUP = 3          # меньше трёх роликов в группе медиане не верим


def _n(v):
    """Число так же, как в таблицах: 1,2 тыс. Иначе текст и таблица расходятся."""
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f}".replace(".", ",") + " млн"
    if v >= 1000:
        return f"{v / 1000:.0f} тыс" if v % 1000 < 100 else f"{v / 1000:.1f}".replace(".", ",") + " тыс"
    return str(v)


def _median(vals):
    return int(statistics.median(vals)) if vals else None


def _median_ratio(vals):
    """Кратность округляем до сотых: int превращал 0,14 в 0 и группа выглядела пустой."""
    return round(statistics.median(vals), 2) if vals else None


def _group(rows):
    views = [r["views"] for r in rows if r.get("views")]
    ratios = [r["ratio"] for r in rows if r.get("ratio")]
    return {"n": len(rows), "median_views": _median(views), "median_ratio": _median_ratio(ratios)}


def by_duration(rows):
    out = []
    for lo, hi, label in BUCKETS:
        part = [r for r in rows if r.get("duration_s") is not None
                and r["duration_s"] >= lo and (hi is None or r["duration_s"] < hi)]
        out.append({"label": label, **(_group(part))})
    return out


def by_weekday(rows):
    out = []
    for i, name in enumerate(DAYS):
        part = []
        for r in rows:
            d = r.get("published_at")
            if not d:
                continue
            try:
                dt = datetime.fromisoformat(d.replace("Z", "+00:00")).astimezone(MSK)
            except ValueError:
                continue
            if dt.weekday() == i:
                part.append(r)
        out.append({"label": name, **(_group(part))})
    return out


def by_format(rows):
    shorts = [r for r in rows if r.get("is_short")]
    videos = [r for r in rows if not r.get("is_short")]
    return [{"label": "shorts", **(_group(shorts))}, {"label": "обычные", **(_group(videos))}]


def leaders(rows, n=5):
    have_ratio = any(r.get("ratio") for r in rows)
    key = (lambda r: r.get("ratio") or 0) if have_ratio else (lambda r: r.get("views") or 0)
    return sorted(rows, key=key, reverse=True)[:n]


def summary(duration, weekday, fmt, total):
    """Что видно по цифрам, одной фразой на каждый срез."""
    out = []
    def best(groups):
        ok = [g for g in groups if g["n"] >= MIN_GROUP and g["median_views"]]
        return max(ok, key=lambda g: g["median_views"]) if ok else None

    d = best(duration)
    if d:
        weak = [g for g in duration if g["n"] >= MIN_GROUP and g["median_views"] and g["label"] != d["label"]]
        tail = ""
        if weak:
            w = min(weak, key=lambda g: g["median_views"])
            tail = f" Хуже всех «{w['label']}»: медиана {_n(w['median_views'])} просмотров."
        out.append(f"Лучше всего заходит «{d['label']}»: медиана {_n(d['median_views'])} просмотров на {d['n']} роликах." + tail)
    else:
        out.append("По длине выводов нет: в группах меньше трёх роликов.")

    w = best(weekday)
    if w:
        out.append(f"Самый сильный день недели — {w['label']}: медиана {_n(w['median_views'])}.")
    elif any(g["n"] for g in weekday):
        out.append("По дням недели данных мало: в каждом дне меньше трёх роликов с точной датой.")

    s = next((g for g in fmt if g["label"] == "shorts"), None)
    v = next((g for g in fmt if g["label"] == "обычные"), None)
    if s and v and s["n"] and v["n"] and s["median_views"] and v["median_views"]:
        win = "shorts" if s["median_views"] > v["median_views"] else "обычные ролики"
        share = round(100 * s["n"] / total) if total else 0
        out.append(f"Shorts занимают {share}% выборки, и лучше себя чувствуют {win}.")
    return out
