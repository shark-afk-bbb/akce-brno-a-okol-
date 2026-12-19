# Poznámky pro Clauda (Claude Code)

Projekt: osobní aplikace „co podniknout“ v Brně a okolí. Uživatelka neprogramuje – vysvětluj česky a jednoduše, změny dělej malé a popiš je.

- `scraper/scrape.py` (Python 3.12): čte `sources.yaml` a soubory v `pdf/`. U stránky bere JSON-LD schema.org/Event, text stránky, odkazovaná PDF (posílá se celé jako document block) a obrázky-plakáty (image block) Claudovi (`ANTHROPIC_API_KEY`, model v `sources.yaml → settings.model`). Claude vrací `{"events":[…],"places":[…]}`. Výstup `docs/data/events.json`, cache odpovědí `scraper/cache.json` (klíč = hash obsahu).
- `scraper/add_source.py`: přidá/smaže zdroj podle issue („Zdroj:“ / „Smazat:“), které vytváří formulář v aplikaci. Workflow `.github/workflows/update.yml` to zpracuje jen pro issue od majitele repozitáře.
- `docs/` je statický web na GitHub Pages bez build kroku (Leaflet + OSM), PWA manifest pro přidání na plochu.
- Akce: id, title, date_start, date_end, time, town, venue, lat, lon, category, description, url, price, source, source_url.
- Místo: id, name, category, town, address, lat, lon, hours {po,ut,st,ct,pa,so,ne}, closures [{from,to,note}], note, price, url, source, source_url.
- Kategorie jsou pevné seznamy (EVENT_CATS, PLACE_CATS) – v Pythonu i v `docs/index.html` musí být stejné.
- Lokální test: `pip install -r requirements.txt && python scraper/scrape.py`.
