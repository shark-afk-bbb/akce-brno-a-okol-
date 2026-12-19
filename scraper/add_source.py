"""Přidá nebo smaže zdroj v sources.yaml podle issue z GitHubu.

Issue vytváří formulář na webu („Přidat web“). Nadpis začíná „Zdroj:“
(přidat) nebo „Smazat:“ (odebrat). Tělo:
    url: https://...      (může být i víc řádků s adresami)
    name: Název           (nepovinné)
    town: Obec            (nepovinné)
Komentáře v sources.yaml zůstávají, nové zdroje se připisují na konec.
"""
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

FILE = Path(__file__).resolve().parent.parent / "sources.yaml"
title = os.environ.get("ISSUE_TITLE", "")
body = os.environ.get("ISSUE_BODY", "")

fields, urls = {}, []
for line in body.splitlines():
    line = line.strip()
    m = re.match(r"^(name|town|nazev|název|obec)\s*:\s*(.+)$", line, re.I)
    if m:
        k = {"nazev": "name", "název": "name", "obec": "town"}.get(m[1].lower(), m[1].lower())
        fields[k] = m[2].strip()
        continue
    for u in re.findall(r"https?://[^\s<>\"']+", line):
        if u not in urls:
            urls.append(u.rstrip(").,;"))

if not urls:
    print("V issue není žádná adresa.")
    sys.exit(1)

text = FILE.read_text(encoding="utf-8")


def q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


if title.lower().startswith("smazat"):
    blocks = re.split(r"(?m)^(?=  - )", text)
    keep = [b for b in blocks if not any(u in b for u in urls)]
    if len(keep) == len(blocks):
        print("Zdroj s touto adresou v sources.yaml není.")
        sys.exit(1)
    FILE.write_text("".join(keep), encoding="utf-8")
    print(f"Smazáno: {', '.join(urls)}")
    sys.exit(0)

added = []
for u in urls:
    if u in text:
        print(f"Už je v seznamu: {u}")
        continue
    p = urlparse(u)
    name = fields.get("name") if len(urls) == 1 and fields.get("name") else (
        p.netloc.removeprefix("www.") + (p.path.rstrip("/") or ""))[:60]
    block = f"\n  - name: {q(name)}\n    url: {q(u)}\n"
    if fields.get("town"):
        block += f"    town: {q(fields['town'])}\n"
    text = text.rstrip("\n") + "\n" + block
    added.append(name)

FILE.write_text(text, encoding="utf-8")
print("Přidáno: " + (", ".join(added) if added else "nic nového"))
