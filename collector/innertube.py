"""InnerTube клиент: поиск, ролики канала, точное время публикации, статистика канала.

YouTube отдаёт две разные структуры в зависимости от A/B:
videoRenderer (старая) и lockupViewModel (новая). Понимаем обе.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

BASE = "https://www.youtube.com/youtubei/v1/"
KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"  # публичный ключ web-клиента
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
CTX = {"client": {"clientName": "WEB", "clientVersion": "2.20240101.00.00",
                  "hl": "ru", "gl": "RU"}}
TAB_VIDEOS = "EgZ2aWRlb3PyBgQKAjoA"
TAB_SHORTS = "EgZzaG9ydHPyBgUKA5oBAA%3D%3D"
COOKIES = ("SOCS=CAISNQgQEitib3FfaWRlbnRpdHlmcm9udGVuZHVpc2VydmVyXzIwMjQwMjA2"
           "LjA2X3AxGgJlbiACGgYIgLC_rAY; CONSENT=YES+cb")


def _request(url, data=None):
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/json", "User-Agent": UA,
        "Accept-Language": "ru-RU,ru;q=0.9", "Origin": "https://www.youtube.com",
        "Cookie": COOKIES})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "ignore")


def _post(path, payload, retries=3, hl="ru", gl="RU"):
    context = {"client": {**CTX["client"], "hl": hl, "gl": gl}}
    body = json.dumps({"context": context, **payload}).encode()
    for i in range(retries):
        try:
            return json.loads(_request(BASE + path + "?key=" + KEY, body))
        except Exception:
            if i == retries - 1:
                raise
            time.sleep(2 * (i + 1))


def _walk(obj, key, out=None):
    """Все значения по имени ключа на любой глубине."""
    out = [] if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                out.append(v)
            _walk(v, key, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk(v, key, out)
    return out


def parse_count(s):
    """'13 228 просмотров' / '1,2 млн просмотров' / '333 тыс. подписчиков' -> int."""
    if not s or not isinstance(s, str):
        return None
    s = s.replace("\xa0", " ").replace("\u202f", " ").lower()
    m = re.search(r"\d[\d\s.,]*", s)
    if not m:
        return None
    raw = m.group(0).strip().replace(" ", "")
    if "млн" in s or "million" in s or re.search(r"\d[\d\s.,]*\s*m\b", s):
        mult = 10**6
    elif "млрд" in s or "billion" in s or re.search(r"\d[\d\s.,]*\s*b\b", s):
        mult = 10**9
    elif "тыс" in s or "thousand" in s or re.search(r"\d[\d\s.,]*\s*k\b", s):
        mult = 10**3
    else:
        digits = re.sub(r"\D", "", raw)
        return int(digits) if digits else None
    try:
        return int(float(raw.replace(",", ".")) * mult)
    except ValueError:
        return None


def parse_duration(s):
    """'12:34' -> 754 секунд."""
    if not s or not re.fullmatch(r"[\d:]+", s.strip()):
        return None
    total = 0
    for p in s.split(":"):
        total = total * 60 + int(p)
    return total


def _first_text(node):
    if isinstance(node, str):
        return node
    if isinstance(node, dict):
        if "simpleText" in node:
            return node["simpleText"]
        return "".join(r.get("text", "") for r in node.get("runs") or []) or None
    return None


def _thumb_url(node):
    for t in _walk(node, "thumbnails", []):
        if t:
            return t[-1].get("url")
    return None


def _first_uc(node):
    """Первый browseId канала внутри блока. Структура блоков меняется, путь искать смысла нет."""
    for bid in _walk(node, "browseId", []):
        if isinstance(bid, str) and bid.startswith("UC"):
            return bid
    return None


def _from_video_renderer(v):
    vid = v.get("videoId")
    if not vid:
        return None
    runs = (v.get("ownerText") or v.get("longBylineText") or {}).get("runs") or [{}]
    ch = runs[0]
    return {
        "video_id": vid,
        "title": _first_text(v.get("title")),
        "channel_id": ((ch.get("navigationEndpoint") or {}).get("browseEndpoint") or {}).get("browseId")
                      or _first_uc(v),
        "channel_title": ch.get("text"),
        "views": parse_count(_first_text(v.get("viewCountText"))
                             or _first_text(v.get("shortViewCountText"))),
        "published_text": _first_text(v.get("publishedTimeText")),
        "duration_s": parse_duration(_first_text(v.get("lengthText"))),
        "is_short": "reelWatchEndpoint" in json.dumps(v.get("navigationEndpoint") or {}),
        "thumbnail": _thumb_url(v),
    }


def _from_lockup(l, channel_id=None, channel_title=None):
    vid = l.get("contentId")
    if not vid:
        return None
    meta = _walk(l.get("metadata") or {}, "lockupMetadataViewModel", [])
    meta = meta[0] if meta else {}
    title = (meta.get("title") or {}).get("content")
    parts = []
    for row in _walk(meta, "metadataRows", []):
        for r in (row if isinstance(row, list) else [row]) or []:
            for part in (r or {}).get("metadataParts") or []:
                txt = (part.get("text") or {}).get("content")
                if txt:
                    parts.append(txt)
    views = next((parse_count(p) for p in parts
                  if "просмотр" in p.lower() or "view" in p.lower()), None)
    published = next((p for p in parts if re.search(r"назад|ago", p)), None)
    ch_id, ch_name = channel_id, channel_title
    if not ch_id:
        ch_id = _first_uc(l)
    if not ch_name and parts:
        ch_name = parts[-1] if len(parts) > 2 else None
    dur = None
    for badge in _walk(l, "thumbnailBadgeViewModel", []):
        dur = dur or parse_duration((badge or {}).get("text"))
    return {
        "video_id": vid,
        "title": title,
        "channel_id": ch_id,
        "channel_title": ch_name,
        "views": views,
        "published_text": published,
        "duration_s": dur,
        "is_short": "SHORTS" in str(l.get("contentType", "")),
        "thumbnail": _thumb_url(l),
    }


def _from_shorts(s):
    ids = _walk(s.get("onTap") or {}, "videoId", [])
    if not ids:
        return None
    vid = ids[0]
    meta = s.get("overlayMetadata") or {}
    title = ((meta.get("primaryText") or {}).get("content")
             or (s.get("accessibilityText") or "").split(",")[0] or None)
    views_text = ((meta.get("secondaryText") or {}).get("content")
                  or s.get("accessibilityText"))
    return {
        "video_id": vid,
        "title": title,
        "channel_id": None,
        "channel_title": None,
        "views": parse_count(views_text),
        "published_text": None,
        "duration_s": None,
        "is_short": True,
        "thumbnail": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
    }


def _extract(data, channel_id=None, channel_title=None):
    """Видео из ответа в любом из форматов, дедуп по video_id."""
    out, seen = [], set()
    for v in _walk(data, "videoRenderer", []):
        item = _from_video_renderer(v)
        if item and item["video_id"] not in seen:
            seen.add(item["video_id"])
            out.append(item)
    for l in _walk(data, "lockupViewModel", []):
        item = _from_lockup(l, channel_id, channel_title)
        if item and item["video_id"] not in seen and item.get("title"):
            seen.add(item["video_id"])
            out.append(item)
    for s in _walk(data, "shortsLockupViewModel", []):
        item = _from_shorts(s)
        if item and item["video_id"] not in seen and item.get("title"):
            seen.add(item["video_id"])
            out.append(item)
    return out


def _paginate(payload, pages, path="search", hl="ru", gl="RU", **kw):
    """Листаем выдачу. Токенов продолжения в ответе несколько (полки Shorts, уточнения),
    поэтому берём не первый, а тот, что реально дал новые ролики."""
    data = _post(path, payload, hl=hl, gl=gl)
    out, seen = [], set()
    for _ in range(pages):
        for item in _extract(data, **kw):
            if item["video_id"] not in seen:
                seen.add(item["video_id"])
                out.append(item)
        tokens = _walk(data, "continuationCommand", [])
        if not tokens:
            break
        best, best_new = None, -1
        for t in tokens[:3]:
            try:
                cand = _post(path, {"continuation": t["token"]}, hl=hl, gl=gl)
            except Exception:
                continue
            fresh = sum(1 for i in _extract(cand, **kw) if i["video_id"] not in seen)
            if fresh > best_new:
                best, best_new = cand, fresh
        if not best or best_new <= 0:
            break
        data = best
    return out


def _enrich_shorts(rows):
    """У Shorts в выдаче нет канала и даты, забираем их из player параллельно."""
    shorts = [r for r in rows if r.get("is_short") and not r.get("channel_id")]
    def details(row):
        try:
            return video_details(row["video_id"])
        except Exception:
            return {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        found = list(ex.map(details, shorts))
    for row, det in zip(shorts, found):
        if not det:
            continue
        for key in ("channel_id", "channel_title", "published_at", "duration_s"):
            if det.get(key) is not None:
                row[key] = det[key]
    return rows


def search(query, pages=1, params=None, hl="ru", gl="RU"):
    payload = {"query": query}
    if params:
        payload["params"] = params
    return _enrich_shorts(_paginate(payload, pages, hl=hl, gl=gl))


CHANNELS_PARAMS = "EgIQAg%3D%3D"    # фильтр выдачи: только каналы


def _from_channel_renderer(x):
    """Канал из выдачи. YouTube кладёт подписчиков в videoCountText, а в subscriberCountText — ник."""
    title = (x.get("title") or {}).get("simpleText") or ""
    subs_text = (x.get("videoCountText") or {}).get("simpleText") or ""
    handle = (x.get("subscriberCountText") or {}).get("simpleText") or ""
    desc = "".join(r.get("text", "") for r in
                   ((x.get("descriptionSnippet") or {}).get("runs") or []))
    thumbs = ((x.get("thumbnail") or {}).get("thumbnails") or [])
    return {
        "channel_id": x.get("channelId"),
        "title": title,
        "subs": parse_count(subs_text) if subs_text else None,
        "subs_text": subs_text,
        "handle": handle,
        "description": desc,
        "avatar": ("https:" + thumbs[0]["url"]) if thumbs and thumbs[0].get("url", "").startswith("//") else (thumbs[0].get("url") if thumbs else None),
    }


def search_channels(query, pages=1, hl="ru", gl="RU"):
    """Каналы по запросу, без видео."""
    data = _post("search", {"query": query, "params": CHANNELS_PARAMS}, hl=hl, gl=gl)
    out, seen = [], set()
    for _ in range(pages):
        for x in _walk(data, "channelRenderer", []):
            item = _from_channel_renderer(x)
            if item["channel_id"] and item["channel_id"] not in seen:
                seen.add(item["channel_id"])
                out.append(item)
        tokens = _walk(data, "continuationCommand", [])
        if not tokens:
            break
        try:
            data = _post("search", {"continuation": tokens[0]["token"]}, hl=hl, gl=gl)
        except Exception:
            break
    return out


def channel_videos(channel_id, pages=1, shorts=False):
    """Свежие ролики канала, новые сверху."""
    return _paginate({"browseId": channel_id, "params": TAB_SHORTS if shorts else TAB_VIDEOS},
                     pages, path="browse", channel_id=channel_id)


def video_details(video_id):
    """Точное время публикации и длина. Отдаётся даже при заблокированном плеере."""
    d = _post("player", {"videoId": video_id})
    mf = ((d or {}).get("microformat") or {}).get("playerMicroformatRenderer") or {}
    published = mf.get("publishDate") or mf.get("uploadDate")
    if published:
        try:
            dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            published = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    return {
        "video_id": video_id,
        "published_at": published,
        "duration_s": int(mf["lengthSeconds"]) if str(mf.get("lengthSeconds", "")).isdigit() else None,
        "title": (mf.get("title") or {}).get("simpleText"),
        "channel_id": mf.get("externalChannelId"),
        "channel_title": mf.get("ownerChannelName"),
        "views": mf.get("viewCount"),
    }


def suggest(seed, hl="ru", gl="RU"):
    """Подсказки YouTube по запросу. Порядок отражает популярность, объёма в цифрах тут нет."""
    url = ("https://suggestqueries.google.com/complete/search?client=youtube&ds=yt"
           f"&hl={hl}&gl={gl}&q=" + urllib.parse.quote(seed))
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    raw = _request(url)
    start, end = raw.find("["), raw.rfind("]")
    if start < 0 or end < 0:
        return []
    data = json.loads(raw[start:end + 1])
    return [x[0] for x in data[1] if x and x[0]]


YTDLP = os.environ.get("YTDLP", "/usr/local/bin/yt-dlp")


def transcript(video_id, lang="ru", tmpdir=None):
    """Субтитры ролика через yt-dlp: ручные на русском, иначе авто-распознавание.

    Напрямую timedtext больше не отдаёт текст: YouTube требует подпись, которую
    считает страница. yt-dlp умеет её получить, поэтому ходим через него.
    """
    work = tempfile.mkdtemp(prefix="subs_", dir=tmpdir)
    try:
        cmd = [YTDLP, "--skip-download", "--write-subs", "--write-auto-subs",
               "--sub-langs", f"{lang}.*", "--sub-format", "json3",
               "--no-warnings", "--no-playlist", "--retries", "2",
               "-o", os.path.join(work, "%(id)s.%(ext)s"),
               f"https://www.youtube.com/watch?v={video_id}"]
        subprocess.run(cmd, capture_output=True, timeout=90, check=False)
        files = sorted(glob.glob(os.path.join(work, "*.json3")))
        if not files:
            return {"segments": [], "text": "", "lang": None, "auto": None}
        # ручная дорожка весит меньше имени (без -orig), берём её первой
        files.sort(key=lambda f: ("-orig" in f, len(f)))
        with open(files[0], encoding="utf-8") as f:
            data = json.load(f)
        segments = []
        for ev in data.get("events") or []:
            if not ev.get("segs"):
                continue
            text = "".join(seg.get("utf8", "") for seg in ev["segs"]).strip()
            if text:
                segments.append({"t": int((ev.get("tStartMs") or 0) / 1000), "text": text})
        return {"segments": segments, "text": " ".join(s["text"] for s in segments),
                "lang": lang, "auto": "-orig" in files[0]}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def channel_branding(channel_id):
    """Название, описание, ключевые слова и аватар со страницы канала.

    Баннер новый интерфейс не отдаёт ни в HTML, ни в browse, поэтому его здесь нет.
    """
    import html as htmllib
    url = f"https://www.youtube.com/channel/{channel_id}/about?hl=ru"
    try:
        page = _request(url)
    except Exception:
        return {}
    def meta(pattern):
        m = re.search(pattern, page)
        return htmllib.unescape(m.group(1)).strip() if m else None
    return {
        "title": meta(r'<meta property="og:title" content="([^"]*)"'),
        "description": meta(r'<meta property="og:description" content="([^"]*)"'),
        "keywords": meta(r'<meta name="keywords" content="([^"]*)"'),
        "avatar": meta(r'"avatar":\{"thumbnails":\[\{"url":"([^"]+)"'),
    }


def channel_rss(channel_id):
    """15 последних роликов с точным временем и просмотрами. Один маленький запрос вместо N тяжёлых."""
    try:
        xml = _request(f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}")
    except Exception:
        return []
    out = []
    for entry in re.findall(r"<entry>(.*?)</entry>", xml, re.S):
        vid = re.search(r"<yt:videoId>([^<]+)", entry)
        pub = re.search(r"<published>([^<]+)", entry)
        views = re.search(r'<media:statistics views="(\d+)"', entry)
        title = re.search(r"<title>([^<]*)", entry)
        if not vid:
            continue
        out.append({
            "video_id": vid.group(1),
            "published_at": pub.group(1) if pub else None,
            "views": int(views.group(1)) if views else None,
            "title": title.group(1) if title else None,
        })
    return out


def resolve_channel(value):
    """'UC...' | '@handle' | ссылка на канал -> channel_id."""
    if re.fullmatch(r"UC[\w-]{22}", value or ""):
        return value
    url = value if value.startswith("http") else \
        "https://www.youtube.com/" + (value if value.startswith("@") else "@" + value)
    html = _request(url)
    m = re.search(r'"channelId":"(UC[\w-]{22})"', html) \
        or re.search(r'"externalId":"(UC[\w-]{22})"', html)
    return m.group(1) if m else None


def channel_stats(channel_id):
    """Подписчики, суммарные просмотры, дата регистрации. ~3 МБ, кэшировать на сутки."""
    html = _request(f"https://www.youtube.com/channel/{channel_id}/about")

    def grab(name):
        m = re.search(r'"%s":"([^"]*)"' % name, html)
        return m.group(1) if m else None

    title = re.search(r"<title>([^<]*)", html)
    return {
        "channel_id": channel_id,
        "title": title.group(1).replace(" - YouTube", "") if title else None,
        "subs": parse_count(grab("subscriberCountText")),
        "total_views": parse_count(grab("viewCountText")),
        "created_text": grab("joinedDateText"),
    }


if __name__ == "__main__":
    assert parse_count("13 228 просмотров") == 13228
    assert parse_count("1,2 млн просмотров") == 1200000
    assert parse_count("333 тыс. подписчиков") == 333000
    assert parse_count("36 320 130 просмотров") == 36320130
    assert parse_duration("12:34") == 754

    rows = search("roblox истории", pages=2)
    assert len(rows) > 15, len(rows)
    assert all(r["video_id"] and r["title"] for r in rows)

    ch = rows[0]["channel_id"] or "UCDzGdB9TTgFm8jRXn1tBdoA"
    ups = channel_videos(ch, pages=1)
    assert ups, "канал не отдал ролики"
    det = video_details(ups[0]["video_id"])
    assert det["published_at"], "нет точного времени публикации"
    st = channel_stats(ch)
    assert st["subs"], f"нет подписчиков: {st}"
    print(f"ok: поиск {len(rows)}, канал {ch}, роликов {len(ups)}, "
          f"подписчиков {st['subs']}, публикация {det['published_at']}")
