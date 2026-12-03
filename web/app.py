"""Панель: вход по паролю, поиск ниш с фильтрами.

Запуск: uvicorn web.app:app --host 0.0.0.0 --port 8099
"""
import hashlib
import hmac
import json
import re
import shlex
import os
import secrets
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR.parent))

from collector import innertube as yt  # noqa: E402
from . import ai, content, design, digest, keywords, stats, thumbs  # noqa: E402
from .charts import bars, line  # noqa: E402
from db import store  # noqa: E402
from worker import structure as structure_worker  # noqa: E402

COOKIE = "ytq_auth"
MSK = ZoneInfo("Europe/Moscow")
SUBS_TTL = timedelta(hours=24)
LOCALES = {"ru": ("ru", "RU"), "en": ("en", "US")}
app = FastAPI(title="YTQ")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
tpl = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def human(n):
    """1234567 -> '1,2 млн'. Для таблицы на телефоне короткие числа важнее точных."""
    if n is None or n == "":
        return "—"
    n = int(n)
    if n >= 10**6:
        v, unit = n / 10**6, " млн"
    elif n >= 10**3:
        v, unit = n / 10**3, " тыс"
    else:
        return str(n)
    return (f"{v:.0f}{unit}" if v >= 100 else f"{v:.1f}{unit}").replace(".", ",")


def ratio(v):
    """Коэффициент к подписчикам: ×39,42 с русской запятой."""
    return f"×{v:.2f}".replace(".", ",") if v else "—"


def plural(n, one, few, many):
    """3 канала, 5 каналов: без «3 каналов»."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


tpl.env.filters["human"] = human
tpl.env.filters["ratio"] = ratio


def times(v):
    """48.1 -> '48,1' для фразы «в 48,1 раза больше»."""
    return f"{v:.1f}".replace(".", ",") if v is not None else "—"


tpl.env.filters["times"] = times
tpl.env.filters["plural"] = plural


def _secret():
    """Секрет для подписи cookie. Живёт в файле рядом, права 600."""
    path = BASE_DIR.parent / ".secret"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_text().strip()


def password():
    """Пароль из env или из файла .password (генерируется при первом запуске)."""
    env = os.environ.get("YTQ_PASSWORD")
    if env:
        return env
    path = BASE_DIR.parent / ".password"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(9))
        path.chmod(0o600)
    return path.read_text().strip()


def token():
    return hmac.new(_secret().encode(), b"v1:" + password().encode(),
                    hashlib.sha256).hexdigest()


def authorized(request):
    got = request.cookies.get(COOKIE, "")
    return bool(got) and hmac.compare_digest(got, token())


_attempts = {}


def throttled(ip):
    now = time.time()
    hits = [t for t in _attempts.get(ip, []) if now - t < 300]
    _attempts[ip] = hits
    return len(hits) >= 8


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.url.path in ("/login", "/enter", "/health") or request.url.path.startswith("/static"):
        return await call_next(request)
    if not authorized(request):
        return RedirectResponse("/login", status_code=303)
    return await call_next(request)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str | None = None):
    if authorized(request):
        return RedirectResponse("/search", status_code=303)
    return tpl.TemplateResponse(request, "login.html", {"error": error})


@app.post("/login")
async def login_submit(request: Request):
    ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
          or (request.client.host if request.client else "?"))
    if throttled(ip):
        return tpl.TemplateResponse(request, "login.html",
                                    {"error": "Слишком много попыток. Подожди 5 минут."},
                                    status_code=429)
    form = await request.form()
    given = str(form.get("password", ""))
    # сравниваем байты: compare_digest падает на кириллице и отдаёт 500 вместо 401
    if not hmac.compare_digest(given.encode(), password().encode()):
        _attempts.setdefault(ip, []).append(time.time())
        return tpl.TemplateResponse(request, "login.html",
                                    {"error": "Неверный пароль"}, status_code=401)
    resp = RedirectResponse("/search", status_code=303)
    resp.set_cookie(COOKIE, token(), httponly=True, secure=True, samesite="lax",
                    max_age=60 * 60 * 24 * 30)
    return resp


def enter_sig(bucket=None):
    bucket = int(time.time() // 1800) if bucket is None else bucket
    return hmac.new(_secret().encode(), f"enter:{bucket}".encode(), hashlib.sha256).hexdigest()[:32]


ENTER_SLOTS = 12       # 12 слотов по 30 минут = ссылка живёт 6 часов


def personal_sig():
    """Личная ссылка без срока: держится на секрете .secret, меняется вместе с ним."""
    return hmac.new(_secret().encode(), b"personal", hashlib.sha256).hexdigest()[:32]


def enter_ok(key):
    """Ссылка годится последние 6 часов: полчаса рвались на стыке слотов и подводили."""
    b = int(time.time() // 1800)
    key = key if key.isascii() else ""   # compare_digest падает на не-ASCII
    return any(hmac.compare_digest(key, enter_sig(x)) for x in range(b, b - ENTER_SLOTS, -1))


@app.get("/enter")
def enter(key: str = "", next: str = "/search"):
    # ссылка живёт один 30-минутный слот, чтобы не пересылать пароль
    if not (enter_ok(key) or (key.isascii() and hmac.compare_digest(key, personal_sig()))):
        return RedirectResponse("/login", status_code=303)
    resp = RedirectResponse(_safe_next(next, "/search"), status_code=303)
    resp.set_cookie(COOKIE, token(), httponly=True, secure=True, samesite="lax",
                    max_age=60 * 60 * 24 * 30)
    return resp


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


def _locale(value):
    return LOCALES.get(value, LOCALES["ru"])


def _safe_next(url, default="/"):
    """Только внутренний путь: «//evil.com» браузер считает чужим адресом."""
    url = (url or "").strip()
    return url if url.startswith("/") and not url.startswith("//") else default


def ensure_folder(con, name):
    """Папка существует, как только в неё что-то положили."""
    name = (name or "").strip()[:40]
    if name:
        con.execute("INSERT OR IGNORE INTO folders(name, created_at) VALUES (?,?)",
                    (name, store.now()))


def _age_days(text):
    """'3 года назад' -> 1095. None, если подпись не разобрать."""
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).days
    except ValueError:
        pass
    t = text.lower()
    m = re.search(r"(\d+)", t)
    n = int(m.group(1)) if m else 1
    if "час" in t or "минут" in t:
        return 0
    if "дн" in t:
        return n
    if "недел" in t:
        return n * 7
    if "месяц" in t:
        return n * 30
    if "год" in t or "лет" in t:
        return n * 365
    return None


def _needs_subs(con, cid):
    row = con.execute("SELECT subs, fetched_at FROM channels WHERE id=?", (cid,)).fetchone()
    if not row or row["subs"] is None or not row["fetched_at"]:
        return True
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(
            row["fetched_at"].replace("Z", "+00:00"))
    except ValueError:
        return True
    return age > SUBS_TTL


def ensure_subs(con, channel_ids, limit=30):
    """Подписчики из кэша, недостающие тянем параллельно. Тяжёлый запрос, потому с TTL."""
    ids = [c for c in dict.fromkeys(channel_ids) if c]
    need = [c for c in ids if _needs_subs(con, c)][:limit]
    if need:
        with ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(lambda c: _safe_stats(c), need))
        ts = store.now()
        for st in results:
            if not st:
                continue
            # канал мог не попасть в базу, например из выдачи по фразе
            con.execute("INSERT OR IGNORE INTO channels(id, favorite, tracked) VALUES (?,0,0)",
                        (st["channel_id"],))
            con.execute("""UPDATE channels SET subs=?, total_views=?, title=COALESCE(?, title),
                           fetched_at=? WHERE id=?""",
                        (st.get("subs"), st.get("total_views"), st.get("title"), ts,
                         st["channel_id"]))
        con.commit()
    out = {}
    for c in ids:
        row = con.execute("SELECT subs FROM channels WHERE id=?", (c,)).fetchone()
        out[c] = row["subs"] if row else None
    return out


def _safe_stats(cid):
    try:
        return yt.channel_stats(cid)
    except Exception:
        return None


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def _apply(rows, f):
    """Фильтры по списку видео. Список маленький, тянет питон."""
    out = []
    for r in rows:
        views, subs = r.get("views"), r.get("subs")
        ratio = (views / subs) if (views and subs) else None
        if f["type"] == "short" and not r.get("is_short"):
            continue
        if f["type"] == "long" and r.get("is_short"):
            continue
        if f["vmin"] is not None and (views is None or views < f["vmin"]):
            continue
        if f["vmax"] is not None and (views is None or views > f["vmax"]):
            continue
        if f["smin"] is not None and (subs is None or subs < f["smin"]):
            continue
        if f["smax"] is not None and (subs is None or subs > f["smax"]):
            continue
        if f["rmin"] is not None and (ratio is None or ratio < f["rmin"]):
            continue
        if f["rmax"] is not None and (ratio is None or ratio > f["rmax"]):
            continue
        dur = r.get("duration_s")
        if f["dmin"] is not None and (dur is None or dur < f["dmin"] * 60):
            continue
        if f["dmax"] is not None and (dur is None or dur > f["dmax"] * 60):
            continue
        title = (r.get("title") or "").lower()
        if any(w in title for w in f["minus"]):
            continue
        if f["plus"] and not all(w in title for w in f["plus"]):
            continue
        r["ratio"] = ratio
        out.append(r)
    sorts = {"views": lambda x: x.get("views") or 0,
             "ratio": lambda x: x.get("ratio") or 0,
             "subs": lambda x: x.get("subs") or 0,
             "duration": lambda x: x.get("duration_s") or 0}
    out.sort(key=sorts.get(f["sort"], sorts["views"]), reverse=True)
    return out


@app.get("/", response_class=HTMLResponse)
def root():
    return RedirectResponse("/search", status_code=303)


@app.get("/search", response_class=HTMLResponse)
def search_page(request: Request, q: str = "", kind: str = Query("all", alias="type"),
                sort: str = "views",
                vmin: str = "", vmax: str = "", smin: str = "", smax: str = "",
                rmin: str = "", rmax: str = "", dmin: str = "", dmax: str = "",
                minus: str = "", plus: str = "", pages: int = 3, refresh: bool = False,
                mode: str = "video", age: str = "all", locale: str = "ru",
                channel_error: str = "", error: str = "", seed: str = ""):
    hl, gl = _locale(locale)
    cache_params = f"{hl}:{gl}"
    con = store.init()
    if mode == "keywords":
        seed = (q or seed).strip()
        rows = keyword_rows(con, seed) if seed else []
        return tpl.TemplateResponse(request, "search.html", {
            "q": seed, "mode": "keywords", "kw_rows": rows,
            "kw_summary": keywords.summary([r for r in rows if r["demand"]]),
            "page": "search", "pages": pages, "age": age, "locale": locale,
            "channel_error": "", "error": error,
            "rows": [], "summary": None, "chips": [], "active_count": 0,
            "f": {}, "type": kind, "sort": sort, "from_cache": False, "favs": {},
        })
    if mode == "channels":
        found, error = [], None
        if q.strip():
            try:
                found = yt.search_channels(q.strip(), hl=hl, gl=gl)
            except Exception as e:
                error = f"YouTube не ответил: {type(e).__name__}"
        favs = {r["id"]: r["folder"] for r in con.execute(
            "SELECT id, folder FROM channels WHERE favorite=1").fetchall()}
        return tpl.TemplateResponse(request, "search.html", {
            "q": q.strip(), "mode": "channels", "channels": found, "favs": favs,
            "error": error, "page": "search", "pages": pages, "age": age, "locale": locale,
            "channel_error": channel_error,
            "rows": [], "summary": None, "chips": [], "active_count": 0,
            "f": {}, "type": kind, "sort": sort, "from_cache": False})
    f = {"type": kind, "sort": sort,
         "vmin": _num(vmin), "vmax": _num(vmax),
         "smin": _num(smin), "smax": _num(smax),
         "rmin": _num(rmin), "rmax": _num(rmax),
         "dmin": _num(dmin), "dmax": _num(dmax),
         "minus": [w.strip().lower() for w in minus.split(",") if w.strip()],
         "plus": [w.strip().lower() for w in plus.split(",") if w.strip()]}
    rows, summary, error, from_cache = [], None, None, False
    chips = []
    if kind in ("short", "long"):
        chips.append("только Shorts" if kind == "short" else "обычные видео")
    for k, name in (("vmin", "просмотры ≥"), ("vmax", "просмотры ≤"),
                    ("smin", "подписчики ≥"), ("smax", "подписчики ≤"),
                    ("rmin", "просм./подп. ≥"), ("rmax", "просм./подп. ≤"),
                    ("dmin", "длина ≥ мин"), ("dmax", "длина ≤ мин")):
        if f[k] is not None:
            chips.append(f"{name} {f[k]:g}")
    if f["minus"]:
        chips.append("минус: " + ", ".join(f["minus"]))
    if f["plus"]:
        chips.append("плюс: " + ", ".join(f["plus"]))
    if sort != "views":
        chips.append({"ratio": "сортировка: просм./подп.",
                      "subs": "сортировка: подписчики",
                      "duration": "сортировка: длина"}.get(sort, ""))
    if q.strip():
        q = q.strip()
        raw = None if refresh else store.load_search(con, q, params=cache_params)
        if raw:
            from_cache = True
        else:
            try:
                raw = yt.search(q, pages=max(1, min(pages, 5)), hl=hl, gl=gl)
            except Exception as e:
                raw = []
                error = f"YouTube не ответил: {type(e).__name__}"
            if raw:
                store.save_search(con, q, raw, params=cache_params)
        if raw:
            subs = ensure_subs(con, [r.get("channel_id") for r in raw])
            for r in raw:
                r["subs"] = subs.get(r.get("channel_id"))
            rows = _apply(raw, f)
            limit = {"month": 31, "year": 365}.get(age)
            if limit:
                # без точной даты ролики не выкидываем: подпись «стрим» ничего не говорит о возрасте
                fresh = []
                for r in rows:
                    days = _age_days(r.get("published_text") or r.get("published_at"))
                    if days is None or days <= limit:
                        fresh.append(r)
                rows = fresh
            views = [r["views"] for r in rows if r.get("views")]
            ratios = [r["ratio"] for r in rows if r.get("ratio")]
            shorts = sum(1 for r in rows if r.get("is_short"))
            summary = {
                "total": len(rows),
                "median_views": int(statistics.median(views)) if views else None,
                "median_ratio": round(statistics.median(ratios), 2) if ratios else None,
                "shorts": shorts,
                "long": len(rows) - shorts,
                "top_channels": len({r.get("channel_id") for r in rows if r.get("channel_id")}),
            }
    favs = {r["id"]: r["folder"] for r in con.execute(
        "SELECT id, folder FROM channels WHERE favorite=1").fetchall()}
    return tpl.TemplateResponse(request, "search.html", {
        "q": q, "type": kind, "sort": sort, "rows": rows, "summary": summary, "favs": favs,
        "error": error, "pages": pages, "from_cache": from_cache, "mode": "video", "age": age,
        "locale": locale,
        "chips": chips, "active_count": len(chips),
        "f": {"vmin": vmin, "vmax": vmax, "smin": smin, "smax": smax,
              "rmin": rmin, "rmax": rmax, "dmin": dmin, "dmax": dmax,
              "minus": minus, "plus": plus},
    })


@app.post("/channel/{cid}/analyze")
def channel_analyze(cid: str):
    """Разбор канала моделью. Долгий запрос, поэтому отдельным POST с редиректом."""
    con = store.init()
    try:
        res = ai.analyze_channel(con, cid)
        if res.get("error"):
            return RedirectResponse(f"/channel/{cid}?ai_error=no_data#ai", status_code=303)
        return RedirectResponse(f"/channel/{cid}#ai", status_code=303)
    except Exception as e:
        return RedirectResponse(f"/channel/{cid}?ai_error={type(e).__name__}", status_code=303)


def ingest(con, cid, pages=3):
    """Ролики канала, точные даты из RSS или player, статистика канала."""
    vids = yt.channel_videos(cid, pages=pages)
    feed = {v["video_id"]: v["published_at"] for v in yt.channel_rss(cid)
            if v.get("published_at")}
    for v in vids:
        if v["video_id"] in feed:
            continue
        row = con.execute("SELECT published_at FROM videos WHERE id=?", (v["video_id"],)).fetchone()
        if row and row["published_at"]:
            feed[v["video_id"]] = row["published_at"]
    missing = [v for v in vids if v["video_id"] not in feed]
    def details(v):
        try:
            return yt.video_details(v["video_id"])
        except Exception:
            return {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        found = list(ex.map(details, missing))
    for v, det in zip(missing, found):
        if det.get("published_at"):
            feed[v["video_id"]] = det["published_at"]
        if not v.get("duration_s") and det.get("duration_s"):
            v["duration_s"] = det["duration_s"]
        if v.get("views") is None and det.get("views") is not None:
            v["views"] = int(det["views"])
    # на параллели часть player-запросов отваливается: добираем по одному
    for v in missing:
        if v["video_id"] in feed:
            continue
        det = details(v)
        if det.get("published_at"):
            feed[v["video_id"]] = det["published_at"]
            time.sleep(0.15)
    store.ingest_videos(con, cid, vids, feed)
    st = yt.channel_stats(cid)
    ts = store.now()
    con.execute("""INSERT INTO channels(id, title, subs, total_views, created_at,
                    fetched_at, last_stats) VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    title=COALESCE(excluded.title, channels.title),
                    subs=excluded.subs, total_views=excluded.total_views,
                    created_at=COALESCE(excluded.created_at, channels.created_at),
                    fetched_at=excluded.fetched_at, last_stats=excluded.last_stats""",
                (cid, st["title"], st["subs"], st["total_views"],
                 st["created_text"], ts, ts))
    con.commit()
    return st


@app.post("/channel/{cid}/thumbs")
def channel_thumbs(cid: str):
    """Разбор обложек: качаем картинки и отдаём модели. Долго, поэтому POST с редиректом."""
    con = store.init()
    try:
        res = thumbs.analyze(con, cid)
        if res.get("error"):
            return RedirectResponse(f"/channel/{cid}?thumb_error=no_data#thumbs", status_code=303)
    except Exception as e:
        return RedirectResponse(f"/channel/{cid}?thumb_error={type(e).__name__}", status_code=303)
    return RedirectResponse(f"/channel/{cid}#thumbs", status_code=303)


@app.post("/channel/{cid}/thumb_prompt")
async def channel_thumb_prompt(cid: str, request: Request):
    """Промпт для новой обложки по готовому разбору. Копию конкурента не делаем."""
    form = await request.form()
    topic = str(form.get("topic", "")).strip()[:200]
    con = store.init()
    try:
        res = thumbs.prompt(con, cid, topic)
        if res.get("error"):
            return RedirectResponse(f"/channel/{cid}?thumb_error=no_data#thumbs", status_code=303)
    except Exception as e:
        return RedirectResponse(f"/channel/{cid}?thumb_error={type(e).__name__}#thumbs", status_code=303)
    return RedirectResponse(f"/channel/{cid}#thumbs", status_code=303)


@app.get("/channel/{cid}/digest")
def channel_digest(cid: str, download: bool = False):
    """Весь разбор одним текстом: разборы, промпт и ссылки на обложки."""
    con = store.init()
    text = digest.build(con, cid)
    headers = {"Content-Disposition": f'attachment; filename="{cid}.txt"'} if download else None
    return PlainTextResponse(text, media_type="text/plain; charset=utf-8", headers=headers)


@app.get("/channels", response_class=HTMLResponse)
def channels_page(request: Request, folder: str = "", q: str = ""):
    con = store.init()
    found, find_error = [], None
    if q.strip():
        try:
            found = yt.search_channels(q.strip())
        except Exception as e:
            find_error = f"YouTube не ответил: {type(e).__name__}"
    # в «Каналах» только избранное: поиск больше не засоряет список
    where, args = "c.favorite=1", []
    if folder == "-":
        where += " AND (c.folder IS NULL OR c.folder='')"
    elif folder:
        where += " AND c.folder=?"
        args.append(folder)
    rows = con.execute(f"""
        SELECT c.id, c.title, c.subs, c.total_views, c.tracked, c.last_polled, c.folder,
               (SELECT COUNT(*) FROM videos v WHERE v.channel_id=c.id) AS videos,
               (SELECT MIN(s.min_views) FROM signal_configs s
                 WHERE s.channel_id=c.id AND s.active=1) AS signal
        FROM channels c
        WHERE {where}
        ORDER BY c.folder IS NULL, c.folder, c.subs DESC""", args).fetchall()
    # пустые папки тоже показываем: их заводят заранее
    folders = [dict(r) for r in con.execute("""
        SELECT f.name, COUNT(c.id) AS n FROM folders f
        LEFT JOIN channels c ON c.favorite=1 AND c.folder=f.name
        GROUP BY f.name ORDER BY f.name""")]
    total_fav = con.execute("SELECT COUNT(*) FROM channels WHERE favorite=1").fetchone()[0]
    no_folder = con.execute("""SELECT COUNT(*) FROM channels
                               WHERE favorite=1 AND (folder IS NULL OR folder='')""").fetchone()[0]
    signals_n = con.execute("SELECT COUNT(*) FROM signal_configs WHERE active=1").fetchone()[0]
    fired = con.execute("""SELECT f.fired_at, f.views_at, f.video_id, v.title, c.title AS ch_title
                           FROM signals_fired f JOIN videos v ON v.id=f.video_id
                           LEFT JOIN channels c ON c.id=v.channel_id
                           ORDER BY f.fired_at DESC LIMIT 3""").fetchall()
    # каналы, которые поиск нашёл, но в избранное не попали: иначе они теряются
    recent = [{"channel_id": r["id"], "title": r["title"] or r["id"], "subs": r["subs"]}
              for r in con.execute("""SELECT c.id, c.title, c.subs, MAX(s.created_at) AS seen
                                      FROM search_results sr
                                      JOIN searches s ON s.id = sr.search_id
                                      JOIN videos v ON v.id = sr.video_id
                                      JOIN channels c ON c.id = v.channel_id
                                      WHERE c.favorite = 0
                                      GROUP BY c.id ORDER BY seen DESC LIMIT 8""")]
    favs = {r["id"]: r["folder"] for r in con.execute(
        "SELECT id, folder FROM channels WHERE favorite=1").fetchall()}
    return tpl.TemplateResponse(request, "channels.html",
                                {"rows": rows, "page": "channels", "folders": folders,
                                 "folder": folder, "total_fav": total_fav,
                                 "no_folder": no_folder, "signals_n": signals_n, "fired": fired,
                                 "recent": recent,
                                 "q": q, "found": found, "find_error": find_error, "favs": favs})


@app.post("/folders")
async def folder_create(request: Request):
    form = await request.form()
    name = str(form.get("name", "")).strip()[:40]
    if not name:
        return RedirectResponse("/channels", status_code=303)
    con = store.init()
    ensure_folder(con, name)
    con.commit()
    return RedirectResponse(f"/channels?folder={quote(name)}", status_code=303)


@app.post("/folders/rename")
async def folder_rename(request: Request):
    """Переименование тянет за собой каналы. Совпало с существующей папкой — сливаем."""
    form = await request.form()
    old = str(form.get("old", "")).strip()[:40]
    new = str(form.get("new", "")).strip()[:40]
    if not old or not new or old == new:
        return RedirectResponse(f"/channels?folder={quote(old)}" if old else "/channels",
                                status_code=303)
    con = store.init()
    ensure_folder(con, new)
    con.execute("UPDATE channels SET folder=? WHERE folder=?", (new, old))
    con.execute("DELETE FROM folders WHERE name=?", (old,))
    con.commit()
    return RedirectResponse(f"/channels?folder={quote(new)}", status_code=303)


@app.post("/folders/delete")
async def folder_delete(request: Request):
    """Папку убираем, каналы остаются в избранном без папки."""
    form = await request.form()
    name = str(form.get("name", "")).strip()[:40]
    if not name:
        return RedirectResponse("/channels", status_code=303)
    con = store.init()
    con.execute("UPDATE channels SET folder=NULL WHERE folder=?", (name,))
    con.execute("DELETE FROM folders WHERE name=?", (name,))
    con.commit()
    return RedirectResponse("/channels", status_code=303)


def find_similar(cid, hl="ru", gl="RU"):
    brand = yt.channel_branding(cid)
    raw = (brand.get("keywords") or "").replace(",", " ")
    try:
        keywords = shlex.split(raw)
    except ValueError:
        keywords = raw.replace('"', " ").split()
    query = " ".join(keywords[:3]) or (brand.get("title") or "")
    if not query:
        return []
    rows = yt.search_channels(query, hl=hl, gl=gl)
    return [r for r in rows if r.get("channel_id") != cid][:8]


@app.get("/channel/open")
def channel_open(value: str = "", locale: str = "ru"):
    value = value.strip()
    if value.startswith(("youtube.com/", "www.youtube.com/")):
        value = "https://" + value
    try:
        cid = yt.resolve_channel(value) if value else None
    except Exception:
        cid = None
    if not cid:
        return RedirectResponse(f"/search?mode=channels&channel_error=1&locale={locale}", status_code=303)
    return RedirectResponse(f"/channel/{cid}?similar=1&locale={locale}", status_code=303)


@app.post("/channel/{cid}/favorite")
async def channel_favorite(cid: str, request: Request):
    """Добавить канал в избранное. Папка необязательна: без неё канал живёт в «Без папки»."""
    form = await request.form()
    folder = str(form.get("folder", "")).strip()[:40] or None
    con = store.init()
    ensure_folder(con, folder)
    con.execute("UPDATE channels SET favorite=1, folder=COALESCE(?, folder) WHERE id=?",
                (folder, cid))
    if con.execute("SELECT changes()").fetchone()[0] == 0:
        con.execute("INSERT INTO channels(id, favorite, folder, fetched_at) VALUES (?,1,?,?)",
                    (cid, folder, store.now()))
    con.commit()
    return RedirectResponse(_safe_next(form.get("next"), f"/channel/{cid}"), status_code=303)


@app.post("/channel/{cid}/unfavorite")
def channel_unfavorite(cid: str):
    con = store.init()
    con.execute("UPDATE channels SET favorite=0 WHERE id=?", (cid,))
    con.commit()
    return RedirectResponse("/channels", status_code=303)


@app.post("/channel/{cid}/folder")
async def channel_folder(cid: str, request: Request):
    """Перенос канала в другую папку, в том числе из списка «Каналы»."""
    form = await request.form()
    folder = str(form.get("folder", "")).strip()[:40] or None
    con = store.init()
    ensure_folder(con, folder)
    con.execute("UPDATE channels SET folder=? WHERE id=?", (folder, cid))
    con.commit()
    return RedirectResponse(_safe_next(form.get("next"), f"/channel/{cid}"), status_code=303)


@app.get("/channel/{cid}", response_class=HTMLResponse)
def channel_page(request: Request, cid: str, refresh: bool = False,
                 ai_error: str = "", thumb_error: str = "", audit_error: str = "",
                 similar: bool = False, locale: str = "ru", all: bool = False):
    con = store.init()
    row = con.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
    have = con.execute("SELECT COUNT(*) FROM videos WHERE channel_id=?", (cid,)).fetchone()[0]
    error = None
    if refresh or not row or have == 0:
        try:
            ingest(con, cid)
            row = con.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
        except Exception as e:
            error = f"YouTube не ответил: {type(e).__name__}"
    missing = row is None
    if missing:
        error = "Канал не найден. Проверь ссылку, @ник или id."

    vids = [dict(r) for r in con.execute("""
        SELECT v.id, v.title, v.published_at, v.duration_s, v.is_short,
               (SELECT s.views FROM snapshots s WHERE s.video_id=v.id
                ORDER BY s.ts DESC LIMIT 1) AS views
        FROM videos v WHERE v.channel_id=? AND v.published_at IS NOT NULL
        ORDER BY v.published_at DESC LIMIT 200""", (cid,))]

    subs = row["subs"] if row else None
    for v in vids:
        v["ratio"] = (v["views"] / subs) if (v["views"] and subs) else None
        dt = _pub_dt(v["published_at"])
        v["dt"] = dt
        v["msk"] = dt.astimezone(MSK) if dt else None

    hours = [[] for _ in range(24)]
    days = [[] for _ in range(7)]
    for v in vids:
        if not v["msk"] or not v["views"]:
            continue
        hours[v["msk"].hour].append(v["views"])
        days[v["msk"].weekday()].append(v["views"])
    hour_avg = [sum(x) / len(x) if x else None for x in hours]
    day_avg = [sum(x) / len(x) if x else None for x in days]
    best_hour = max(range(24), key=lambda i: hour_avg[i] or 0) if any(hour_avg) else None

    growth = [(r["ts"], r["subs"], r["total_views"]) for r in con.execute(
        "SELECT ts, subs, total_views FROM channel_snapshots WHERE channel_id=? ORDER BY ts", (cid,))]

    total_videos = con.execute("SELECT COUNT(*) FROM videos WHERE channel_id=?",
                              (cid,)).fetchone()[0]
    recent = vids[:30]
    charts = {
        "timeline": bars([(v["msk"].strftime("%d.%m") if v["msk"] else "")
                          for v in reversed(recent)],
                         [v["views"] for v in reversed(recent)], every=5, unit=" просм."),
        "hours": bars([str(h) for h in range(24)], hour_avg, every=3, unit=" просм."),
        "days": bars(["пн", "вт", "ср", "чт", "пт", "сб", "вс"], day_avg, every=1),
        "growth": line([g[0][:10] for g in growth], [g[2] for g in growth]) if len(growth) > 1 else "",
    }
    folders = [r[0] for r in con.execute(
        """SELECT DISTINCT folder FROM channels WHERE favorite=1 AND folder IS NOT NULL
           AND folder<>'' ORDER BY folder""").fetchall()]
    sig = [dict(r) for r in con.execute(
        """SELECT id, min_views, window_min, active FROM signal_configs
           WHERE channel_id=? ORDER BY id DESC""", (cid,))]
    similar_rows, similar_error = [], False
    if similar:
        hl, gl = _locale(locale)
        try:
            similar_rows = find_similar(cid, hl=hl, gl=gl)
        except Exception:
            similar_error = True
    return tpl.TemplateResponse(request, "channel.html", {"all_folders": folders,
        "ch": row, "vids": vids if all else vids[:30], "all": all, "total_videos": total_videos,
        "charts": charts,
        "best_hour": best_hour, "error": error, "cid": cid,
        "ai": ai.latest(con, cid), "ai_error": ai_error, "thumb_error": thumb_error,
        "thumbs": thumbs.latest(con, cid), "audit": design.latest(con, "audit", cid),
        "tprompt": thumbs.latest_prompt(con, cid),
        "audit_error": audit_error, "sig": sig,
        "thumb_pick": thumbs.pick(con, cid),
        "avg_views": int(statistics.median([v["views"] for v in vids if v["views"]]))
        if any(v["views"] for v in vids) else None,
        "hi": highlights(vids),
        "similar": similar, "similar_rows": similar_rows, "similar_error": similar_error,
        "page": "channels",
    }, status_code=404 if missing else 200)


def _pub_dt(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None



def highlights(rows):
    """Простые числа для человеческого вывода: типичный ролик, лучший, доля выстрелов."""
    views = [r["views"] for r in rows if r.get("views")]
    above = [r for r in rows if r.get("ratio") and r["ratio"] >= 1]
    top = max(rows, key=lambda r: r.get("views") or 0) if views else None
    typ = statistics.median(views) if views else None
    return {
        "typical": int(typ) if typ else None,
        "above": len(above),
        "above_pct": round(100 * len(above) / len(rows)) if rows else 0,
        "top": top,
        "top_x": round((top["views"] / typ), 1) if (top and typ) else None,
    }


def per_channel(rows):
    """Медианы по каждому каналу отдельно: общий котёл прячет сильные каналы."""
    acc = {}
    for r in rows:
        d = acc.setdefault(r["channel_id"], {"id": r["channel_id"],
                                             "title": r.get("channel_title"),
                                             "subs": r.get("subs"), "v": [], "x": []})
        if r.get("views"):
            d["v"].append(r["views"])
        if r.get("ratio"):
            d["x"].append(r["ratio"])
    out = []
    for d in acc.values():
        out.append({"id": d["id"], "title": d["title"], "subs": d["subs"],
                    "n": len(d["v"]),
                    "median_views": int(statistics.median(d["v"])) if d["v"] else None,
                    "median_ratio": round(statistics.median(d["x"]), 2) if d["x"] else None})
    out.sort(key=lambda c: c["median_ratio"] or 0, reverse=True)
    return out


def _rel(ts):
    """ISO -> '3 дня назад'. Для таблицы достаточно."""
    dt = _pub_dt(ts)
    if not dt:
        return "—"
    days = (datetime.now(timezone.utc) - dt).days
    if days <= 0:
        return "сегодня"
    if days == 1:
        return "вчера"
    if days < 30:
        return f"{days} дн. назад"
    return f"{days // 30} мес. назад"


@app.get("/batch", response_class=HTMLResponse)
def batch_list(request: Request):
    con = store.init()
    rows = con.execute("""SELECT b.id, b.created_at, b.title, b.channel_ids FROM batches b
                          ORDER BY b.id DESC LIMIT 20""").fetchall()
    return tpl.TemplateResponse(request, "batch_list.html", {
        "rows": [{**dict(r), "n": len(json.loads(r["channel_ids"]))} for r in rows],
        "page": "batch"})


@app.post("/batch")
async def batch_create(request: Request):
    form = await request.form()
    raw = str(form.get("channels", ""))
    values = [v.strip() for v in re.split(r"[\s,]+", raw) if v.strip()]
    if not values:
        return RedirectResponse("/batch", status_code=303)
    con = store.init()
    with ThreadPoolExecutor(max_workers=5) as ex:
        ids = list(ex.map(lambda v: _safe_resolve(v), values[:15]))
    ids = [i for i in dict.fromkeys(ids) if i]
    if not ids:
        return RedirectResponse("/batch?error=1", status_code=303)
    with ThreadPoolExecutor(max_workers=3) as ex:
        list(ex.map(lambda c: _safe_ingest(c), ids))
    title = str(form.get("title", "")).strip() or f"Пачка от {store.now()[:10]}"
    cur = con.execute("INSERT INTO batches(created_at, title, channel_ids) VALUES (?,?,?)",
                      (store.now(), title, json.dumps(ids)))
    con.commit()
    return RedirectResponse(f"/batch/{cur.lastrowid}", status_code=303)


def _safe_resolve(v):
    try:
        return yt.resolve_channel(v)
    except Exception:
        return None


def _safe_ingest(cid):
    con = store.connect()
    try:
        ingest(con, cid, pages=2)
    except Exception:
        pass
    finally:
        con.close()


@app.get("/batch/{bid}", response_class=HTMLResponse)
def batch_view(request: Request, bid: int, sort: str = "ratio"):
    con = store.init()
    b = con.execute("SELECT * FROM batches WHERE id=?", (bid,)).fetchone()
    if not b:
        return RedirectResponse("/batch", status_code=303)
    ids = json.loads(b["channel_ids"])
    marks = ",".join("?" * len(ids))
    rows = [dict(r) for r in con.execute(f"""
        SELECT v.id, v.title, v.channel_id, c.title AS channel_title, c.subs,
               v.duration_s, v.is_short, v.published_at,
               (SELECT s.views FROM snapshots s WHERE s.video_id=v.id
                ORDER BY s.ts DESC LIMIT 1) AS views
        FROM videos v JOIN channels c ON c.id=v.channel_id
        WHERE v.channel_id IN ({marks})""", ids)]
    for r in rows:
        r["ratio"] = (r["views"] / r["subs"]) if (r["views"] and r["subs"]) else None
        r["when"] = _rel(r["published_at"])
    sorts = {"ratio": lambda x: x["ratio"] or 0, "views": lambda x: x["views"] or 0,
             "date": lambda x: x["published_at"] or ""}
    rows.sort(key=sorts.get(sort, sorts["ratio"]), reverse=True)
    views = [r["views"] for r in rows if r["views"]]
    ratios = [r["ratio"] for r in rows if r["ratio"]]
    return tpl.TemplateResponse(request, "batch.html", {
        "b": b, "ids": ids, "rows": rows[:120], "sort": sort, "page": "batch",
        "total": len(rows),
        "channels": per_channel(rows),
        "median_views": int(statistics.median(views)) if views else None,
        "median_ratio": round(statistics.median(ratios), 2) if ratios else None,
        "hi": highlights(rows),
    })



def ensure_channel(con, cid):
    """Канал в базе: если его нет, тянем статистику один раз."""
    row = con.execute("SELECT 1 FROM channels WHERE id=?", (cid,)).fetchone()
    if row:
        return
    st = yt.channel_stats(cid)
    ts = store.now()
    con.execute("""INSERT INTO channels(id, title, subs, total_views, created_at, fetched_at)
                   VALUES (?,?,?,?,?,?)""",
                (cid, st["title"], st["subs"], st["total_views"], st["created_text"], ts))
    con.commit()


def add_signal(con, value, min_views, window_min):
    """Канал + условие сигнала. Возвращает id канала, бросает ValueError на непонятном вводе."""
    cid = yt.resolve_channel(value)
    if not cid:
        raise ValueError("не нашёл канал")
    ensure_channel(con, cid)
    con.execute("UPDATE channels SET tracked=1 WHERE id=?", (cid,))
    # то же условие по тому же каналу не дублируем, иначе сигнал придёт дважды
    dup = con.execute("""SELECT 1 FROM signal_configs
                         WHERE channel_id=? AND min_views=? AND window_min=?""",
                      (cid, int(min_views), int(window_min))).fetchone()
    if not dup:
        con.execute("""INSERT INTO signal_configs(channel_id, min_views, window_min, created_at)
                       VALUES (?,?,?,?)""", (cid, int(min_views), int(window_min), store.now()))
    con.commit()
    return cid


@app.get("/signals", response_class=HTMLResponse)
def signals_page(request: Request, error: str = "", added: str = ""):
    con = store.init()
    configs = con.execute("""SELECT sc.*, c.title, c.subs, c.last_polled,
               (SELECT COUNT(*) FROM signals_fired f WHERE f.config_id=sc.id) AS hits
        FROM signal_configs sc LEFT JOIN channels c ON c.id=sc.channel_id
        ORDER BY sc.active DESC, sc.id DESC""").fetchall()
    fired = con.execute("""SELECT f.fired_at, f.views_at, f.vph, f.video_id, v.title, v.channel_id,
               c.title AS ch_title, sc.window_min, sc.min_views
        FROM signals_fired f
        JOIN videos v ON v.id=f.video_id
        LEFT JOIN channels c ON c.id=v.channel_id
        LEFT JOIN signal_configs sc ON sc.id=f.config_id
        ORDER BY f.fired_at DESC LIMIT 40""").fetchall()
    last_run = max((c["last_polled"] for c in configs if c["last_polled"]), default=None)
    return tpl.TemplateResponse(request, "signals.html", {
        "configs": configs, "fired": fired, "page": "signals",
        "last_run": last_run, "error": error, "added": added})


@app.post("/signals")
async def signal_create(request: Request):
    form = await request.form()
    value = str(form.get("channel", "")).strip()
    next_url = _safe_next(form.get("next"), "/signals")
    try:
        min_views = int(form.get("min_views") or 3000)
        window_min = int(form.get("window_min") or 60)
    except ValueError:
        return RedirectResponse("/signals?error=numbers", status_code=303)
    con = store.init()
    try:
        add_signal(con, value, min_views, window_min)
    except Exception:
        return RedirectResponse("/signals?error=channel", status_code=303)
    return RedirectResponse(next_url + ("?added=1" if next_url == "/signals" else ""),
                            status_code=303)


@app.post("/signals/{sid}/toggle")
def signal_toggle(sid: int):
    con = store.init()
    con.execute("UPDATE signal_configs SET active=1-active WHERE id=?", (sid,))
    con.commit()
    return RedirectResponse("/signals", status_code=303)


@app.post("/signals/{sid}/delete")
def signal_delete(sid: int):
    con = store.init()
    con.execute("DELETE FROM signals_fired WHERE config_id=?", (sid,))
    con.execute("DELETE FROM signal_configs WHERE id=?", (sid,))
    con.commit()
    return RedirectResponse("/signals", status_code=303)



@app.post("/channel/{cid}/audit")
def channel_audit(cid: str):
    con = store.init()
    try:
        res = design.audit(con, cid)
        if res.get("error"):
            return RedirectResponse(f"/channel/{cid}?audit_error=no_data#audit", status_code=303)
    except Exception as e:
        return RedirectResponse(f"/channel/{cid}?audit_error={type(e).__name__}", status_code=303)
    return RedirectResponse(f"/channel/{cid}#audit", status_code=303)


@app.get("/outliers", response_class=HTMLResponse)
def outliers_page(request: Request):
    con = store.init()
    # свежий расчёт на лету: те же пороги, что в outliers.py
    from importlib import import_module
    outliers_mod = import_module("outliers")
    try:
        rows = outliers_mod.get_outliers(limit=40)
        by_id = {r["video_id"]: r for r in rows}
        # дополняем разбором структур и языком транскрипта
        structures = []
        if con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='transcript_structure'"
        ).fetchone():
            structures = [dict(r) for r in con.execute(
                "SELECT * FROM transcript_structure ORDER BY analyzed_at DESC LIMIT 15").fetchall()]
        for r in rows:
            t = con.execute("SELECT lang FROM transcripts WHERE video_id=?",
                            (r["video_id"],)).fetchone()
            r["transcript_lang"] = t["lang"] if t else None
            r["framework"] = next((s["framework"] for s in structures
                                   if s["video_id"] == r["video_id"]), None)
        last = con.execute(
            "SELECT fetched_at FROM transcripts ORDER BY fetched_at DESC LIMIT 1").fetchone()
        last_run = last["fetched_at"][:16].replace("T", " ") if last else None
        n_tr = con.execute("SELECT COUNT(*) FROM transcripts").fetchone()[0]
        n_st = con.execute("SELECT COUNT(*) FROM transcript_structure").fetchone()[0] if structures else 0
    finally:
        con.close()
    return tpl.TemplateResponse(request, "outliers.html", {
        "page": "outliers", "rows": rows, "structures": structures,
        "n_transcripts": n_tr, "n_structures": n_st, "last_run": last_run,
        "human": human,
    })


@app.get("/niche", response_class=HTMLResponse)
def niche_page(request: Request, q: str = "", error: str = "", locale: str = "ru"):
    hl, gl = _locale(locale)
    params = f"{hl}:{gl}"
    key = q if locale == "ru" else f"{locale}:{q}"
    con = store.init()
    result = design.latest(con, "niche", key) if q else None
    rows = design.niche_rows(con, q, params=params) if q else []
    rows.sort(key=lambda r: r["views"], reverse=True)
    return tpl.TemplateResponse(request, "niche.html", {
        "q": q, "ai": result, "rows": rows[:12], "error": error, "page": "niche",
        "locale": locale})


@app.post("/niche")
async def niche_run(request: Request):
    form = await request.form()
    q = str(form.get("q", "")).strip()
    locale = str(form.get("locale", "ru"))
    hl, gl = _locale(locale)
    params = f"{hl}:{gl}"
    key = q if locale == "ru" else f"{locale}:{q}"
    if not q:
        return RedirectResponse("/niche", status_code=303)
    con = store.init()
    if len(design.niche_rows(con, q, params=params)) < 5:
        try:
            res = yt.search(q, pages=1, hl=hl, gl=gl)
            store.save_search(con, q, res, params=params)
        except Exception:
            return RedirectResponse(f"/niche?q={q}&locale={locale}&error=search", status_code=303)
    try:
        design.niche(con, q, force=True, key=key, params=params)
    except Exception as e:
        return RedirectResponse(f"/niche?q={q}&locale={locale}&error={type(e).__name__}", status_code=303)
    return RedirectResponse(f"/niche?q={q}&locale={locale}#result", status_code=303)



@app.get("/keywords", response_class=HTMLResponse)
def keywords_page(request: Request, seed: str = "", error: str = ""):
    """Слова теперь режим поиска: старые ссылки ведут туда же."""
    return RedirectResponse(f"/search?mode=keywords&q={quote(seed)}" if seed
                            else "/search?mode=keywords", status_code=303)


def keyword_rows(con, seed):
    rows = [dict(r) for r in con.execute("""SELECT * FROM keywords WHERE source=?
                                            ORDER BY score DESC""", (seed,))]
    return [{"phrase": r["phrase"], "demand": r["volume_est"], "competition": r["competition"],
             "score": int(r["score"] or 0), "verdict": keywords.verdict(int(r["score"] or 0)),
             "median_views": r["median_views"], "strong": r["strong"], "total": r["total"],
             "shorts": r["shorts"], "subs_median": r["subs_median"]}
            for r in rows]


@app.post("/keywords")
async def keywords_run(request: Request):
    form = await request.form()
    seed = str(form.get("seed", "")).strip()
    if not seed:
        return RedirectResponse("/search?mode=keywords", status_code=303)
    con = store.init()
    try:
        keywords.run(con, seed, subs_fn=lambda c, ids: ensure_subs(c, ids, limit=40))
    except Exception as e:
        return RedirectResponse(f"/search?mode=keywords&q={quote(seed)}&error={type(e).__name__}",
                                status_code=303)
    return RedirectResponse(f"/search?mode=keywords&q={quote(seed)}", status_code=303)



@app.get("/video/{vid}", response_class=HTMLResponse)
def video_page(request: Request, vid: str, error: str = ""):
    con = store.init()
    meta = content.video_meta(con, vid)
    if not meta:
        return RedirectResponse("/channels", status_code=303)
    tr = content.load_transcript(con, vid)
    return tpl.TemplateResponse(request, "video.html", {
        "meta": meta, "ai": content.latest(con, vid),
        "transcript": content.paragraphs(tr["segments"]) if tr["segments"] else [],
        "tr_meta": tr, "error": error, "page": "video"})


@app.post("/video/{vid}/analyze")
def video_analyze(vid: str):
    con = store.init()
    try:
        res = content.analyze(con, vid)
    except Exception as e:
        return RedirectResponse(f"/video/{vid}?error={type(e).__name__}", status_code=303)
    if res.get("error"):
        return RedirectResponse(f"/video/{vid}?error=nosubs", status_code=303)
    return RedirectResponse(f"/video/{vid}#analysis", status_code=303)



def _selection(con, batch=None, q=None, params=None):
    """Строки выборки с полями, которые нужны срезу."""
    if batch:
        row = con.execute("SELECT channel_ids FROM batches WHERE id=?", (batch,)).fetchone()
        if not row:
            return [], ""
        ids = json.loads(row["channel_ids"])
        marks = ",".join("?" * len(ids))
        rows = con.execute(f"""
            SELECT v.id, v.title, v.duration_s, v.is_short, v.published_at, c.title AS channel, c.subs,
                   (SELECT s.views FROM snapshots s WHERE s.video_id=v.id
                    ORDER BY s.ts DESC LIMIT 1) AS views
            FROM videos v LEFT JOIN channels c ON c.id=v.channel_id
            WHERE v.channel_id IN ({marks})""", ids).fetchall()
        title = con.execute("SELECT title FROM batches WHERE id=?", (batch,)).fetchone()["title"]
    elif q:
        if params is None:
            sid = con.execute("SELECT id FROM searches WHERE query=? ORDER BY id DESC LIMIT 1",
                              (q,)).fetchone()
        else:
            sid = con.execute("""SELECT id FROM searches
                                 WHERE query=? AND (params=? OR (?='ru:RU' AND params IS NULL))
                                 ORDER BY id DESC LIMIT 1""", (q, params, params)).fetchone()
        if not sid:
            return [], ""
        rows = con.execute("""
            SELECT v.id, v.title, v.duration_s, v.is_short, v.published_at, c.title AS channel, c.subs,
                   (SELECT s.views FROM snapshots s WHERE s.video_id=v.id
                    ORDER BY s.ts DESC LIMIT 1) AS views
            FROM search_results sr JOIN videos v ON v.id = sr.video_id
            LEFT JOIN channels c ON c.id = v.channel_id
            WHERE sr.search_id=?""", (sid["id"],)).fetchall()
        title = q
    else:
        return [], ""
    out = []
    for r in rows:
        d = dict(r)
        if not d["views"]:
            continue
        d["ratio"] = round(d["views"] / d["subs"], 2) if d["subs"] else None
        out.append(d)
    return out, title


ANALYZE_MAX = 8
JOBS = {}
JOBS_LOCK = threading.Lock()


def _job_key(batch, q):
    return f"{batch or 0}:{(q or '').strip().lower()}"


def _analyze_bg(ids, key):
    con = store.init()
    job = JOBS[key]
    for vid in ids:
        try:
            structure_worker.run_one(con, vid)
        except Exception:
            job["errors"] += 1
        job["done"] += 1
    job["running"] = False


@app.post("/results/analyze")
def analyze_results(batch: int = 0, q: str = "", locale: str = "ru"):
    hl, gl = _locale(locale)
    con = store.init()
    rows, _ = _selection(con, batch or None, q or None, params=f"{hl}:{gl}")
    rows.sort(key=lambda r: r["views"] or 0, reverse=True)  # лидеры разбираются первыми
    have = store.structure_map(con, [r["id"] for r in rows])
    ids = [r["id"] for r in rows if r["id"] not in have][:ANALYZE_MAX]
    key = _job_key(batch, q)
    with JOBS_LOCK:
        cur = JOBS.get(key)
        if ids and not (cur and cur["running"]):
            JOBS[key] = {"running": True, "total": len(ids), "done": 0, "errors": 0}
            threading.Thread(target=_analyze_bg, args=(ids, key), daemon=True).start()
    return RedirectResponse(f"/results?batch={batch}&q={quote(q)}&locale={locale}", status_code=303)


@app.get("/results", response_class=HTMLResponse)
def results_page(request: Request, batch: int = 0, q: str = "", locale: str = "ru"):
    hl, gl = _locale(locale)
    con = store.init()
    rows, title = _selection(con, batch or None, q or None, params=f"{hl}:{gl}")
    job = JOBS.get(_job_key(batch, q))
    if not rows:
        return tpl.TemplateResponse(request, "results.html", {
            "rows": [], "title": title, "page": "results", "batch": batch, "q": q,
            "locale": locale, "job": dict(job) if job else None, "structure": {}})
    duration = stats.by_duration(rows)
    weekday = stats.by_weekday(rows)
    fmt = stats.by_format(rows)
    return tpl.TemplateResponse(request, "results.html", {
        "rows": rows, "title": title, "page": "results", "batch": batch, "q": q,
        "locale": locale, "job": dict(job) if job else None,
        "structure": store.structure_map(con, [r["id"] for r in rows]),
        "duration": duration, "weekday": weekday, "fmt": fmt,
        "leaders": stats.leaders(rows),
        "summary": stats.summary(duration, weekday, fmt, len(rows))})


@app.get("/health")
def health():
    return {"ok": True}
