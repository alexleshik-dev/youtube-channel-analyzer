"""Разбор структуры топ-роликов: склейки, длина шота, вставки.

Разбор идёт по первым 60 секундам. Запускается только вручную, крона нет.

    python -m worker.structure --limit 10
    python -m worker.structure --folder роблокс --limit 20 --vlm
    python -m worker.structure --dry-run --limit 10
"""
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from db import store  # noqa: E402

REA = "/root/venvs/rea/bin/rea-video"
OUT_DIR = BASE / "structure"
SEGMENT_S = 60


def candidates(con, limit, folder=None, channel=None, force=False):
    """Топ роликов по последнему замеру просмотров."""
    where = ["v.id IS NOT NULL"]
    args = []
    if folder:
        where.append("c.folder = ?")
        args.append(folder)
    if channel:
        where.append("v.channel_id = ?")
        args.append(channel)
    if not force:
        where.append("v.id NOT IN (SELECT video_id FROM video_structure)")
    sql = f"""
        SELECT v.id, v.title, c.title AS channel,
               (SELECT s.views FROM snapshots s WHERE s.video_id = v.id
                ORDER BY s.ts DESC LIMIT 1) AS views
        FROM videos v LEFT JOIN channels c ON c.id = v.channel_id
        WHERE {' AND '.join(where)}
    """
    rows = [dict(r) for r in con.execute(sql, args)]
    rows = [r for r in rows if r["views"]]
    rows.sort(key=lambda r: r["views"], reverse=True)
    return rows[:limit]


def shot_label(shot):
    vlm = shot.get("vlm") or {}
    label = vlm.get("label") or (shot.get("base") or {}).get("label") or ""
    return label


def metrics(bd):
    """Четыре числа из breakdown.json. Пустой разбор даёт нули, а не падение."""
    shots = bd.get("shots") or []
    duration = float((bd.get("summary") or {}).get("duration")
                     or (bd.get("source") or {}).get("duration") or 0)
    if duration <= 0 or not shots:
        return {"shots": 0, "cuts_per_min": 0.0, "avg_shot_s": 0.0,
                "insert_share": 0.0, "screen_share": 0.0, "analyzed_s": 0.0}
    labeled = [(shot_label(s), float(s.get("duration") or 0)) for s in shots]
    live = sum(d for lab, d in labeled if lab == "live_action")
    screen = sum(d for lab, d in labeled if lab == "screen_capture")
    return {
        "shots": len(shots),
        "cuts_per_min": round(len(shots) / (duration / 60), 1),
        "avg_shot_s": round(duration / len(shots), 2),
        "insert_share": round(1 - live / duration, 2),
        "screen_share": round(screen / duration, 2),
        "analyzed_s": round(duration, 1),
    }


def download(video_id, path, seg=SEGMENT_S):
    """Скачивает первые seg секунд. Возвращает реальный файл: yt-dlp может отдать webm."""
    cmd = ["yt-dlp", "-q", "--no-warnings", "-f",
           "bv*[height<=720]+ba/b[height<=720]/b",
           "--download-sections", f"*0-{seg}",
           "-o", str(path.with_suffix(".%(ext)s")),
           f"https://youtu.be/{video_id}"]
    res = subprocess.run(cmd, timeout=300, stdout=subprocess.DEVNULL,
                         stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or "").strip().splitlines()[-1] or "yt-dlp упал")
    found = sorted(path.parent.glob(path.name + ".*"))
    if not found:
        raise RuntimeError("yt-dlp ничего не скачал")
    return found[0]


def decompose(video_path, out_dir, vlm=False):
    cmd = [REA, "decompose", str(video_path), "-o", str(out_dir),
           "--lang", "en", "--no-stems", "--no-packaging", "--no-ocr", "--no-whole"]
    cmd.append("--vlm" if vlm else "--no-vlm")
    res = subprocess.run(cmd, timeout=900, capture_output=True, text=True)
    if res.returncode != 0:
        tail = (res.stderr or res.stdout).strip().splitlines()[-1:]
        raise RuntimeError(tail[0] if tail else "rea-video упал")
    return json.loads((Path(out_dir) / "breakdown.json").read_text(encoding="utf-8"))


def run_one(con, video_id, vlm=False):
    """Скачать первые секунды, разобрать, сохранить. Возвращает метрики."""
    OUT_DIR.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="ytq-structure-"))
    try:
        seg = download(video_id, tmp / "seg")
        out = OUT_DIR / video_id
        bd = decompose(seg, out, vlm)
        m = metrics(bd)
        store.save_structure(con, video_id, m, str(out / "breakdown.json"))
        return m
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="Структура топ-роликов: темп и вставки")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--folder")
    ap.add_argument("--channel")
    ap.add_argument("--vlm", action="store_true", help="зрячая модель точнее делит на живую съёмку и AI")
    ap.add_argument("--force", action="store_true", help="разобрать заново уже разобранные")
    ap.add_argument("--dry-run", action="store_true", help="только показать, что попадёт в разбор")
    a = ap.parse_args()

    con = store.init()
    rows = candidates(con, a.limit, a.folder, a.channel, a.force)
    if not rows:
        print("нечего разбирать")
        return
    if a.dry_run:
        for r in rows:
            print(f"{r['id']}  {r['views']:>10,}  {(r['channel'] or '')[:24]:24}  {r['title'][:60]}")
        return

    for i, r in enumerate(rows, 1):
        print(f"[{i}/{len(rows)}] {r['title'][:60]}", flush=True)
        try:
            m = run_one(con, r["id"], a.vlm)
            print(f"    склеек/мин {m['cuts_per_min']}  шот {m['avg_shot_s']}с  "
                  f"вставки {m['insert_share']:.0%}  экран {m['screen_share']:.0%}", flush=True)
        except Exception as e:
            print(f"    пропуск: {type(e).__name__}: {e}", flush=True)


if __name__ == "__main__":
    main()
