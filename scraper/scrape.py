"""Projde zdroje ze sources.yaml (+ soubory ve složce pdf/) a uloží do
docs/data/events.json dvě věci:
  * events – akce s datem (koncerty, trhy, promítání v kině…)
  * places – místa s otvírací dobou (bazény, sauny, lezecké stěny, areály…)

U každé stránky:
  1. vezme strukturovaná data schema.org/Event, pokud je stránka má,
  2. text stránky, odkazovaná PDF a obrázky (plakáty) pošle Claudovi,
     který umí číst i naskenovaná PDF a fotky letáků.
Odpovědi Clauda se ukládají do scraper/cache.json podle obsahu, takže co se
od minula nezměnilo, se znovu neplatí.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import requests
import yaml
from bs4 import BeautifulSoup
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent
SOURCES_FILE = ROOT / "sources.yaml"
CFG = yaml.safe_load(SOURCES_FILE.read_text(encoding="utf-8")) or {}
SETTINGS = CFG.get("settings") or {}
TOWNS = json.loads((ROOT / "docs/data/towns.json").read_text(encoding="utf-8"))
OUT = ROOT / "docs/data/events.json"
CACHE_FILE = ROOT / "scraper/cache.json"
FILES_DIR = ROOT / "pdf"

TODAY = dt.date.today()
DAYS_AHEAD = int(SETTINGS.get("days_ahead", 120))
# Kdo čte weby: "github" = GitHub Models (zdarma, bez klíče, ~150 dotazů denně),
# "anthropic" = Claude přes placený klíč ANTHROPIC_API_KEY.
PROVIDER = str(SETTINGS.get("provider") or ("anthropic" if os.environ.get("ANTHROPIC_API_KEY") else "github")).lower()
_m = str(SETTINGS.get("model") or "")
if PROVIDER == "github":
    MODEL = _m if "/" in _m else "openai/gpt-4.1-mini"
    MODEL_FALLBACKS = [MODEL, "openai/gpt-4.1-mini", "openai/gpt-4o-mini", "openai/gpt-4.1-nano"]
else:
    MODEL = _m if _m and "/" not in _m else "claude-haiku-5-5"
    MODEL_FALLBACKS = [MODEL]
MAX_CHUNKS = int(SETTINGS.get("max_chunks", 6))
MAX_PDFS = int(SETTINGS.get("max_pdfs", 3))
MAX_IMAGES = int(SETTINGS.get("max_images", 6))
MAX_LINKS = int(SETTINGS.get("max_links", 4))
MAX_DEPTH = int(SETTINGS.get("max_depth", 3))
MAX_PAGES = int(SETTINGS.get("max_pages", 15))
MAX_NEXT = int(SETTINGS.get("max_next_pages", 10))
CHUNK = 20000 if PROVIDER == "anthropic" else 9000  # GitHub Models mají menší limit délky dotazu

# Značky, které přiděluje Claude (seznam se dá změnit v sources.yaml → settings.tags).
# Denní dobu (dopoledne / přes den / večer) počítá aplikace sama z času a otvírací doby.
DEFAULT_TAGS = ["ve dvou", "více lidí", "s dětmi", "venku", "uvnitř", "zdarma", "aktivně", "v klidu"]
TAGS = [str(t) for t in (SETTINGS.get("tags") or DEFAULT_TAGS)]
EVENT_CATS = ["hudba", "divadlo", "film", "výstava", "víno a gastro", "trhy", "sport",
              "pro děti", "festival", "přednáška", "ostatní"]
PLACE_CATS = ["bazén", "sauna a wellness", "lezecká stěna", "sportovní areál", "fitness",
              "kino", "zábavní park", "bowling a zábava", "muzeum a galerie",
              "zoo a příroda", "jiné"]
DAYS = ["po", "ut", "st", "ct", "pa", "so", "ne"]
HINT = re.compile(r"akc|kultur|program|plakat|plakát|pozvank|pozvánk|zpravodaj|kalendar|"
                  r"kalendář|leták|letak|rozpis|otev|provoz|cenik|ceník|hodin|event|kino",
                  re.I)
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; AkceBrnoBot/1.0; osobni kalendar akci)",
           "Accept-Language": "cs,en;q=0.5"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
IMG_EXT = ("jpg", "jpeg", "png", "webp", "gif")


def norm(s) -> str:
    s = unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s.lower()).strip()


TOWN_INDEX = {norm(k): v for k, v in TOWNS.items()}


def log(*a):
    print(*a, flush=True)


def ext(url: str) -> str:
    return urlparse(url).path.lower().rsplit(".", 1)[-1]


# ---------- stahování ----------

def fetch(url: str) -> requests.Response:
    r = requests.get(url, headers=HEADERS, timeout=45)
    r.raise_for_status()
    return r


def kind_of(data: bytes, ctype: str, url: str) -> str:
    ctype = (ctype or "").lower()
    if data[:4] == b"%PDF" or "pdf" in ctype:
        return "pdf"
    if ctype.startswith("image/") or ext(url) in IMG_EXT:
        return "image"
    return "html"


def img_mime(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"GIF8":
        return "image/gif"
    return None


def html_text(soup: BeautifulSoup, base: str) -> str:
    for t in soup(["script", "style", "noscript", "svg", "iframe", "template"]):
        t.decompose()
    for a in soup.find_all("a", href=True):
        txt = a.get_text(" ", strip=True)
        href = urljoin(base, a["href"])
        if href.startswith("http") and len(txt) > 2:
            a.append(f" [{href}]")
    text = soup.get_text("\n")
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


LINK_LABEL: dict[str, str] = {}  # adresa PDF/obrázku -> text odkazu nebo popisek


def find_pdfs(soup: BeautifulSoup, base: str, src: dict) -> list[str]:
    """Odkazy na PDF, které vypadají jako program, plakát, zpravodaj, ceník…"""
    match = src.get("pdf_match")
    links = []
    for a in soup.find_all("a", href=True):
        h = urljoin(base, a["href"])
        if ext(h) != "pdf" and ".pdf" not in h.lower():
            continue
        if h in links:
            continue
        label = a.get_text(" ", strip=True) + " " + h
        if (match and match in h) or (not match and (src.get("all_pdfs") or HINT.search(label))):
            links.append(h)
            LINK_LABEL[h] = a.get_text(" ", strip=True)[:150]
    return links[: int(src.get("max_pdfs", MAX_PDFS))]


# Odkazy, které vedou na stránky s akcemi nebo otvírací dobou. Silná slova mají přednost.
LINK_STRONG = re.compile(r"kalend|akce|akcí|udalost|událost|pozvank|pozvánk|plakat|plakát|"
                         r"co se (d[eě]je|chystá)|program|kulturn[ií] (život|akce|kalendář)|events?\b|"
                         r"otev[ií]rac[ií]|provozn[ií] doba|rozpis|rozvrh", re.I)
LINK_WEAK = re.compile(r"kultur|aktualit|novinky|zpravodaj|zpravodaj|spolk|sport|volný čas|"
                       r"volny cas|turist|ceník|cenik|kino|bazén|bazen|koupali|sauna|wellness", re.I)
LINK_SKIP = re.compile(r"mailto:|tel:|javascript:|#$|login|prihlas|přihlás|gdpr|cookie|"
                       r"facebook\.com|instagram\.com|youtube\.com|twitter\.com|x\.com/|"
                       r"\.(pdf|jpe?g|png|webp|gif|docx?|xlsx?|zip)(\?|$)", re.I)


# ---------- stránkování (další strana výpisu) ----------
PAGE_PARAMS = ("page", "stranka", "strana", "str", "p", "pg", "paged", "pagenum", "list", "start", "offset")
NEXT_TEXT = re.compile(r"^(další|dalsi|následující|nasledujici|další strana|další stránka|další akce|"
                       r"další události|zobrazit další|načíst další|next|next page|older events|"
                       r"»|›|>|>>|→)\W*$", re.I)


def page_number(url: str) -> int:
    q = parse_qs(urlparse(url).query)
    for k in PAGE_PARAMS:
        if k in q and q[k][0].isdigit():
            return int(q[k][0])
    m = re.search(r"/(?:page|strana|stranka)[/-](\d+)/?$", urlparse(url).path)
    return int(m[1]) if m else 1


def find_next(soup: BeautifulSoup, base: str) -> str | None:
    """Odkaz na další stranu výpisu: rel="next", tlačítko „Další“ / „»“,
    nebo číslo o jedna vyšší než aktuální strana."""
    host = urlparse(base).netloc
    ok = lambda h: h.startswith("http") and urlparse(h).netloc == host and h.split("#")[0] != base.split("#")[0]
    for t in soup.find_all(["a", "link"], rel=True, href=True):
        rel = t.get("rel") if isinstance(t.get("rel"), list) else [t.get("rel")]
        if "next" in [str(r).lower() for r in rel]:
            h = urljoin(base, t["href"])
            if ok(h):
                return h
    nxt = str(page_number(base) + 1)
    by_num = None
    for a in soup.find_all("a", href=True):
        h = urljoin(base, a["href"])
        if not ok(h):
            continue
        txt = a.get_text(" ", strip=True)
        label = " ".join([txt, a.get("aria-label") or "", a.get("title") or ""]).strip()
        cls = " ".join(a.get("class") or []) + " " + " ".join(a.parent.get("class") or [])
        if NEXT_TEXT.match(txt) or re.search(r"další stran|dalsi stran|next page|^next$", label, re.I) \
                or (re.search(r"\bnext\b|dalsi|další", cls, re.I) and not txt.isdigit()):
            if not re.search(r"předchozí|predchozi|prev|zpět|starší|«|‹", label, re.I):
                return h
        if txt == nxt and page_number(h) == int(nxt):
            by_num = by_num or h
    return by_num


def find_subpages(soup: BeautifulSoup, base: str, src: dict, min_score: int = 1) -> list[str]:
    """Najde na stránce odkazy jako „Akce“, „Kalendář akcí“, „Kultura“, „Otevírací doba“
    vedoucí na stejný web a vrátí nejslibnější z nich."""
    host = urlparse(base).netloc.removeprefix("www.")
    scored = {}
    for a in soup.find_all("a", href=True):
        h = urljoin(base, a["href"]).split("#")[0]
        if not h.startswith("http") or LINK_SKIP.search(h) or h.rstrip("/") == base.split("#")[0].rstrip("/"):
            continue
        if urlparse(h).netloc.removeprefix("www.") != host:
            continue
        # odkazy stránkování (jiná strana téhož výpisu) řeší find_next, ne podstránky
        if urlparse(h).path.rstrip("/") == urlparse(base).path.rstrip("/") \
                or re.search(r"/(page|strana|stranka)[/-]\d+/?$", urlparse(h).path) \
                or a.get_text(strip=True).isdigit():
            continue
        label = " ".join([a.get_text(" ", strip=True), a.get("title") or "", urlparse(h).path.replace("-", " ").replace("_", " ")])
        score = 3 * len(LINK_STRONG.findall(label)) + len(LINK_WEAK.findall(label))
        if score >= min_score and len(a.get_text(strip=True)) < 80:  # dlouhé texty = články, ne menu
            scored[h] = max(scored.get(h, 0), score)
    # víc bodů napřed; při shodě kratší adresa (položka menu) před detailem akce
    best = sorted(scored, key=lambda u: (-scored[u], urlparse(u).path.count("/"), len(u)))
    return best[: int(src.get("max_links", MAX_LINKS))]


def find_images(soup: BeautifulSoup, base: str, src: dict) -> list[str]:
    """Obrázky, které můžou být plakáty nebo rozpisy (velké obrázky v obsahu,
    odkazy na obrázky v galeriích). images: true = vzít všechny velké obrázky."""
    if src.get("images") is False:
        return []
    cands = []
    for a in soup.find_all("a", href=True):
        h = urljoin(base, a["href"])
        if ext(h) in IMG_EXT:
            cands.append((h, a.get_text(" ", strip=True) + " " + (a.get("title") or "")))
    for im in soup.find_all("img"):
        s = im.get("data-src") or im.get("src") or ""
        if not s or s.startswith("data:"):
            continue
        h = urljoin(base, s)
        if re.search(r"logo|icon|ikon|banner|sprite|avatar|flag|vlajk|erb|thumb", h, re.I):
            continue
        w = re.sub(r"\D", "", str(im.get("width") or ""))
        if w and int(w) < 300:
            continue
        cands.append((h, (im.get("alt") or "") + " " + (im.get("title") or "")))
    out = []
    for h, label in cands:
        if h not in out and (src.get("images") is True or HINT.search(label + " " + h)):
            out.append(h)
            LINK_LABEL[h] = label.strip()[:150]
    return out[: int(src.get("max_images", MAX_IMAGES))]


# ---------- schema.org Event (JSON-LD) ----------

def walk(o):
    if isinstance(o, list):
        for x in o:
            yield from walk(x)
    elif isinstance(o, dict):
        yield o
        for v in o.values():
            if isinstance(v, (list, dict)):
                yield from walk(v)


def jsonld_events(soup: BeautifulSoup, base: str) -> list[dict]:
    out = []
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "")
        except Exception:
            continue
        for o in walk(data):
            t = o.get("@type")
            types = t if isinstance(t, list) else [t]
            if not any(isinstance(x, str) and x.endswith("Event") for x in types):
                continue
            loc = o.get("location") or {}
            if isinstance(loc, list):
                loc = loc[0] if loc else {}
            loc = loc if isinstance(loc, dict) else {}
            addr = loc.get("address") if isinstance(loc.get("address"), dict) else {}
            geo = loc.get("geo") if isinstance(loc.get("geo"), dict) else {}
            start, end = str(o.get("startDate") or ""), str(o.get("endDate") or "")
            out.append({
                "title": o.get("name"), "date_start": start[:10], "date_end": end[:10] or None,
                "time": start[11:16] if len(start) >= 16 else None,
                "town": addr.get("addressLocality"), "venue": loc.get("name"),
                "lat": geo.get("latitude"), "lon": geo.get("longitude"),
                "description": re.sub(r"<[^>]+>", "", str(o.get("description") or ""))[:240] or None,
                "url": urljoin(base, o["url"]) if isinstance(o.get("url"), str) else None,
            })
    return out


# ---------- Claude ----------

_client = None


def claude():
    global _client
    if _client is None and os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic
        _client = anthropic.Anthropic()
    return _client


try:
    CACHE = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
except Exception:
    CACHE = {}
USED: set[str] = set()
CLAUDE_ERRORS: list[str] = []  # chyby Clauda během aktuálního zdroje – ukážou se v aplikaci
EMPTY = {"events": [], "places": []}


def prompt_for(what: str, src: dict, context: str = "") -> str:
    town = src.get("town")
    town_rule = (f"Když akce nebo místo obec neuvádí, je to obec {town}." if town
                 else "Když obec nelze zjistit, dej town, lat i lon null.")
    return f"""Jsi pečlivý pomocník, který z podkladů vytahuje akce a místa pro volný čas. Dnes je {TODAY.isoformat()}.
Zdroj: {src['name']} ({src.get('url') or 'soubor'}). Podklad: {what}.
{("Souvislosti k podkladu: " + context) if context else ""}

Vrať POUZE JSON objekt (žádný další text) {{"events":[...],"places":[...]}}.

events = konkrétní akce s datem. Objekt:
{{"title":"název","date_start":"YYYY-MM-DD","date_end":"YYYY-MM-DD nebo null","time":"HH:MM nebo null","town":"obec","venue":"místo konání nebo null","lat":číslo nebo null,"lon":číslo nebo null,"category":"jedna z: {', '.join(EVENT_CATS)}","description":"max 160 znaků česky","url":"odkaz na detail, pokud je v textu v hranatých závorkách, jinak null","price":"vstupné nebo null","tags":["značky ze seznamu"]}}

places = zařízení s otvírací dobou (bazén, sauna, lezecká stěna, sportovní areál, kino, zábavní park, muzeum…). Uveď místo JEN když podklad uvádí jeho otvírací dobu. Objekt:
{{"name":"název","category":"jedna z: {', '.join(PLACE_CATS)}","town":"obec","address":"adresa nebo null","lat":číslo nebo null,"lon":číslo nebo null,"hours":{{"po":"9:00–21:00","ut":"…","st":"…","ct":"…","pa":"…","so":"…","ne":"…"}},"closures":[{{"from":"YYYY-MM-DD","to":"YYYY-MM-DD","note":"důvod"}}],"note":"max 160 znaků: co tam jde dělat, omezení, sezóna","price":"stručně ceny nebo null","url":"odkaz nebo null","tags":["značky ze seznamu"]}}
V hours použij "zavřeno" pro zavřený den, víc časových úseků odděl čárkou, neznámý den dej null.

Jak určit datum (důležité):
- Datum hledej všude: v nadpisu, v textu, v patičce plakátu, ve slovních tvarech („v sobotu 14. prosince“, „o víkendu 3.–4. 1.“, „14/12“), i v souvislostech výše (text odkazu, název souboru, název stránky).
- Chybí-li rok, vezmi ho z názvu souboru, textu odkazu nebo data zveřejnění; jinak použij nejbližší budoucí výskyt vůči dnešku. Sedí-li uvedený den v týdnu jen k jednomu roku, použij ten.
- Je-li uveden jen den v týdnu („každou středu“, „v pátek“), rozepiš nejbližší termíny jen tehdy, když je jasné období (měsíc, sezóna); jinak akci vynech.
- Vícedenní akce má date_start a date_end. Datum, které jen tipuješ, nepiš – takovou akci vynech.
Značky (tags): ke každé akci i místu vyber VŠECHNY sedící z tohoto seznamu a žádné jiné: {', '.join(TAGS)}.
Význam: „ve dvou“ = hodí se pro pár (rande, výlet ve dvou); „více lidí“ = vhodné pro partu či skupinu (hry, festival, bowling); „s dětmi“ = vhodné i pro děti; „venku“ / „uvnitř“ podle toho, kde se koná; „zdarma“ jen když je výslovně vstup zdarma; „aktivně“ = sport a pohyb; „v klidu“ = odpočinek, wellness, výstava, koncert vážné hudby. Když si nejsi jistý, značku nedávej.

Další pravidla: lat/lon jsou přibližné souřadnice místa či obce (WGS84). {town_rule} Brněnské městské části piš jako town (např. Brno-Líšeň). Opakované akce rozepiš do jednotlivých termínů (nejvýš 20 na akci), u kina každé promítání (nejvýš 60 celkem). Nic si nevymýšlej; čti pozorně i text na obrázcích a plakátech. Když nic nenajdeš, vrať {{"events":[],"places":[]}}."""


RATE_LIMITED = False  # denní limit zdarma vyčerpán – dál už se dnes nečte


def friendly(status: int, text: str) -> str:
    t = text.lower()
    if "credit balance" in t:
        return "na účtu console.anthropic.com došel kredit (Billing)"
    if status == 429 or "rate limit" in t or "ratelimit" in t:
        return "denní limit dotazů zdarma je vyčerpaný – zbytek se načte při dalším běhu"
    if PROVIDER == "github" and status in (401, 403):
        return "chybí oprávnění „models: read“ v .github/workflows/update.yml (permissions) nebo GITHUB_TOKEN v env"
    if status in (401, 403) or "authentication" in t:
        return "klíč ANTHROPIC_API_KEY je neplatný – vytvoř nový"
    if status == 413 or "too large" in t or "tokens_limit" in t or "max size" in t:
        return "kus textu byl pro bezplatný model moc dlouhý"
    return text[:160]


def call_github(blocks: list[dict], prompt: str) -> str:
    """GitHub Models (OpenAI-kompatibilní API) – v GitHub Actions stačí GITHUB_TOKEN s models: read."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise ApiError(401, "chybí GITHUB_TOKEN")
    content = []
    for b in blocks:
        if b["type"] == "text":
            content.append({"type": "text", "text": b["text"]})
        elif b["type"] == "image":
            content.append({"type": "image_url", "image_url": {
                "url": f"data:{b['source']['media_type']};base64,{b['source']['data']}", "detail": "high"}})
    content.append({"type": "text", "text": prompt})
    last = None
    for model in dict.fromkeys(MODEL_FALLBACKS):
        r = requests.post("https://models.github.ai/inference/chat/completions", timeout=120,
                          headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                   "Accept": "application/vnd.github+json"},
                          json={"model": model, "max_tokens": 4000, "temperature": 0,
                                "messages": [{"role": "user", "content": content}]})
        if r.ok:
            return r.json()["choices"][0]["message"]["content"] or ""
        last = ApiError(r.status_code, r.text[:400])
        if r.status_code in (400, 404) and ("model" in r.text.lower() and ("unknown" in r.text.lower() or "not found" in r.text.lower() or "unavailable" in r.text.lower())):
            log(f"   ! model {model} není k dispozici, zkouším další")
            continue
        break
    raise last


def call_anthropic(blocks: list[dict], prompt: str) -> str:
    c = claude()
    if c is None:
        raise ApiError(401, "chybí klíč ANTHROPIC_API_KEY (Settings → Secrets and variables → Actions)")
    try:
        msg = c.messages.create(model=MODEL, max_tokens=12000, messages=[{
            "role": "user", "content": blocks + [{"type": "text", "text": prompt}]}])
    except Exception as e:
        raise ApiError(getattr(e, "status_code", 500) or 500, str(e)[:400])
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


class ApiError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(f"{status}: {text}")
        self.status, self.text = status, text


def ask(blocks: list[dict], what: str, src: dict, material: bytes, context: str = "") -> dict:
    global RATE_LIMITED
    key = hashlib.sha256(MODEL.encode() + str(src.get("town")).encode() + ",".join(TAGS).encode()
                         + context.encode() + material).hexdigest()[:24]
    USED.add(key)
    if key in CACHE:
        return CACHE[key]["r"]
    if RATE_LIMITED:
        return dict(events=[], places=[])
    log(f"   {'GitHub Models' if PROVIDER == 'github' else 'Claude'} čte: {what}")
    raw = None
    for attempt in range(3):
        try:
            raw = (call_github if PROVIDER == "github" else call_anthropic)(
                blocks, prompt_for(what, src, context))
            break
        except ApiError as e:
            log(f"   ! chyba modelu: {e}")
            CLAUDE_ERRORS.append(friendly(e.status, e.text))
            if e.status == 429 and attempt == 0 and "per minute" in e.text.lower():
                time.sleep(65)  # minutový limit – chvíli počkat
                continue
            if e.status == 429:
                RATE_LIMITED = True
                break
            if e.status in (400, 401, 403, 404, 413):
                break
            time.sleep(10 * (attempt + 1))
        except Exception as e:
            log(f"   ! chyba spojení: {e}")
            time.sleep(10 * (attempt + 1))
    if raw is None:
        return dict(events=[], places=[])
    a, b = raw.find("{"), raw.rfind("}")
    try:
        r = json.loads(raw[a:b + 1]) if a >= 0 and b > a else {}
    except json.JSONDecodeError:
        r = {}
    r = {"events": [x for x in r.get("events") or [] if isinstance(x, dict)],
         "places": [x for x in r.get("places") or [] if isinstance(x, dict)]}
    CACHE[key] = {"date": TODAY.isoformat(), "r": r}
    return r


def read_text(text: str, src: dict, what: str) -> dict:
    out = dict(events=[], places=[])
    chunks = [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)][:MAX_CHUNKS]
    for i, ch in enumerate(chunks):
        label = f"{what} (část {i + 1}/{len(chunks)})" if len(chunks) > 1 else what
        merge(out, ask([{"type": "text", "text": "PODKLAD:\n" + ch}], label, src, ch.encode()))
    return out


def pdf_pages_as_images(data: bytes, max_pages: int) -> list[bytes]:
    import pypdfium2 as pdfium
    doc, out = pdfium.PdfDocument(data), []
    for i in range(min(len(doc), max_pages)):
        img = doc[i].render(scale=1.6).to_pil().convert("RGB")
        img.thumbnail((1600, 1600))
        b = io.BytesIO()
        img.save(b, "JPEG", quality=80)
        out.append(b.getvalue())
    return out


def read_pdf(data: bytes, src: dict, name: str, context: str = "") -> dict:
    """Claude dostane PDF celé. GitHub Models dostanou text; naskenované PDF
    (bez textu) se převede na obrázky stránek a ty se přečtou jako plakáty."""
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = len(reader.pages)
    except Exception:
        reader, pages = None, 0
    if PROVIDER == "github":
        text = "\n\n".join((p.extract_text() or "") for p in reader.pages) if reader else ""
        if pages and len(text.strip()) / max(pages, 1) > 150:
            return read_text(f"[{context}]\n" + text if context else text, src, f"text z PDF {name}")
        out = dict(events=[], places=[])
        try:
            imgs = pdf_pages_as_images(data, int(SETTINGS.get("max_pdf_pages_as_images", 4)))
        except Exception as e:
            log(f"   ! PDF {name} nejde převést na obrázky: {e}")
            return out
        for i, im in enumerate(imgs, 1):
            block = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.b64encode(im).decode()}}
            merge(out, ask([block], f"PDF {name}, strana {i} (naskenovaná)", src, im, context))
        return out
    if len(data) < 30_000_000 and 0 < pages <= 90:
        block = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                "data": base64.b64encode(data).decode()}}
        return ask([block], f"PDF {name}", src, data, context)
    text = "\n\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
    return read_text(f"[{context}]\n" + text if context else text, src, f"text z PDF {name}")


def read_image(data: bytes, src: dict, name: str, context: str = "") -> dict:
    mime = img_mime(data)
    if not mime or len(data) > 4_800_000 or len(data) < 15_000:  # malé = ikonky, velké = limit API
        return dict(events=[], places=[])
    block = {"type": "image", "source": {"type": "base64", "media_type": mime,
                                         "data": base64.b64encode(data).decode()}}
    return ask([block], f"obrázek {name}", src, data, context)


# ---------- úklid ----------

def coords(e: dict):
    try:
        lat, lon = float(e.get("lat")), float(e.get("lon"))
        if 47 < lat < 52 and 12 < lon < 19:
            return round(lat, 4), round(lon, 4)
    except (TypeError, ValueError):
        pass
    t = norm(e.get("town"))
    if t in TOWN_INDEX:
        return tuple(TOWN_INDEX[t])
    if t.startswith("brno"):
        return tuple(TOWNS["Brno"])
    return None, None


def src_url(src):
    return (src.get("url") or "").replace("{page}", "1") or None


def clean_tags(t) -> list[str]:
    t = t if isinstance(t, list) else []
    return [x for x in TAGS if x in t]


def clean_event(e: dict, src: dict) -> dict | None:
    title = str(e.get("title") or "").strip()
    ds = str(e.get("date_start") or "")
    if not title or not DATE_RE.match(ds):
        return None
    de = e.get("date_end")
    de = de if isinstance(de, str) and DATE_RE.match(de) and de > ds else None
    if (dt.date.fromisoformat(de or ds) < TODAY
            or dt.date.fromisoformat(ds) > TODAY + dt.timedelta(days=DAYS_AHEAD)):
        return None
    tm = e.get("time")
    tm = tm if isinstance(tm, str) and re.match(r"^\d{1,2}:\d{2}$", tm) else None
    town = e.get("town") or src.get("town")
    lat, lon = coords({**e, "town": town})
    url = e.get("url")
    return {"id": hashlib.sha1(f"{norm(title)}|{ds}|{tm}|{norm(town)}".encode()).hexdigest()[:12],
            "title": title[:200], "date_start": ds, "date_end": de, "time": tm, "town": town,
            "venue": e.get("venue") or None, "lat": lat, "lon": lon,
            "category": e.get("category") if e.get("category") in EVENT_CATS else "ostatní",
            "description": str(e["description"])[:240] if e.get("description") else None,
            "url": url if isinstance(url, str) and url.startswith("http") else None,
            "price": e.get("price") or None, "tags": clean_tags(e.get("tags")),
            "source": src["name"], "source_url": src_url(src)}


def clean_place(p: dict, src: dict) -> dict | None:
    name = str(p.get("name") or "").strip()
    h = p.get("hours") if isinstance(p.get("hours"), dict) else {}
    hours = {d: (str(h[d]).strip() if h.get(d) else None) for d in DAYS}
    if not name or not any(hours.values()):
        return None
    town = p.get("town") or src.get("town")
    lat, lon = coords({**p, "town": town})
    closures = []
    for c in p.get("closures") or []:
        if isinstance(c, dict) and DATE_RE.match(str(c.get("from") or "")):
            to = c.get("to") if DATE_RE.match(str(c.get("to") or "")) else c["from"]
            if to >= TODAY.isoformat():
                closures.append({"from": c["from"], "to": to, "note": c.get("note")})
    url = p.get("url")
    return {"id": hashlib.sha1(f"{norm(name)}|{norm(town)}".encode()).hexdigest()[:12],
            "name": name[:150], "category": p.get("category") if p.get("category") in PLACE_CATS else "jiné",
            "town": town, "address": p.get("address") or None, "lat": lat, "lon": lon,
            "hours": hours, "closures": closures,
            "note": str(p["note"])[:240] if p.get("note") else None, "price": p.get("price") or None,
            "tags": clean_tags(p.get("tags")),
            "url": url if isinstance(url, str) and url.startswith("http") else src_url(src),
            "source": src["name"], "source_url": src_url(src)}


# ---------- zdroje ----------

def merge(a: dict, b: dict):
    a["events"] += b.get("events", [])
    a["places"] += b.get("places", [])


def file_context(file_url: str, r: requests.Response, page_url: str = "", page_title: str = "") -> str:
    """Co víme o PDF/obrázku mimo jeho obsah – pomáhá určit datum a místo."""
    parts = [f"název souboru „{urlparse(file_url).path.rsplit('/', 1)[-1]}“"]
    if LINK_LABEL.get(file_url):
        parts.append(f"text odkazu „{LINK_LABEL[file_url]}“")
    if page_title:
        parts.append(f"odkázáno ze stránky „{page_title}“ ({page_url})")
    if r.headers.get("last-modified"):
        parts.append(f"soubor naposledy změněn {r.headers['last-modified']}")
    if r.content[:4] == b"%PDF":
        try:
            meta = PdfReader(io.BytesIO(r.content)).metadata or {}
            d = str(meta.get("/CreationDate") or "")
            if re.match(r"D:\d{8}", d):
                parts.append(f"PDF vytvořeno {d[2:6]}-{d[6:8]}-{d[8:10]}")
        except Exception:
            pass
    return "; ".join(parts)


def read_page(url: str, src: dict, depth: int, seen: set) -> tuple[dict, list[str], str | None]:
    """Přečte jednu stránku (i s jejími PDF a plakáty). Vrátí nalezené akce/místa
    a odkazy typu „Akce“ / „Kalendář akcí“, kam se dá jít dál."""
    out = dict(events=[], places=[])
    r = fetch(url)
    k = kind_of(r.content, r.headers.get("content-type", ""), url)
    name = urlparse(url).path.rsplit("/", 1)[-1] or url
    if k == "pdf":
        return read_pdf(r.content, src, name, file_context(url, r)), [], None
    if k == "image":
        return read_image(r.content, src, name, file_context(url, r)), [], None
    if not r.encoding or r.encoding.lower() == "iso-8859-1":
        r.encoding = r.apparent_encoding
    soup = BeautifulSoup(r.text, "html.parser")
    title = (soup.title.get_text(" ", strip=True) if soup.title else "")[:120]
    out["events"] += jsonld_events(soup, url)
    # stejné PDF / plakát / položka menu bývá na každé stránce webu – číst jen jednou
    pdfs = [p for p in find_pdfs(soup, url, src) if p not in seen]
    imgs = [i for i in find_images(soup, url, src) if i not in seen]
    seen.update(pdfs + imgs)
    follow = src.get("follow_links", True) and depth < int(src.get("max_depth", MAX_DEPTH))
    # na hlubších úrovních jen silné odkazy (akce, kalendář, pozvánky…), ať se web neprochází celý
    subs = find_subpages(soup, url, src, min_score=1 if depth == 0 else 3) if follow else []
    # další strana výpisu – hledat dřív, než html_text upraví odkazy
    nxt = find_next(soup, url) if src.get("pagination", True) and "{page}" not in (src.get("url") or "") else None
    text = html_text(soup, url)
    if len(out["events"]) < 3 and len(text) > 80:
        merge(out, read_text(text, src, "text stránky" if depth == 0 else f"podstránka {name}"))
    for p in pdfs:
        try:
            rp = fetch(p)
            merge(out, read_pdf(rp.content, src, p.rsplit("/", 1)[-1], file_context(p, rp, url, title)))
        except Exception as e:
            log(f"   ! PDF {p}: {e}")
    for i in imgs:
        try:
            ri = fetch(i)
            merge(out, read_image(ri.content, src, urlparse(i).path.rsplit("/", 1)[-1], file_context(i, ri, url, title)))
        except Exception as e:
            log(f"   ! obrázek {i}: {e}")
    if len(out["events"]) >= 5 and src.get("follow_links") is not True:
        subs = []  # stránka sama je kalendář akcí – dál netřeba
    return out, subs, nxt


def from_url(url: str, src: dict) -> dict:
    """Projde web do šířky: zadaná stránka (úroveň 0), pak odkazy z ní (1), pak
    odkazy z nich (2) až do max_depth, nejvýš max_pages stránek."""
    out = dict(events=[], places=[])
    seen = {url.rstrip("/")}
    queue = [(url, 0)]
    budget = int(src.get("max_pages", MAX_PAGES))
    next_left = int(src.get("max_next_pages", MAX_NEXT))
    today = TODAY.isoformat()
    while queue and budget > 0:
        u, depth, *pg = queue.pop(0)
        if pg:  # další strana výpisu – nepočítá se do max_pages, má vlastní limit
            log(f"   {'  ' * depth}→ strana {pg[0]}: {u}")
            time.sleep(1.5)
        else:
            budget -= 1
            if depth:
                log(f"   {'  ' * depth}↳ úroveň {depth}: {u}")
                time.sleep(1.5)
        try:
            found, subs, nxt = read_page(u, src, depth, seen)
        except Exception as e:
            if depth == 0 and not pg:
                raise
            log(f"   ! {u}: {e}")
            continue
        merge(out, found)
        # na další stranu jen když tahle strana měla budoucí akce (jinak jde o archiv)
        future = any(str(e.get("date_end") or e.get("date_start") or "") >= today for e in found["events"])
        if nxt and next_left > 0 and (future or found["places"]) and nxt.rstrip("/") not in seen:
            next_left -= 1
            seen.add(nxt.rstrip("/"))
            queue.insert(0, (nxt, depth, (pg[0] if pg else 1) + 1))
        elif nxt and next_left == 0:
            log(f"   (dosažen limit {src.get('max_next_pages', MAX_NEXT)} dalších stran)")
        for s in subs:
            if s.rstrip("/") not in seen:
                seen.add(s.rstrip("/"))
                queue.append((s, depth + 1))
    if queue:
        log(f"   (dosažen limit {src.get('max_pages', MAX_PAGES)} stránek, {len(queue)} odkazů nechávám být)")
    return out


def run_source(src: dict) -> dict:
    if "file" in src:
        f: Path = src["file"]
        data = f.read_bytes()
        ctx = f"název souboru „{f.name}“ (nahrán ručně do složky pdf/)"
        return (read_pdf(data, src, f.name, ctx) if f.suffix.lower() == ".pdf"
                else read_image(data, src, f.name, ctx))
    url = src["url"]
    pages = int(src.get("pages", 1)) if "{page}" in url else 1
    out = dict(events=[], places=[])
    for p in range(1, pages + 1):
        u = url.replace("{page}", str(p))
        log(f" → {u}")
        merge(out, from_url(u, src))
        time.sleep(1.5)  # ohleduplnost k serveru
    return out


def main():
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        old = {}
    srcs = [s for s in CFG.get("sources") or [] if s.get("enabled", True) and s.get("url")]
    for f in sorted(FILES_DIR.glob("*")):
        if f.suffix.lower() in (".pdf", ".jpg", ".jpeg", ".png", ".webp"):
            srcs.append({"name": f.stem, "file": f})

    events, places, report = [], [], []
    for src in srcs:
        log(f"\n== {src['name']}")
        CLAUDE_ERRORS.clear()
        try:
            raw = run_source(src)
            ev = [x for x in (clean_event(e, src) for e in raw["events"]) if x]
            pl = [x for x in (clean_place(p, src) for p in raw["places"]) if x]
            err = CLAUDE_ERRORS[0] if CLAUDE_ERRORS else None
            if not ev and not pl and not err:
                err = "nic nenalezeno – web možná akce dokresluje JavaScriptem; zkus adresu PDF nebo jinou stránku"
        except Exception as e:
            log(f"   ! zdroj selhal: {e} – ponechávám data z minula")
            ev = [x for x in old.get("events", []) if x.get("source") == src["name"]
                  and (x.get("date_end") or x["date_start"]) >= TODAY.isoformat()]
            pl = [x for x in old.get("places", []) if x.get("source") == src["name"]]
            err = str(e)[:200]
        if RATE_LIMITED and CLAUDE_ERRORS:
            # limit zdarma vyčerpán – nechat i akce z minula, ať zdroj nezmizí
            keep = {x["id"] for x in ev}
            ev += [x for x in old.get("events", []) if x.get("source") == src["name"] and x["id"] not in keep
                   and (x.get("date_end") or x["date_start"]) >= TODAY.isoformat()]
            keep = {x["id"] for x in pl}
            pl += [x for x in old.get("places", []) if x.get("source") == src["name"] and x["id"] not in keep]
        log(f"   {len(ev)} akcí, {len(pl)} míst")
        events += ev
        places += pl
        report.append({"name": src["name"], "url": src_url(src), "events": len(ev),
                       "places": len(pl), "error": err})

    events = sorted({e["id"]: e for e in events}.values(),
                    key=lambda e: (e["date_start"], e["time"] or "99", e["title"]))
    places = sorted({p["id"]: p for p in places}.values(), key=lambda p: (p["category"], p["name"]))
    OUT.write_text(json.dumps({"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                               "tags": TAGS, "sources": report, "events": events, "places": places},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    CACHE_FILE.write_text(json.dumps({k: v for k, v in CACHE.items() if k in USED}, ensure_ascii=False),
                          encoding="utf-8")
    log(f"\nHotovo: {len(events)} akcí a {len(places)} míst.")


if __name__ == "__main__":
    sys.exit(main())
