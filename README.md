# Akce v Brně a okolí

Osobní aplikace na to, co podniknout: **akce** (koncerty, hody, trhy, festivaly,
promítání) a **místa s otvírací dobou** (bazény, sauny, lezecké stěny, sportovní
areály, kina, zábavní parky). Funguje na mobilu i na počítači, má mapu a filtr
podle dne, obce a okruhu v km.

Weby přidáváš přímo v aplikaci. Automat na GitHubu je každé ráno projde a sám
otevře i **PDF** (programy, zpravodaje, i naskenované) a **obrázky** (plakáty),
protože menší obce to mají každá jinak. Čte je Claude.

```
Přidat web (v aplikaci) ─► GitHub issue ─┐
sources.yaml, pdf/ ──────────────────────┼─► GitHub Actions ─► scraper/scrape.py ─► docs/data/events.json ─► aplikace (GitHub Pages)
každé ráno ──────────────────────────────┘        stáhne stránku + PDF + plakáty, Claude z nich vyčte akce a otvírací doby
```

## Zprovoznění (jednou, cca 15 minut)

1. **Nový repozitář:** github.com → **New repository** → název např. `akce-brno`, **Public**
   (GitHub Pages zdarma potřebuje veřejný repozitář) → **Create repository**.
2. **Nahraj soubory:** na prázdném repozitáři klikni na *uploading an existing file* a přetáhni
   **obsah** rozbalené složky. Na Macu zobrazíš skrytou složku `.github` ve Finderu zkratkou
   **Cmd + Shift + .** – musí se nahrát taky. → **Commit changes**.
3. **Klíč ke Claudovi:** na [console.anthropic.com](https://console.anthropic.com) vytvoř API klíč
   a dobij kredit. V repozitáři **Settings → Secrets and variables → Actions →
   New repository secret**: název `ANTHROPIC_API_KEY`, hodnota = klíč.
4. **Zapni web:** **Settings → Pages** → *Deploy from a branch* → `main` / `/docs` → **Save**.
   Aplikace bude na `https://<tvuj-ucet>.github.io/akce-brno/`.
5. **První načtení:** záložka **Actions** → *Aktualizace akcí* → **Run workflow**.
6. **Na mobil:** otevři adresu aplikace v Safari → Sdílet → **Přidat na plochu**.
   (Na GitHubu buď v mobilu přihlášená, aby šly přidávat weby.)

## Jak se používá

- **Akce / Kam vyrazit** – přepínání nahoře. U míst vidíš otvírací dobu pro vybraný den,
  zelené „teď otevřeno“ a celý týden.
- **Přidat web** – dole v aplikaci. Vlož adresu (i víc najednou, každou na řádek), případně
  obec. Otevře se GitHub s připraveným záznamem – potvrď ho. Za pár minut je web v seznamu
  a jeho akce v aplikaci. Stejně funguje **Odebrat** u sledovaných zdrojů.
- **Vlastní PDF nebo fotka plakátu** – nahraj do složky `pdf/` (Add file → Upload files).
- **Nová obec ve výběru** – dopiš ji se souřadnicemi do `docs/data/towns.json`.
- **Jemné nastavení zdroje** (stránkování, jen některá PDF, všechny obrázky) – `sources.yaml`,
  návod je v hlavičce souboru.

## Co automat u každého webu dělá

1. Stáhne stránku. Pokud má akce ve strukturovaných datech (schema.org), vezme je přímo.
2. Text stránky pošle Claudovi (akce s datem + místa s otvírací dobou).
3. **Hledá odkazy na stejném webu** jako „Akce“, „Kalendář akcí“, „Události“, „Kultura“,
   „Pozvánky“, „Plakáty“, „Program“, „Zpravodaj“, „Otevírací / provozní doba“, „Ceník“
   a projde je (s jejich PDF a plakáty) až **3 úrovně hluboko**, např. úvod → Kultura →
   Kalendář akcí → Prosinec. Z každé stránky vezme 4 nejslibnější odkazy, od 2. úrovně jen
   ty jasné (akce, kalendář, pozvánky, plakáty, otevírací doba), a z jednoho webu přečte
   nejvýš 15 stránek. Stačí tedy zadat úvodní stránku obce.
   Odkazy na úřad, GDPR, sociální sítě a cizí weby přeskočí. Když už je zadaná stránka
   sama kalendářem akcí, podstránky neprochází (lze změnit `follow_links` v `sources.yaml`).
4. Najde odkazy na PDF, které vypadají jako program / plakát / zpravodaj / ceník / provoz,
   a pošle je Claudovi celé – přečte i naskenované.
5. Najde obrázky, které vypadají jako plakát nebo rozpis (podle názvu a popisku, ne loga
   a ikonky), a nechá je Clauda přečíst.
6. Odpovědi uloží do `scraper/cache.json` – co se nezměnilo, se příště neplatí znovu.

Když web zrovna nejde, zůstanou v aplikaci jeho akce z minula a u zdroje se ukáže chyba.

## Kolik to stojí

GitHub i web zdarma. Platí se jen čtení Claudem (model Haiku, nastavení v `sources.yaml`).
Díky cache se platí hlavně za nové nebo změněné stránky, PDF a plakáty.

## Omezení

- Weby, které obsah dokreslují až JavaScriptem (některé rezervační systémy, Facebook),
  můžou vyjít prázdné. Pak pomůže odkaz přímo na PDF/plakát nebo jiná stránka.
- Claude může výjimečně splést datum či otvírací dobu – u každé položky je odkaz na zdroj.
- Automat stahuje jednou denně a pomalu; respektuj podmínky webů.
