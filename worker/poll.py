"""Воркер: опрос каналов, снапшоты просмотров, скорость набора, срабатывание сигналов.

Запуск:
    python3 -m worker.poll track <ссылка|@handle|UC...> [мин_просмотров] [окно_мин]
    python3 -m worker.poll run
    python3 -m worker.poll status
"""
import sys
from datetime import datetime, timezone

from collector import innertube as yt
from db import store


def _dt(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s).astimezone(timezone.utc)
    except ValueError:
        return None


def _iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def track(con, value, min_views=None, window_min=60):
    ch = yt.resolve_channel(value)
    if not ch:
        raise SystemExit(f"не нашёл канал: {value}")
    st = yt.channel_stats(ch)
    ts = store.now()
    con.execute("""INSERT INTO channels(id, title, subs, total_views, created_at, fetched_at, tracked)
                   VALUES (?,?,?,?,?,?,1)
                   ON CONFLICT(id) DO UPDATE SET title=excluded.title, subs=excluded.subs,
                       total_views=excluded.total_views, created_at=excluded.created_at,
                       fetched_at=excluded.fetched_at, tracked=1""",
                (ch, st["title"], st["subs"], st["total_views"], st["created_text"], ts))
    if min_views:
        con.execute("""INSERT INTO signal_configs(channel_id, min_views, window_min, created_at)
                       VALUES (?,?,?,?)""", (ch, min_views, window_min, ts))
    con.commit()
    return ch, st


def poll_channel(con, channel_id, title=None):
    """Свежие ролики канала -> база -> снапшоты -> сигналы. Возвращает счётчики."""
    videos = yt.channel_videos(channel_id, pages=1)
    rss = {r["video_id"]: r for r in yt.channel_rss(channel_id)}
    ts = datetime.now(timezone.utc)
    ts_s = _iso(ts)
    new, fired = 0, []

    for v in videos:
        row = con.execute("SELECT published_at FROM videos WHERE id=?",
                          (v["video_id"],)).fetchone()
        pub = _dt(row["published_at"]) if row else None
        duration, pub_str = v["duration_s"], None
        if not pub:
            feed = rss.get(v["video_id"]) or {}
            if feed.get("published_at"):
                pub = _dt(feed["published_at"])
                new += 1
            else:
                try:
                    det = yt.video_details(v["video_id"])
                except Exception:
                    det = {}
                pub = _dt(det.get("published_at"))
                duration = duration or det.get("duration_s")
                new += 1
            if v["views"] is None and feed.get("views") is not None:
                v["views"] = feed["views"]
        pub_str = _iso(pub) if pub else None

        con.execute("""INSERT INTO videos(id, channel_id, title, published_at, published_text,
                            duration_s, is_short, first_seen, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET
                           title=excluded.title,
                           published_at=COALESCE(videos.published_at, excluded.published_at),
                           duration_s=COALESCE(excluded.duration_s, videos.duration_s),
                           is_short=excluded.is_short, updated_at=excluded.updated_at""",
                    (v["video_id"], channel_id, v["title"], pub_str, v["published_text"],
                     duration, int(bool(v["is_short"])), ts_s, ts_s))

        if v["views"] is None:
            continue
        prev = con.execute("""SELECT views, ts FROM snapshots WHERE video_id=?
                              ORDER BY ts DESC LIMIT 1""", (v["video_id"],)).fetchone()
        prev_ts = _dt(prev["ts"]) if prev else None
        age = (ts - prev_ts).total_seconds() if prev_ts else None

        # снапшот не чаще раза в минуту: ручные прогоны не должны засорять историю
        if age is None or age >= 60:
            con.execute("INSERT OR REPLACE INTO snapshots(video_id, ts, views) VALUES (?,?,?)",
                        (v["video_id"], ts_s, v["views"]))

        hours = ((ts - pub).total_seconds() / 3600) if pub else None
        vph_now = None
        if age and age >= 300 and prev["views"] is not None:
            vph_now = round((v["views"] - prev["views"]) / (age / 3600))

        for cfg in con.execute("""SELECT id, min_views, window_min FROM signal_configs
                                  WHERE channel_id=? AND active=1""", (channel_id,)):
            if not (pub and hours is not None and hours * 60 <= cfg["window_min"]):
                continue
            if v["views"] >= cfg["min_views"]:
                cur = con.execute("""INSERT OR IGNORE INTO signals_fired
                        (config_id, video_id, fired_at, views_at, vph) VALUES (?,?,?,?,?)""",
                    (cfg["id"], v["video_id"], ts_s, v["views"],
                     vph_now if vph_now is not None else
                     (round(v["views"] / hours) if hours > 0.01 else None)))
                if cur.rowcount:
                    fired.append((v["video_id"], v["views"], v["title"]))

    # снимок канала раз в 6 часов: запрос тяжёлый, чаще смысла нет
    row = con.execute("SELECT last_stats FROM channels WHERE id=?", (channel_id,)).fetchone()
    last = _dt(row["last_stats"]) if row and row["last_stats"] else None
    if not last or (ts - last).total_seconds() > 6 * 3600:
        try:
            st = yt.channel_stats(channel_id)
        except Exception:
            st = None
        if st and st.get("subs") is not None:
            con.execute("""INSERT OR REPLACE INTO channel_snapshots
                           (channel_id, ts, subs, total_views) VALUES (?,?,?,?)""",
                        (channel_id, ts_s, st["subs"], st["total_views"]))
            con.execute("""UPDATE channels SET subs=?, total_views=?, last_stats=?
                           WHERE id=?""",
                        (st["subs"], st["total_views"], ts_s, channel_id))

    con.execute("UPDATE channels SET last_polled=? WHERE id=?", (ts_s, channel_id))
    con.commit()
    return {"channel": channel_id, "videos": len(videos), "new": new, "fired": fired}


def run(con):
    rows = con.execute("SELECT id, title FROM channels WHERE tracked=1").fetchall()
    if not rows:
        raise SystemExit("нет отслеживаемых каналов")
    total = {"videos": 0, "new": 0, "fired": 0, "errors": 0}
    for r in rows:
        try:
            res = poll_channel(con, r["id"], r["title"])
        except Exception as e:
            total["errors"] += 1
            print(f"  ошибка {r['id']} ({r['title']}): {type(e).__name__} {e}")
            continue
        total["videos"] += res["videos"]
        total["new"] += res["new"]
        total["fired"] += len(res["fired"])
        for vid, views, title in res["fired"]:
            print(f"  СИГНАЛ {views} просмотров: {title[:60]} ({vid})")
        print(f"  {r['title'] or r['id']}: роликов {res['videos']}, новых {res['new']}")
    print(f"итого: роликов {total['videos']}, новых {total['new']}, "
          f"сигналов {total['fired']}, ошибок {total['errors']}")
    return total


def status(con):
    print("каналы:")
    for r in con.execute("""SELECT c.id, c.title, c.subs, c.tracked, c.last_polled,
                                   (SELECT COUNT(*) FROM videos v WHERE v.channel_id=c.id) n,
                                   (SELECT COUNT(*) FROM signal_configs s
                                     WHERE s.channel_id=c.id AND s.active=1) sigs
                            FROM channels c WHERE c.tracked=1 OR c.subs IS NOT NULL"""):
        print(f"  {'+' if r['tracked'] else ' '} {r['title'] or r['id'][:24]} "
              f"subs={r['subs']} видео={r['n']} сигналов={r['sigs']} опрос={r['last_polled']}")
    print(f"снапшотов: {store.count(con, 'snapshots')}, "
          f"сработало сигналов: {store.count(con, 'signals_fired')}")


def main():
    con = store.init()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "track":
        mv = int(sys.argv[3]) if len(sys.argv) > 3 else None
        wm = int(sys.argv[4]) if len(sys.argv) > 4 else 60
        ch, st = track(con, sys.argv[2], mv, wm)
        print(f"добавлен: {st['title']} ({ch}), подписчиков {st['subs']}, "
              f"просмотров {st['total_views']}, сигнал {mv}/{wm}мин")
    elif cmd == "run":
        run(con)
    else:
        status(con)


if __name__ == "__main__":
    main()
