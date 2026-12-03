"""Дозаполнение дат и длительности у роликов, которые уже лежат в базе.

Даты приходят из RSS только для последних 15 роликов, остальные тянем из player.
Часть запросов на параллели отваливается, поэтому здесь идём по одному.

    python3 -m worker.backfill [сколько_роликов] [задержка_сек]
"""
import sys
import time

from collector import innertube as yt
from db import store


def run(con, limit=300, pause=0.25):
    rows = con.execute("""SELECT id FROM videos WHERE published_at IS NULL
                          ORDER BY first_seen DESC LIMIT ?""", (limit,)).fetchall()
    done = failed = 0
    for i, r in enumerate(rows, 1):
        vid = r["id"]
        try:
            det = yt.video_details(vid)
        except Exception:
            failed += 1
            continue
        if not det.get("published_at"):
            failed += 1
            continue
        con.execute("""UPDATE videos SET published_at=?,
                          duration_s=COALESCE(duration_s, ?) WHERE id=?""",
                    (det["published_at"], det.get("duration_s"), vid))
        if i % 25 == 0:
            con.commit()
            print(f"  {i}/{len(rows)}: дат {done}, отказов {failed}", flush=True)
        done += 1
        time.sleep(pause)
    con.commit()
    return {"asked": len(rows), "dated": done, "failed": failed}


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    pause = float(sys.argv[2]) if len(sys.argv) > 2 else 0.25
    con = store.init()
    res = run(con, limit, pause)
    left = con.execute("SELECT COUNT(*) FROM videos WHERE published_at IS NULL").fetchone()[0]
    print(f"итого: взяли {res['asked']}, дат {res['dated']}, отказов {res['failed']}, "
          f"без даты осталось {left}")


if __name__ == "__main__":
    main()
