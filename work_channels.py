"""Прогон списка каналов через сервис YTQ: сбор, разбор канала, аудит оформления, разбор обложек."""
import json
import sys
import time

sys.path.insert(0, "/root/ytq")

import db.store as store
from collector import innertube as yt
from web import ai, design, thumbs
from web.app import ingest
from work.channels import CHANNELS

OUT = "/root/ytq/work/out.jsonl"


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


done = set()
try:
    for line in open(OUT, encoding="utf-8"):
        r = json.loads(line)
        if r.get("step") == "done":
            done.add(r["url"])
except FileNotFoundError:
    pass

with open(OUT, "a", encoding="utf-8") as fh:
    for i, url in enumerate(CHANNELS, 1):
        if url in done:
            log(i, url, "already done, skip")
            continue
        rec = {"url": url, "step": "start"}
        try:
            cid = yt.resolve_channel(url)
            rec["cid"] = cid
            if not cid:
                raise RuntimeError("resolve failed")
            con = store.init()
            rec["stats"] = ingest(con, cid, pages=2)
            for step, fn in (("ai", ai.analyze_channel), ("audit", design.audit),
                             ("thumbs", thumbs.analyze)):
                try:
                    rec[step] = fn(con, cid)
                except Exception as e:
                    rec[step] = {"error": f"{type(e).__name__}: {e}"}
                    log(i, cid, step, "FAIL", rec[step]["error"][:90])
            rec["step"] = "done"
            log(i, cid, rec["stats"].get("title"), "ok")
        except Exception as e:
            rec["step"] = "error"
            rec["error"] = f"{type(e).__name__}: {e}"
            log(i, url, rec["error"])
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        fh.flush()
log("all done")
