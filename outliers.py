"""Модуль аутлаеров YTQ: расчёт аутлаеров, добор транскриптов, разбор структур.

Спецификация: «Техническая_спецификация_чанковый_рендер_и_модуль_аутлаеров_YTQ.md» (28.11.2026),
приведена к реальной схеме ytq.sqlite (snapshots.ts, channels.subs, videos.id).
Запуск: python3 /root/ytq/outliers.py [--no-transcripts] [--no-structures] [--limit 30]
"""
import json
import sqlite3
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List

sys.path.insert(0, "/root/ytq")

DB_PATH = "/root/ytq/db/ytq.sqlite"
REPORT = "/root/ytq/work/outliers_report.md"

# ---------------- 1. Аутлаеры ----------------

def get_outliers(
    min_outlier_score: float = 3.0,
    min_vph: float = 30.0,
    min_vph_to_subs: float = 0.01,
    max_subs_small_channel: int = 50_000,
    limit: int = 30,
    rank_fallback_min: int = 5,
    rank_fallback_days: int = 90,
) -> List[Dict]:
    """Outlier Score = views / медиана последних 15 видео канала; запасной критерий
    VPH/подписчики для каналов до 50k сабов. Шортсы исключены.

    Ранговый фоллбэк (финальный аудит, решение 3): если по жёсткому порогу нашлось
    меньше rank_fallback_min видео, добираем топ ниши по views/channel_median за
    последние rank_fallback_days дней — база структур не остаётся пустой."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    # Последние 2 снапшота каждого видео -> реальный VPH по фактическому интервалу
    cur.execute("""
        WITH ranked AS (
            SELECT video_id, views, ts,
                   ROW_NUMBER() OVER (PARTITION BY video_id ORDER BY ts DESC) AS rn
            FROM snapshots
        )
        SELECT v.id AS video_id, v.channel_id, v.title, v.published_at, v.is_short,
               c.subs, c.title AS channel_title,
               s1.views AS views_now, s1.ts AS time_now,
               s2.views AS views_prev, s2.ts AS time_prev
        FROM videos v
        JOIN channels c ON c.id = v.channel_id
        JOIN ranked s1 ON s1.video_id = v.id AND s1.rn = 1
        JOIN ranked s2 ON s2.video_id = v.id AND s2.rn = 2
        WHERE v.is_short = 0 AND s1.views > s2.views
    """)
    rows = cur.fetchall()

    # Медиана просмотров по последним 15 видео канала (макс. снапшот = итоговые просмотры)
    cur.execute("""
        SELECT channel_id, views FROM (
            SELECT v.channel_id, MAX(s.views) AS views,
                   ROW_NUMBER() OVER (PARTITION BY v.channel_id ORDER BY v.published_at DESC) AS rn
            FROM videos v JOIN snapshots s ON s.video_id = v.id
            WHERE v.is_short = 0
            GROUP BY v.id
        ) WHERE rn <= 15
    """)
    grouped: Dict[str, List[int]] = {}
    for ch_id, vw in cur.fetchall():
        grouped.setdefault(ch_id, []).append(vw)
    channel_medians = {
        ch: max(statistics.median(vw_list), 100.0)
        for ch, vw_list in grouped.items() if len(vw_list) >= 3
    }

    now = datetime.now(timezone.utc)
    results = []
    for r in rows:
        ch_id = r["channel_id"]
        if ch_id not in channel_medians:
            continue
        t_now = datetime.fromisoformat(r["time_now"].replace("Z", "+00:00"))
        t_prev = datetime.fromisoformat(r["time_prev"].replace("Z", "+00:00"))
        hours = (t_now - t_prev).total_seconds() / 3600.0
        if hours < 0.5:  # шумные микро-интервалы
            continue
        vph = (r["views_now"] - r["views_prev"]) / hours
        if vph < min_vph:
            continue
        outlier_score = r["views_now"] / channel_medians[ch_id]
        subs = max(r["subs"] or 0, 1000)  # у 45 каналов subs NULL
        vph_to_subs = vph / subs
        is_outlier = outlier_score >= min_outlier_score or (
            subs <= max_subs_small_channel and vph_to_subs >= min_vph_to_subs
        )
        if not is_outlier:
            continue
        pub_raw = r["published_at"]
        if pub_raw:
            pub = datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
            age_days = (now - pub).days
        else:
            age_days = 10_000  # неизвестная дата: не hype
        bucket = "hype" if age_days <= 14 else ("evergreen" if age_days >= 30 else "mid")
        results.append({
            "video_id": r["video_id"], "channel_id": ch_id,
            "channel_title": r["channel_title"], "title": r["title"],
            "views": r["views_now"], "vph": round(vph, 1),
            "outlier_score": round(outlier_score, 2),
            "vph_to_subs": round(vph_to_subs, 4),
            "subs": r["subs"], "age_days": age_days, "bucket": bucket,
        })
    conn.close()
    results.sort(key=lambda x: (x["outlier_score"], x["vph"]), reverse=True)
    results = results[:limit]

    # Ранговый фоллбэк: жёсткий порог дал слишком мало — добираем топ по
    # views/channel_median за последние N дней без порогов VPH
    if len(results) < rank_fallback_min:
        cutoff = (now - timedelta(days=rank_fallback_days)).isoformat()
        cur = sqlite3.connect(DB_PATH)
        cur.row_factory = sqlite3.Row
        fresh = cur.execute("""
            SELECT v.id AS video_id, v.channel_id, v.title, v.published_at,
                   c.subs, c.title AS channel_title, MAX(s.views) AS views
            FROM videos v
            JOIN channels c ON c.id = v.channel_id
            JOIN snapshots s ON s.video_id = v.id
            WHERE v.is_short = 0 AND v.published_at >= ?
            GROUP BY v.id
            ORDER BY v.published_at DESC LIMIT 300
        """, (cutoff,)).fetchall()
        cur.close()
        have = {r["video_id"] for r in results}
        ranked = []
        for r in fresh:
            if r["video_id"] in have or r["channel_id"] not in channel_medians:
                continue
            score = r["views"] / channel_medians[r["channel_id"]]
            ranked.append(dict(r, outlier_score=round(score, 2), rank_fallback=1))
        ranked.sort(key=lambda x: x["outlier_score"], reverse=True)
        results += ranked[:rank_fallback_min - len(results)]

    return results


# ---------------- 2. Добор транскриптов ----------------

def fetch_missing_transcripts(outliers: List[Dict], proxy_url: str | None = None):
    """Субтитры только для аутлаеров, которых ещё нет в transcripts.
    Основной путь: innertube.transcript (yt-dlp, обходит IpBlocked датацентровых IP).
    youtube-transcript-api оставлен как запасной (для прокси-режима на масштабе)."""
    from collector import innertube as yt

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    existing = {r[0] for r in cur.execute("SELECT video_id FROM transcripts")}
    to_fetch = [o["video_id"] for o in outliers if o["video_id"] not in existing]
    if not to_fetch:
        conn.close()
        print("транскрипты: все аутлаеры уже в базе")
        return

    ok = fail = 0
    for vid in to_fetch:
        try:
            res = yt.transcript(vid, lang="en")
            if not res["text"]:
                res = yt.transcript(vid, lang="ru")
            if not res["text"]:
                raise RuntimeError("нет ни ручных, ни авто-субтитров")
            cur.execute(
                "INSERT OR REPLACE INTO transcripts (video_id, lang, auto, fetched_at, segments, text) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (vid, res["lang"], 1 if res["auto"] else 0,
                 datetime.now(timezone.utc).isoformat(),
                 json.dumps(res["segments"], ensure_ascii=False), res["text"]),
            )
            conn.commit()
            ok += 1
            print(f"[ok] {vid}: {res['lang']}{' (auto)' if res['auto'] else ''}, {len(res['text'])} симв.")
            time.sleep(45)  # timedtext жестко лимитирует датацентровые IP, 11 подряд за полминуты = 429
        except Exception as e:
            fail += 1
            print(f"[skip] {vid}: {type(e).__name__}: {str(e)[:90]}")
    conn.close()
    print(f"транскрипты: скачано {ok}, пропущено {fail}")


# ---------------- 3. Разбор структур через LLM ----------------

def analyze_structures(limit_new: int = 10):
    """GLM/DeepSeek разбирает новые транскрипты аутлаеров: хук, главы,
    нарративный фреймворк, устройства удержания. Итог в transcript_structure."""
    from llm import client as llm

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS transcript_structure (
            video_id TEXT PRIMARY KEY,
            framework TEXT, hook_summary TEXT, chapters TEXT,
            devices TEXT, model TEXT, analyzed_at TEXT
        )
    """)
    done = {r[0] for r in cur.execute("SELECT video_id FROM transcript_structure")}
    rows = cur.execute(
        "SELECT video_id, text FROM transcripts ORDER BY fetched_at DESC"
    ).fetchall()
    targets = [(r["video_id"], r["text"]) for r in rows if r["video_id"] not in done][:limit_new]
    if not targets:
        conn.close()
        print("структуры: новых транскриптов нет")
        return

    PROMPT = """Ты анализируешь транскрипт YouTube-видео-аутлаера (объяснительный формат, англоязычный).
Верни JSON строго вида:
{"framework": "<один из: investigation|timeline|myth_busting|case_study|comparison|listicle|story>",
 "hook_summary": "<что происходит в первых 30 секундах, каким приёмом удерживают, 1-2 предложения>",
 "chapters": ["<глава 1>", "<глава 2>", "..."],
 "devices": ["<приём удержания 1>", "<приём 2>", "..."]}
Транскрипт:
"""
    ok = 0
    for vid, text in targets:
        try:
            answer, _ = llm.chat(
                [{"role": "user", "content": PROMPT + text[:12000]}], json_mode=True
            )
            parsed = json.loads(answer)
            cur.execute(
                "INSERT OR REPLACE INTO transcript_structure "
                "(video_id, framework, hook_summary, chapters, devices, model, analyzed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (vid, parsed.get("framework"), parsed.get("hook_summary"),
                 json.dumps(parsed.get("chapters", []), ensure_ascii=False),
                 json.dumps(parsed.get("devices", []), ensure_ascii=False),
                 llm.MODEL, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
            ok += 1
        except Exception as e:
            print(f"[struct-skip] {vid}: {type(e).__name__}: {str(e)[:90]}")
    conn.close()
    print(f"структуры: разобрано {ok}/{len(targets)}")


# ---------------- Отчёт ----------------

def write_report(outliers: List[Dict]):
    import os
    os.makedirs("/root/ytq/work", exist_ok=True)
    lines = [f"# Аутлаеры YTQ — {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC\n"]
    if not outliers:
        lines.append("Аутлаеров при текущих порогах не найдено (пороги: score>=3, vph>=30/ч).\n")
    for o in outliers:
        lines.append(
            f"- **{o['title'][:70]}** ({o['channel_title']}, {o['subs'] or '?'} сабов)\n"
            f"  score={o['outlier_score']}, vph={o['vph']}/ч, vph/subs={o['vph_to_subs']}, "
            f"возраст={o['age_days']}д, бакет={o['bucket']}, "
            f"https://youtu.be/{o['video_id']}"
        )
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"отчёт: {REPORT}")


def main():
    args = sys.argv[1:]
    limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 30
    outliers = get_outliers(limit=limit)
    print(f"аутлаеров: {len(outliers)}")
    for o in outliers[:10]:
        print(f"  [{o['bucket']:>9}] score={o['outlier_score']:<6} vph={o['vph']:<8} "
              f"{o['title'][:55]} ({o['channel_title'][:25]})")
    if "--no-transcripts" not in args:
        fetch_missing_transcripts(outliers)
    if "--no-structures" not in args:
        analyze_structures()
    write_report(outliers)


if __name__ == "__main__":
    main()
