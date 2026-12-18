"""Robot voor Theo's Info dashboard.

Haalt op en schrijft naar info-dashboard.json (te lezen via GitHub Pages):
  1. de nieuwste officiële bekendmakingen van de gemeente Weert (overheid.nl, max. 40);
  2. CBS-cijfers per gemeente (Regionale kerncijfers Nederland, tabel 70072ned):
     inwoners, gemiddelde WOZ-waarde en woningvoorraad, vanaf 2015.
     De CBS-cijfers veranderen weinig; die worden hooguit eens per 7 dagen opnieuw opgehaald.
Gebruikt alleen standaard-Python. Mislukt een onderdeel, dan blijft het vorige resultaat staan.
"""
import json, os, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

UIT = "info-dashboard.json"
UA = {"User-Agent": "Mozilla/5.0 (info-dashboard-robot; github.com/TheovanZoest/algemeen-nieuws)"}

# Gemeenten in het dashboard, met CBS-gemeentecode
GEMEENTEN = {
    "GM0988": "Weert", "GM0946": "Nederweert", "GM1640": "Leudal", "GM0957": "Roermond",
    "GM1641": "Maasgouw", "GM1706": "Cranendonck", "GM0847": "Someren", "GM0743": "Asten",
    "GM1771": "Heeze-Leende", "GM1894": "Peel en Maas",
}
CBS_TABEL = "70072ned"
CBS_BASIS = f"https://opendata.cbs.nl/ODataApi/odata/{CBS_TABEL}/"
# (dashboardnaam, begin van de CBS-titel, eenheid in dashboard, vermenigvuldiger)
CBS_ONDERWERPEN = [
    ("Inwoners", "totale bevolking", "aantal", 1),
    ("Gemiddelde WOZ-waarde", "gemiddelde woz-waarde van woningen", "€", 1000),
    ("Woningen", "woningvoorraad", "aantal", 1),
]
CBS_VANAF = 2015


def haal(url, timeout=60):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def haal_json(url):
    return json.loads(haal(url))


# ---------------------------------------------------------------- bekendmakingen
def bekendmakingen(maximum=40):
    query = 'c.product-area==officielepublicaties AND dt.creator="Weert" sortBy dt.modified/sort.descending'
    url = ("https://repository.overheid.nl/sru?operation=searchRetrieve&version=2.0"
           f"&maximumRecords={maximum}&startRecord=1&query=" + urllib.parse.quote(query))
    root = ET.fromstring(haal(url))

    def lokaal(tag):
        return tag.rsplit("}", 1)[-1]

    def eerste(el, namen):
        for n in namen:
            for x in el.iter():
                if lokaal(x.tag) == n and (x.text or "").strip():
                    return x.text.strip()
        return ""

    uit = []
    for rec in root.iter():
        if lokaal(rec.tag) != "record" or "sru" not in rec.tag.lower():
            continue
        titel = eerste(rec, ["title"])
        if not titel:
            continue
        link = eerste(rec, ["preferredUrl", "url", "itemUrl"])
        uit.append({
            "titel": titel[:400],
            "datum": eerste(rec, ["available", "issued", "date", "modified"])[:10],
            "soort": eerste(rec, ["type"])[:80],
            "link": link if link.startswith(("http://", "https://")) else "",
        })
    return uit


# ---------------------------------------------------------------- CBS
def cbs():
    props = haal_json(CBS_BASIS + "DataProperties?$format=json")["value"]
    kolommen = {}
    for naam, begin, eenheid, factor in CBS_ONDERWERPEN:
        kandidaten = [p for p in props if p.get("Type") == "Topic"
                      and (p.get("Title") or "").strip().lower().startswith(begin)]
        # liefst exact gelijke titel
        exact = [p for p in kandidaten if (p.get("Title") or "").strip().lower() == begin]
        p = (exact or kandidaten or [None])[0]
        if p:
            kolommen[naam] = (p["Key"], eenheid, factor, p.get("Unit", ""))
    if not kolommen:
        raise ValueError("geen bekende onderwerpen gevonden in CBS-tabel")

    regio_dim = next((p["Key"] for p in props if p.get("Type") == "GeoDimension"), "RegioS")
    tijd_dim = next((p["Key"] for p in props if p.get("Type") == "TimeDimension"), "Perioden")
    regios = haal_json(CBS_BASIS + f"{regio_dim}?$format=json")["value"]
    regio_sleutels = {r["Key"]: GEMEENTEN[r["Key"].strip()] for r in regios if r["Key"].strip() in GEMEENTEN}
    perioden = haal_json(CBS_BASIS + f"{tijd_dim}?$format=json")["value"]
    jaar_sleutels = {p["Key"]: int(p["Key"][:4]) for p in perioden
                     if p["Key"].endswith("JJ00") and p["Key"][:4].isdigit() and int(p["Key"][:4]) >= CBS_VANAF}
    if not regio_sleutels or not jaar_sleutels:
        raise ValueError("gemeenten of jaren niet gevonden in CBS-tabel")

    filt = ("(" + " or ".join(f"{regio_dim} eq '{k}'" for k in regio_sleutels) + ") and ("
            + " or ".join(f"{tijd_dim} eq '{k}'" for k in jaar_sleutels) + ")")
    select = ",".join([regio_dim, tijd_dim] + [v[0] for v in kolommen.values()])
    url = (CBS_BASIS + "TypedDataSet?$format=json&$filter=" + urllib.parse.quote(filt)
           + "&$select=" + urllib.parse.quote(select))
    data = haal_json(url)["value"]

    rijen = []
    for d in data:
        plaats = regio_sleutels.get(d[regio_dim])
        jaar = jaar_sleutels.get(d[tijd_dim])
        if not plaats or not jaar:
            continue
        for naam, (sleutel, eenheid, factor, _) in kolommen.items():
            w = d.get(sleutel)
            if w is None:
                continue
            rijen.append({"plaats": plaats, "cat": naam, "jaar": jaar,
                          "waarde": round(float(w) * factor, 2), "eenheid": eenheid})
    if not rijen:
        raise ValueError("CBS gaf geen cijfers terug")
    return {"bijgewerkt": datetime.now(timezone.utc).isoformat(), "tabel": CBS_TABEL,
            "bron": "CBS Statline – Regionale kerncijfers Nederland",
            "onderwerpen": {k: v[3] for k, v in kolommen.items()}, "rijen": rijen}


# ---------------------------------------------------------------- hoofdprogramma
def main():
    vorig = {}
    if os.path.exists(UIT):
        try:
            with open(UIT, encoding="utf-8") as f:
                vorig = json.load(f)
        except Exception:
            vorig = {}
    data = {"bijgewerkt": datetime.now(timezone.utc).isoformat(), "fouten": [],
            "bekendmakingen": vorig.get("bekendmakingen", []), "cbs": vorig.get("cbs")}

    try:
        b = bekendmakingen()
        if b:
            data["bekendmakingen"] = b
            data["bekendmakingenBijgewerkt"] = data["bijgewerkt"]
        else:
            data["fouten"].append("bekendmakingen: niets gevonden")
    except Exception as e:
        data["fouten"].append("bekendmakingen: " + str(e)[:150])
    if "bekendmakingenBijgewerkt" not in data and vorig.get("bekendmakingenBijgewerkt"):
        data["bekendmakingenBijgewerkt"] = vorig["bekendmakingenBijgewerkt"]

    cbs_oud = data["cbs"] is None
    if not cbs_oud:
        try:
            cbs_oud = datetime.now(timezone.utc) - datetime.fromisoformat(data["cbs"]["bijgewerkt"]) > timedelta(days=7)
        except Exception:
            cbs_oud = True
    if cbs_oud:
        try:
            data["cbs"] = cbs()
        except Exception as e:
            data["fouten"].append("cbs: " + str(e)[:150])
        time.sleep(1)

    with open(UIT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print("Klaar:", len(data["bekendmakingen"]), "bekendmakingen,",
          len((data["cbs"] or {}).get("rijen", [])), "CBS-waarden; fouten:", data["fouten"])


if __name__ == "__main__":
    main()
