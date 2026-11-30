#!/usr/bin/env python3
"""
Polonia Warszawa – licznik sprzedanych biletów + kontekst meczów.

Przy każdym uruchomieniu (co 15 min z Harmonogramu zadań):
  polonia_bilety.csv  – licznik "X/Y sprzedanych biletów" ze strony głównej kspolonia.pl
  polonia_posty.csv   – nowe artykuły z kanału RSS kspolonia.pl (o_biletach = 1 przy wpisach o biletach)
  polonia_mecze.csv   – jeden wiersz na mecz (odświeżany przy każdym uruchomieniu)

Co 3 godziny (i od razu, gdy na stronie pojawi się nowy mecz) skrypt dociąga kontekst:
  - tabelę Betclic I ligi z 90minut.pl -> pozycje i punkty Polonii i rywala (zamrażane w chwili startu meczu),
    każdą zmianę tabeli zapisuje do polonia_tabela_historia.csv
  - renomę rywala z tabeli wszech czasów Ekstraklasy (Wikipedia) -> renoma_klubow.csv, odświeżana co pół roku
  - pogodę na godzinę meczu z Open-Meteo (prognoza, a po meczu wartości rzeczywiste)
  - frekwencję meczów ligowych z relacji na 90minut.pl (2–240 h po meczu)

Tryby:
  python polonia_bilety.py                 -> jeden pomiar (dla Harmonogramu zadań)
  python polonia_bilety.py --loop          -> pomiar co 15 min, dopóki okno jest otwarte
  python polonia_bilety.py --kontekst-teraz -> wymuś odświeżenie kontekstu

Tylko biblioteka standardowa Pythona (3.9+). Opcjonalnie: pip install tzdata (poprawne strefy czasowe na Windows).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

# ================================================================ konfiguracja
URL = "https://kspolonia.pl/"
FEED_URL = "https://kspolonia.pl/feed/"
# Strona Betclic I ligi 2026/2027 na 90minut.pl – W NOWYM SEZONIE PODMIEŃ ADRES na stronę nowego sezonu.
LIGA_90MINUT_URL = "http://www.90minut.pl/liga/1/liga14676.html"
WIKI_RENOMA_URL = "https://pl.wikipedia.org/wiki/Tabela_wszech_czas%C3%B3w_Ekstraklasy_w_pi%C5%82ce_no%C5%BCnej"
STADION_LAT, STADION_LON = 52.2565, 21.0013  # Konwiktorska 6
KONTEKST_CO_GODZIN = 3
RENOMA_WAZNA_DNI = 180
NASZA_DRUZYNA = "Polonia Warszawa"

SKRYPT_DIR = Path(__file__).resolve().parent
# Folder na dane: domyślnie obok skryptu; zmienna środowiskowa POLONIA_DANE pozwala go zmienić (np. w GitHub Actions)
DANE_DIR = Path(os.environ.get("POLONIA_DANE") or SKRYPT_DIR).resolve()
DANE_DIR.mkdir(parents=True, exist_ok=True)
DOMYSLNY_CSV = DANE_DIR / "polonia_bilety.csv"
DOMYSLNY_POSTY_CSV = DANE_DIR / "polonia_posty.csv"
MECZE_CSV = DANE_DIR / "polonia_mecze.csv"
TABELA_HIST_CSV = DANE_DIR / "polonia_tabela_historia.csv"
RENOMA_CSV = DANE_DIR / "renoma_klubow.csv"
STAN_JSON = DANE_DIR / "polonia_stan.json"
DEBUG_HTML = DANE_DIR / "polonia_debug_ostatni.html"
LOG = DANE_DIR / "polonia_bilety.log"

KOLUMNY = ["czas_pobrania", "czas_utc", "mecz_data", "mecz_godzina", "przeciwnik",
           "sprzedane", "pojemnosc", "mecz_url"]
KOLUMNY_POSTY = ["czas_publikacji", "czas_wykrycia", "o_biletach", "tytul", "kategorie", "link"]
KOLUMNY_TABELA = ["stan_na", "poz", "druzyna", "mecze", "pkt", "z", "r", "p", "bramki"]
KOLUMNY_RENOMA = ["miejsce", "klub", "sezony", "tytuly", "mecze", "punkty", "stan_na"]
KOLUMNY_MECZE = [
    "mecz_data", "mecz_godzina", "dzien_tygodnia", "przeciwnik", "rozgrywki",
    "poz_polonii", "pkt_polonii", "poz_rywala", "pkt_rywala", "tabela_stan_na",
    "rywal_miejsce_wszech_czasow", "rywal_sezony_ekstraklasa", "rywal_tytuly_mistrza",
    "temp_c", "opad_mm", "szansa_opadu_proc", "wiatr_kmh", "pogoda", "pogoda_stan_na",
    "pierwszy_odczyt", "pierwszy_odczyt_czas", "ostatni_wzrost_czas", "godz_od_ostatniego_wzrostu_do_meczu",
    "ostatni_odczyt", "ostatni_odczyt_czas", "frekwencja", "frekwencja_zrodlo", "mecz_url",
]

DNI = ["poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela"]
MIESIACE = ["stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca", "lipca", "sierpnia",
            "września", "października", "listopada", "grudnia"]
POGODA_OPIS = {0: "bezchmurnie", 1: "przeważnie bezchmurnie", 2: "częściowe zachmurzenie", 3: "pochmurno",
               45: "mgła", 48: "mgła szronowa", 51: "mżawka", 53: "mżawka", 55: "mżawka",
               56: "marznąca mżawka", 57: "marznąca mżawka", 61: "deszcz", 63: "deszcz", 65: "ulewa",
               66: "marznący deszcz", 67: "marznący deszcz", 71: "śnieg", 73: "śnieg", 75: "intensywny śnieg",
               77: "ziarna śniegu", 80: "przelotny deszcz", 81: "przelotny deszcz", 82: "gwałtowna ulewa",
               85: "przelotny śnieg", 86: "przelotny śnieg", 95: "burza", 96: "burza z gradem", 99: "burza z gradem"}

LICZBA = r"(\d{1,3}(?: \d{3})+|\d+)"
RE_LICZNIK = re.compile(LICZBA + r"\s*/\s*" + LICZBA + r"\s*sprzedanych\s+bilet", re.IGNORECASE)
RE_DATA = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
RE_GODZINA = re.compile(r"\b(\d{1,2}:\d{2})\b")
RE_LINK = re.compile(r"\[\[LINK:([^\]]+)\]\]")
STOP_PRZECIWNIK = re.compile(r"\[\[LINK:|DZIE[ŃN] MECZOWY|Kup bilet|MECZ (?:DOMOWY|WYJAZDOWY)", re.IGNORECASE)
RE_BILETY = re.compile(r"bilet|karnet|wej[śs]ci[óo]wk|sprzeda[żz]", re.IGNORECASE)
RE_WIERSZ_TABELI = re.compile(
    r"(?<![\d.])(\d{1,2})\.\s+([^\d|]{3,60}?)\s+(\d{1,2})\s+(\d{1,3})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,3})-(\d{1,3})")
RE_WIDZOW = re.compile(r"widz[óo]w\s*:?\s*(\d{1,3}(?:[ .]\d{3})+|\d+)", re.IGNORECASE)


# ================================================================ narzędzia
def _strefa_warszawa():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Europe/Warsaw")
    except Exception:  # Windows bez pakietu tzdata -> czas lokalny komputera
        return None


def teraz_lokalnie() -> dt.datetime:
    tz = _strefa_warszawa()
    return dt.datetime.now(tz) if tz else dt.datetime.now().astimezone()


def czas_txt(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M:%S")


def z_txt(s: str, tz) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz)
    except (ValueError, TypeError):
        return None


def liczba_pl(x) -> str:
    """Liczba z przecinkiem dziesiętnym – polski Excel odczyta ją poprawnie."""
    if x is None or x == "":
        return ""
    if isinstance(x, float):
        x = round(x, 2)
        return (str(int(x)) if x.is_integer() else str(x)).replace(".", ",")
    return str(x)


def log(msg: str) -> None:
    linia = f"{czas_txt(teraz_lokalnie())}  {msg}"
    print(linia, file=sys.stderr)
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(linia + "\n")
    except OSError:
        pass


def normuj(s: str) -> str:
    s = (s or "").replace("ł", "l").replace("Ł", "L")
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


_POMIJANE_SLOWA = {"ks", "fc", "sa", "ssa", "mks", "gks", "lks", "zks", "fks", "rks", "wks", "tsp", "kp", "ts", "klub", "sportowy"}


def tokeny(s: str) -> set[str]:
    return {t for t in normuj(s).split() if len(t) >= 3 and t not in _POMIJANE_SLOWA}


def podobienstwo(a: str, b: str) -> float:
    A, B = tokeny(a), tokeny(b)
    return len(A & B) / len(A | B) if A and B else 0.0


def dopasuj(nazwa: str, kandydaci) -> str | None:
    najlepszy = max(kandydaci, key=lambda k: podobienstwo(nazwa, k), default=None)
    return najlepszy if najlepszy and podobienstwo(nazwa, najlepszy) >= 0.5 else None


# ================================================================ pobieranie
def pobierz(url: str, proby: int = 3) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PoloniaTicketTracker/1.0 (prywatny projekt analityczny)",
        "Accept-Language": "pl,en;q=0.8",
        "Cache-Control": "no-cache",
    })
    ostatni_blad: Exception | None = None
    for i in range(1, proby + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                surowe = r.read()
                kod = r.headers.get_content_charset()
            if not kod:
                m = re.search(rb'charset=["\']?([\w-]+)', surowe[:4096], re.IGNORECASE)
                kod = m.group(1).decode("ascii") if m else "utf-8"
            try:
                return surowe.decode(kod, errors="replace")
            except LookupError:
                return surowe.decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            ostatni_blad = e
            if i < proby:
                time.sleep(10 * i)
    raise RuntimeError(f"Nie udało się pobrać {url}: {ostatni_blad}")


pobierz_html = pobierz  # zgodność wsteczna


# ================================================================ HTML -> tekst
class _TekstILinki(HTMLParser):
    """Zamienia HTML na płaski tekst; linki zostawia jako znaczniki [[LINK:url]]."""

    POMIJAJ = {"script", "style", "noscript", "svg", "template"}

    def __init__(self, linki: bool = True) -> None:
        super().__init__(convert_charrefs=True)
        self.czesci: list[str] = []
        self._pomin = 0
        self._linki = linki

    def handle_starttag(self, tag, attrs):
        if tag in self.POMIJAJ:
            self._pomin += 1
        elif tag == "a" and not self._pomin and self._linki:
            href = dict(attrs).get("href")
            if href:
                self.czesci.append(f" [[LINK:{href}]] ")
        elif not self._pomin:
            self.czesci.append(" ")

    def handle_endtag(self, tag):
        if tag in self.POMIJAJ and self._pomin:
            self._pomin -= 1
        elif not self._pomin:
            self.czesci.append(" ")

    def handle_data(self, data):
        if not self._pomin:
            self.czesci.append(data)


def html_na_tekst(html: str, linki: bool = True) -> str:
    p = _TekstILinki(linki)
    p.feed(html)
    return re.sub(r"\s+", " ", "".join(p.czesci)).strip()


class _KomorkiTabel(HTMLParser):
    """Zbiera wiersze tabel HTML jako listy tekstów komórek (bez przypisów <sup>)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.wiersze: list[list[str]] = []
        self._w: list[str] | None = None
        self._k: list[str] | None = None
        self._pomin = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("sup", "style", "script"):
            self._pomin += 1
        elif tag == "tr":
            self._w = []
        elif tag in ("td", "th") and self._w is not None:
            self._k = []

    def handle_endtag(self, tag):
        if tag in ("sup", "style", "script"):
            if self._pomin:
                self._pomin -= 1
        elif tag in ("td", "th") and self._k is not None and self._w is not None:
            self._w.append(re.sub(r"\s+", " ", "".join(self._k)).strip())
            self._k = None
        elif tag == "tr" and self._w is not None:
            self.wiersze.append(self._w)
            self._w = None

    def handle_data(self, data):
        if self._k is not None and not self._pomin:
            self._k.append(data)


# ================================================================ licznik biletów
def parsuj(html: str, bazowy_url: str = URL) -> dict:
    tekst = html_na_tekst(html)
    m = RE_LICZNIK.search(tekst)
    if not m:
        raise ValueError("Nie znaleziono licznika 'X/Y sprzedanych biletów' na stronie.")

    sprzedane = int(m.group(1).replace(" ", ""))
    pojemnosc = int(m.group(2).replace(" ", ""))
    ogon = tekst[m.end(): m.end() + 800]

    mecz_data = ""
    if (d := RE_DATA.search(ogon)):
        dzien, mies, rok = map(int, d.groups())
        mecz_data = f"{rok:04d}-{mies:02d}-{dzien:02d}"

    mecz_godzina, przeciwnik = "", ""
    if (g := RE_GODZINA.search(ogon)):
        mecz_godzina = g.group(1).zfill(5)
        reszta = ogon[g.end():]
        stop = STOP_PRZECIWNIK.search(reszta)
        kandydat = reszta[: stop.start()] if stop else reszta[:60]
        kandydat = re.sub(NASZA_DRUZYNA, "", kandydat).strip(" -–|")
        przeciwnik = kandydat[:60].strip()

    mecz_url = ""
    for link in RE_LINK.findall(ogon):
        if "/mecze/" in link:
            mecz_url = urljoin(bazowy_url, link)
            break

    if not przeciwnik and mecz_url:
        slug = mecz_url.rstrip("/").rsplit("/", 1)[-1]
        przeciwnik = re.sub(r"-\d+$", "", slug).replace("polonia-warszawa-", "").replace("-", " ").title()

    return {"sprzedane": sprzedane, "pojemnosc": pojemnosc, "mecz_data": mecz_data,
            "mecz_godzina": mecz_godzina, "przeciwnik": przeciwnik, "mecz_url": mecz_url}


# ================================================================ zapis CSV
def dopisz_csv(sciezka: Path, kolumny: list[str], wiersze: list[dict]) -> None:
    """Dopisuje wiersze. Gdy plik jest zablokowany (np. otwarty w Excelu), odkłada je do *_oczekujace.csv
    i dołącza przy następnym udanym zapisie – nic nie ginie."""
    oczek = sciezka.with_name(sciezka.stem + "_oczekujace.csv")
    zalegle: list[dict] = []
    if oczek.exists():
        with oczek.open(encoding="utf-8", newline="") as g:
            zalegle = list(csv.DictReader(g, fieldnames=kolumny, delimiter=";"))
    try:
        sciezka.parent.mkdir(parents=True, exist_ok=True)
        nowy = not sciezka.exists() or sciezka.stat().st_size == 0
        with sciezka.open("a", newline="", encoding="utf-8-sig" if nowy else "utf-8") as f:
            w = csv.DictWriter(f, fieldnames=kolumny, delimiter=";")
            if nowy:
                w.writeheader()
            w.writerows(zalegle + wiersze)
        if zalegle:
            oczek.unlink()
            log(f"Dołączono {len(zalegle)} zaległych wierszy do {sciezka.name}")
    except PermissionError:
        with oczek.open("a", newline="", encoding="utf-8") as g:
            csv.DictWriter(g, fieldnames=kolumny, delimiter=";").writerows(wiersze)
        log(f"UWAGA: {sciezka.name} zablokowany (otwarty w Excelu?) – wiersze odłożone do {oczek.name}")


def zapisz_csv_calosc(sciezka: Path, kolumny: list[str], wiersze: list[dict]) -> None:
    tmp = sciezka.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=kolumny, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(wiersze)
    try:
        os.replace(tmp, sciezka)
    except PermissionError:
        tmp.unlink(missing_ok=True)
        log(f"UWAGA: {sciezka.name} zablokowany (otwarty w Excelu?) – zaktualizuję przy następnym uruchomieniu")


def czytaj_csv(sciezka: Path) -> list[dict]:
    if not sciezka.exists():
        return []
    with sciezka.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


# ================================================================ artykuły z RSS
def sprawdz_posty(posty_csv: Path) -> None:
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime

    try:
        kanal = ET.fromstring(pobierz(FEED_URL).encode("utf-8"))
    except Exception as e:
        log(f"BŁĄD RSS: {e}")
        return

    znane = {r.get("link") for r in czytaj_csv(posty_csv)}
    oczek = posty_csv.with_name(posty_csv.stem + "_oczekujace.csv")
    if oczek.exists():
        with oczek.open(encoding="utf-8", newline="") as g:
            znane |= {r.get("link") for r in csv.DictReader(g, fieldnames=KOLUMNY_POSTY, delimiter=";")}

    tz = _strefa_warszawa()
    teraz = teraz_lokalnie()
    nowe = []
    for item in kanal.iter("item"):
        link = (item.findtext("link") or "").strip()
        if not link or link in znane:
            continue
        tytul = (item.findtext("title") or "").strip()
        kategorie = ", ".join(c.text.strip() for c in item.findall("category") if c.text)
        tresc = " ".join(filter(None, [item.findtext("description"),
                                       item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")]))
        try:
            pub = parsedate_to_datetime(item.findtext("pubDate") or "")
            czas_pub = czas_txt(pub.astimezone(tz) if tz else pub.astimezone())
        except Exception:
            czas_pub = ""
        nowe.append({"czas_publikacji": czas_pub, "czas_wykrycia": czas_txt(teraz),
                     "o_biletach": 1 if RE_BILETY.search(f"{tytul} {tresc}") else 0,
                     "tytul": tytul, "kategorie": kategorie, "link": link})
    if nowe:
        nowe.sort(key=lambda r: r["czas_publikacji"])
        dopisz_csv(posty_csv, KOLUMNY_POSTY, nowe)
        log(f"RSS: {len(nowe)} nowych wpisów ({sum(r['o_biletach'] for r in nowe)} o biletach)")


# ================================================================ kontekst: tabela ligi
def parsuj_tabele(html: str) -> list[dict]:
    tekst = html_na_tekst(html, linki=False)
    wiersze: list[dict] = []
    for m in RE_WIERSZ_TABELI.finditer(tekst):
        poz = int(m.group(1))
        mecze, pkt, z, r, p = map(int, m.group(3, 4, 5, 6, 7))
        if poz == 1 and wiersze:
            break  # zaczyna się kolejna tabela na stronie
        if poz != len(wiersze) + 1 or z + r + p != mecze:
            continue
        wiersze.append({"poz": poz, "druzyna": m.group(2).strip(), "mecze": mecze, "pkt": pkt,
                        "z": z, "r": r, "p": p, "bramki": f"{m.group(8)}-{m.group(9)}"})
    if len(wiersze) < 10:
        raise ValueError(f"Nie udało się odczytać tabeli ligi (znaleziono {len(wiersze)} wierszy)")
    return wiersze


def zapisz_historie_tabeli(stan: dict, tabela: list[dict], teraz: dt.datetime) -> None:
    podpis = ";".join(f"{w['druzyna']}|{w['mecze']}|{w['pkt']}" for w in tabela)
    if stan.get("tabela_podpis") == podpis:
        return
    stan["tabela_podpis"] = podpis
    dopisz_csv(TABELA_HIST_CSV, KOLUMNY_TABELA, [{"stan_na": czas_txt(teraz), **w} for w in tabela])
    log("Tabela ligi zmieniła się – zapisano nowy stan")


# ================================================================ kontekst: renoma (tabela wszech czasów)
def _pierwsza_liczba(s: str) -> int | None:
    m = re.search(r"\d[\d  ]*", s or "")
    return int(re.sub(r"\D", "", m.group(0))) if m else None


def parsuj_renome(html: str) -> list[dict]:
    p = _KomorkiTabel()
    p.feed(html)
    wynik = []
    for w in p.wiersze:
        if len(w) < 6 or not re.fullmatch(r"\d{1,3}\.?", w[0]):
            continue
        sezony, mecze, punkty = _pierwsza_liczba(w[2]), _pierwsza_liczba(w[4]), _pierwsza_liczba(w[5])
        if not w[1] or sezony is None or punkty is None:
            continue
        wynik.append({"miejsce": int(w[0].rstrip(".")), "klub": w[1], "sezony": sezony,
                      "tytuly": _pierwsza_liczba(w[3]) or 0, "mecze": mecze, "punkty": punkty})
    if len(wynik) < 30:
        raise ValueError(f"Nie udało się odczytać tabeli wszech czasów (znaleziono {len(wynik)} klubów)")
    return wynik


def wczytaj_renome(teraz: dt.datetime) -> list[dict] | None:
    dane = czytaj_csv(RENOMA_CSV)
    if dane:
        stan_na = z_txt(dane[0].get("stan_na", ""), teraz.tzinfo)
        if stan_na and (teraz - stan_na).days < RENOMA_WAZNA_DNI:
            return dane
    try:
        nowe = parsuj_renome(pobierz(WIKI_RENOMA_URL))
        for w in nowe:
            w["stan_na"] = czas_txt(teraz)
        zapisz_csv_calosc(RENOMA_CSV, KOLUMNY_RENOMA, nowe)
        log(f"Pobrano tabelę wszech czasów Ekstraklasy ({len(nowe)} klubów)")
        return [{k: str(v) for k, v in w.items()} for w in nowe]
    except Exception as e:
        log(f"BŁĄD renomy: {e}")
        return dane or None


# ================================================================ kontekst: pogoda
def pobierz_pogode() -> dict:
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={STADION_LAT}&longitude={STADION_LON}"
           "&hourly=temperature_2m,precipitation,precipitation_probability,weather_code,wind_speed_10m"
           "&timezone=Europe%2FWarsaw&past_days=7&forecast_days=16")
    h = json.loads(pobierz(url))["hourly"]
    wynik = {}
    for i, t in enumerate(h["time"]):
        kod = h["weather_code"][i]
        wynik[t] = {"temp_c": h["temperature_2m"][i], "opad_mm": h["precipitation"][i],
                    "szansa_opadu_proc": h["precipitation_probability"][i], "wiatr_kmh": h["wind_speed_10m"][i],
                    "pogoda": POGODA_OPIS.get(kod, f"kod {kod}") if kod is not None else ""}
    return wynik


# ================================================================ kontekst: frekwencja z 90minut.pl
def kandydaci_90minut(html_ligi: str, przeciwnik: str) -> list[str]:
    tekst = html_na_tekst(html_ligi)
    nasza = normuj(NASZA_DRUZYNA)
    tok_rywala = tokeny(przeciwnik)
    oceny: dict[str, int] = {}
    for m in RE_LINK.finditer(tekst):
        href = m.group(1)
        if "id_mecz=" not in href:
            continue
        przed = normuj(RE_LINK.sub(" ", tekst[max(0, m.start() - 100): m.start()]))
        po = normuj(RE_LINK.sub(" ", tekst[m.end(): m.end() + 150]))
        if nasza in przed:
            d_nasza, start_po = len(przed) - przed.rfind(nasza), 0
        elif nasza in po:
            d_nasza = po.find(nasza)
            start_po = d_nasza + len(nasza)
        else:
            continue
        pozycje = [po.find(t, start_po) for t in tok_rywala]
        trafione = [x for x in pozycje if x >= 0]
        if not tok_rywala or len(trafione) * 2 < len(tok_rywala):
            continue
        ocena = d_nasza + min(trafione)
        oceny[href] = min(ocena, oceny.get(href, 10 ** 6))
    return [h for h, _ in sorted(oceny.items(), key=lambda x: x[1])][:3]


def frekwencja_90minut(html_ligi: str, przeciwnik: str, data_iso: str) -> tuple[int, str] | None:
    rok, mies, dzien = map(int, data_iso.split("-"))
    daty = [f"{dzien} {MIESIACE[mies - 1]} {rok}", f"{dzien:02d}.{mies:02d}.{rok}", f"{dzien}.{mies:02d}.{rok}"]
    for href in kandydaci_90minut(html_ligi, przeciwnik):
        url = urljoin(LIGA_90MINUT_URL, href)
        tekst = html_na_tekst(pobierz(url), linki=False)
        if not any(d in tekst for d in daty):
            continue
        if (m := RE_WIDZOW.search(tekst)):
            return int(re.sub(r"\D", "", m.group(1))), url
    return None


# ================================================================ kontekst: stan i eksport
def wczytaj_stan() -> dict:
    try:
        return json.loads(STAN_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def zapisz_stan(stan: dict) -> None:
    tmp = STAN_JSON.with_suffix(".tmp")
    tmp.write_text(json.dumps(stan, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STAN_JSON)


def start_meczu(m: dict, tz) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(f"{m['mecz_data']} {m['mecz_godzina']}", "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    except (ValueError, KeyError):
        return None


def aktualizuj_kontekst(csv_path: Path, dane: dict | None, wymus: bool = False) -> None:
    stan = wczytaj_stan()
    teraz = teraz_lokalnie()
    tz = teraz.tzinfo
    mecze: dict = stan.setdefault("mecze", {})

    nowy = False
    if dane and dane.get("mecz_url"):
        m = mecze.setdefault(dane["mecz_url"], {"mecz_url": dane["mecz_url"]})
        nowy = len(m) == 1
        for k in ("mecz_data", "mecz_godzina", "przeciwnik"):  # gdy klub przełoży mecz – aktualizuj termin
            if dane.get(k):
                m[k] = dane[k]

    ostatnio = z_txt(stan.get("kontekst_ostatnio", ""), tz)
    if wymus or nowy or not ostatnio or teraz - ostatnio >= dt.timedelta(hours=KONTEKST_CO_GODZIN):
        stan["kontekst_ostatnio"] = czas_txt(teraz)
        _dociagnij_kontekst(stan, mecze, teraz)

    zapisz_stan(stan)
    eksportuj_mecze(mecze, csv_path, tz)


def _dociagnij_kontekst(stan: dict, mecze: dict, teraz: dt.datetime) -> None:
    tz = teraz.tzinfo
    html_ligi, tabela = None, None
    try:
        html_ligi = pobierz(LIGA_90MINUT_URL)
        tabela = parsuj_tabele(html_ligi)
        zapisz_historie_tabeli(stan, tabela, teraz)
    except Exception as e:
        log(f"BŁĄD tabeli ligi: {e}")

    renoma = wczytaj_renome(teraz)

    pogoda = None
    if any((s := start_meczu(m, tz)) and teraz < s + dt.timedelta(hours=3) for m in mecze.values()):
        try:
            pogoda = pobierz_pogode()
        except Exception as e:
            log(f"BŁĄD pogody: {e}")

    for m in mecze.values():
        start = start_meczu(m, tz)
        rywal = m.get("przeciwnik", "")

        if tabela:
            nazwy = [w["druzyna"] for w in tabela]
            if not m.get("rozgrywki"):
                m["rozgrywki"] = "liga" if dopasuj(rywal, nazwy) else "puchar/inne"
            if start and teraz < start:  # zamrażamy tabelę w chwili rozpoczęcia meczu
                nasza = next((w for w in tabela if w["druzyna"] == dopasuj(NASZA_DRUZYNA, nazwy)), None)
                ich = next((w for w in tabela if w["druzyna"] == dopasuj(rywal, nazwy)), None)
                m["poz_polonii"] = nasza["poz"] if nasza else ""
                m["pkt_polonii"] = nasza["pkt"] if nasza else ""
                m["poz_rywala"] = ich["poz"] if ich else ""
                m["pkt_rywala"] = ich["pkt"] if ich else ""
                m["tabela_stan_na"] = czas_txt(teraz)

        if renoma and "rywal_sezony_ekstraklasa" not in m:
            klub = dopasuj(rywal, [r["klub"] for r in renoma])
            r = next((x for x in renoma if x["klub"] == klub), None)
            m["rywal_miejsce_wszech_czasow"] = r["miejsce"] if r else ""
            m["rywal_sezony_ekstraklasa"] = r["sezony"] if r else 0
            m["rywal_tytuly_mistrza"] = r["tytuly"] if r else 0

        if pogoda and start and teraz < start + dt.timedelta(hours=3):
            godzina = (start + dt.timedelta(minutes=30)).replace(minute=0)  # zaokrąglenie do pełnej godziny
            p = pogoda.get(godzina.strftime("%Y-%m-%dT%H:%M"))
            if p:
                m.update(p)
                m["pogoda_stan_na"] = czas_txt(teraz)

        if (html_ligi and start and m.get("rozgrywki") == "liga" and not m.get("frekwencja")
                and start + dt.timedelta(hours=2) <= teraz <= start + dt.timedelta(days=10)):
            try:
                wynik = frekwencja_90minut(html_ligi, rywal, m["mecz_data"])
                if wynik:
                    m["frekwencja"], m["frekwencja_zrodlo"] = wynik
                    log(f"Frekwencja {rywal}: {wynik[0]}")
            except Exception as e:
                log(f"BŁĄD frekwencji ({rywal}): {e}")


def eksportuj_mecze(mecze: dict, csv_path: Path, tz) -> None:
    pomiary: dict[str, list[dict]] = {}
    for r in czytaj_csv(csv_path):
        pomiary.setdefault(r.get("mecz_url", ""), []).append(r)

    wiersze = []
    for url, m in mecze.items():
        w = {k: m.get(k, "") for k in KOLUMNY_MECZE}
        start = start_meczu(m, tz)
        w["dzien_tygodnia"] = DNI[start.weekday()] if start else ""
        for k in ("temp_c", "opad_mm", "wiatr_kmh"):
            w[k] = liczba_pl(m.get(k, ""))
        p = pomiary.get(url, [])
        if p:
            w["pierwszy_odczyt"], w["pierwszy_odczyt_czas"] = p[0]["sprzedane"], p[0]["czas_pobrania"]
            w["ostatni_odczyt"], w["ostatni_odczyt_czas"] = p[-1]["sprzedane"], p[-1]["czas_pobrania"]
            wzrost = None
            for a, b in zip(p, p[1:]):
                if b["sprzedane"] != a["sprzedane"]:
                    wzrost = b["czas_pobrania"]
            w["ostatni_wzrost_czas"] = wzrost or ""
            t_wzrost = z_txt(wzrost, tz) if wzrost else None
            if t_wzrost and start:
                w["godz_od_ostatniego_wzrostu_do_meczu"] = liczba_pl((start - t_wzrost).total_seconds() / 3600)
        wiersze.append(w)
    wiersze.sort(key=lambda w: (w["mecz_data"], w["mecz_godzina"]))
    zapisz_csv_calosc(MECZE_CSV, KOLUMNY_MECZE, wiersze)


# ================================================================ pomiar
def jeden_pomiar(csv_path: Path, posty_csv: Path | None = None, kontekst: bool = True,
                 wymus_kontekst: bool = False) -> bool:
    if posty_csv:
        sprawdz_posty(posty_csv)

    teraz = teraz_lokalnie()
    dane, ok = None, False
    try:
        html = pobierz(URL)
        try:
            dane = parsuj(html)
        except Exception as e:
            DEBUG_HTML.write_text(html, encoding="utf-8")
            log(f"BŁĄD parsowania: {e} (HTML zapisany w {DEBUG_HTML.name})")
    except Exception as e:
        log(f"BŁĄD pobierania: {e}")

    if dane:
        dopisz_csv(csv_path, KOLUMNY, [{
            "czas_pobrania": czas_txt(teraz),
            "czas_utc": teraz.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            **dane,
        }])
        log(f"OK {dane['sprzedane']}/{dane['pojemnosc']} – {dane['przeciwnik']} {dane['mecz_data']} {dane['mecz_godzina']}")
        ok = True

    if kontekst:
        try:
            aktualizuj_kontekst(csv_path, dane, wymus_kontekst)
        except Exception as e:
            log(f"BŁĄD kontekstu: {e}")
    return ok


def petla(csv_path: Path, posty_csv: Path | None, kontekst: bool, co_minut: int) -> None:
    log(f"Start pętli: pomiar co {co_minut} min, zapis do {csv_path}. Ctrl+C kończy.")
    while True:
        jeden_pomiar(csv_path, posty_csv, kontekst)
        okres = co_minut * 60
        time.sleep(okres - (time.time() % okres) + 1)


def main() -> int:
    ap = argparse.ArgumentParser(description="Licznik sprzedanych biletów Polonii Warszawa")
    ap.add_argument("--csv", type=Path, default=DOMYSLNY_CSV, help="ścieżka pliku CSV z pomiarami")
    ap.add_argument("--posty-csv", type=Path, default=DOMYSLNY_POSTY_CSV, help="CSV z artykułami z RSS")
    ap.add_argument("--bez-postow", action="store_true", help="nie sprawdzaj kanału RSS")
    ap.add_argument("--bez-kontekstu", action="store_true", help="nie pobieraj tabeli, renomy, pogody i frekwencji")
    ap.add_argument("--kontekst-teraz", action="store_true", help="wymuś odświeżenie kontekstu")
    ap.add_argument("--loop", action="store_true", help="działaj w pętli")
    ap.add_argument("--co", type=int, default=15, help="odstęp w minutach dla --loop (domyślnie 15)")
    ap.add_argument("--test-html", type=Path, help="parsuj lokalny plik HTML zamiast pobierać stronę")
    a = ap.parse_args()

    if a.test_html:
        print(parsuj(a.test_html.read_text(encoding="utf-8")))
        return 0
    posty = None if a.bez_postow else a.posty_csv
    if a.loop:
        try:
            petla(a.csv, posty, not a.bez_kontekstu, a.co)
        except KeyboardInterrupt:
            log("Zatrzymano.")
        return 0
    return 0 if jeden_pomiar(a.csv, posty, not a.bez_kontekstu, a.kontekst_teraz) else 1


if __name__ == "__main__":
    sys.exit(main())
