#!/usr/bin/env python3
"""
Polonia Warszawa – licznik sprzedanych biletów + kontekst meczów.

Przy każdym uruchomieniu (co 15 min z Harmonogramu zadań):
  polonia_bilety.csv  – licznik "X/Y sprzedanych biletów" ze strony głównej kspolonia.pl
  polonia_posty.csv   – nowe artykuły z kanału RSS kspolonia.pl (o_biletach = 1 przy wpisach o biletach)
  polonia_mecze.csv   – jeden wiersz na mecz (odświeżany przy każdym uruchomieniu)

Co 3 godziny (i od razu, gdy na stronie pojawi się nowy mecz) skrypt dociąga kontekst:
  - terminarz i wyniki I ligi z 90minut.pl -> kolejka, wynik, frekwencja, tabela przed kolejką
    (odtworzona z wyników), forma Polonii i rywala z 5 ostatnich meczów;
    każda zmiana oficjalnej tabeli trafia do polonia_tabela_historia.csv
  - terminarz Ekstraklasy -> czy Legia gra tego dnia (dom/wyjazd, godzina)
  - renomę rywala z tabeli wszech czasów Ekstraklasy (Wikipedia) -> renoma_klubow.csv (co pół roku)
  - odległość miasta rywala od Warszawy (geokodowanie Open-Meteo) -> miasta_klubow.csv
  - święta, długie weekendy, wakacje szkolne
  - pogodę na godzinę meczu z Open-Meteo (prognoza, a po meczu wartości rzeczywiste)

Raz na dobę: polonia_historia_mecze.csv – wszystkie mecze domowe Polonii w I lidze od 2023/24
(rozegrane z frekwencją + zaplanowane w bieżącym sezonie bez frekwencji), układ kolumn jak polonia_mecze.csv.
Ręcznie: python polonia_historia.py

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
# Strony sezonu 2026/2027 na 90minut.pl – W NOWYM SEZONIE PODMIEŃ OBA ADRESY na strony nowego sezonu.
LIGA_90MINUT_URL = "http://www.90minut.pl/liga/1/liga14676.html"          # Betclic I liga
EKSTRAKLASA_90MINUT_URL = "http://www.90minut.pl/liga/1/liga14675.html"   # Ekstraklasa (terminy Legii)
LEGIA = "Legia Warszawa"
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
MIASTA_CSV = DANE_DIR / "miasta_klubow.csv"
KLIMAT_CSV = DANE_DIR / "klimat_konwiktorska.csv"
HISTORIA_CSV = DANE_DIR / "polonia_historia_mecze.csv"
ARCHIWUM_CSV = DANE_DIR / "kspolonia_artykuly.csv"
ARCHIWUM_OD = dt.date(2023, 6, 1)  # starszych artykułów nie pobieramy
HISTORIA_CO_GODZIN = 24
# Sezony do historii: (strona I ligi, strona Ekstraklasy z tego samego sezonu) na 90minut.pl. Ostatni = bieżący.
SEZONY_HISTORIA = [
    ("http://www.90minut.pl/liga/1/liga12905.html", "http://www.90minut.pl/liga/1/liga12904.html"),  # 2023/2024
    ("http://www.90minut.pl/liga/1/liga13483.html", "http://www.90minut.pl/liga/1/liga13482.html"),  # 2024/2025
    ("http://www.90minut.pl/liga/1/liga14073.html", "http://www.90minut.pl/liga/1/liga14072.html"),  # 2025/2026
    (LIGA_90MINUT_URL, EKSTRAKLASA_90MINUT_URL),                                                     # bieżący
]
STAN_JSON = DANE_DIR / "polonia_stan.json"
DEBUG_HTML = DANE_DIR / "polonia_debug_ostatni.html"
LOG = DANE_DIR / "polonia_bilety.log"

KOLUMNY = ["czas_pobrania", "czas_utc", "mecz_data", "mecz_godzina", "przeciwnik",
           "sprzedane", "pojemnosc", "mecz_url"]
KOLUMNY_POSTY = ["czas_publikacji", "czas_wykrycia", "o_biletach", "o_atrakcjach", "tytul", "kategorie", "link"]
KOLUMNY_MIASTA = ["klub", "miasto", "lat", "lon"]
KOLUMNY_ARCHIWUM = ["czas_publikacji", "tytul", "kategorie", "o_biletach", "o_atrakcjach", "o_kibicach_gosci", "link", "tekst"]
KOLUMNY_KLIMAT = ["miesiac", "godzina", "temp_c", "opad_mm", "wiatr_kmh"]
KOLUMNY_TABELA = ["stan_na", "poz", "druzyna", "mecze", "pkt", "z", "r", "p", "bramki"]
KOLUMNY_RENOMA = ["miejsce", "klub", "sezony", "tytuly", "mecze", "punkty", "stan_na"]
KOLUMNY_MECZE = [
    "sezon", "kolejka", "mecz_data", "mecz_godzina", "dzien_tygodnia", "przeciwnik", "rozgrywki", "wynik",
    "poz_polonii", "pkt_polonii", "poz_rywala", "pkt_rywala",
    "forma_polonii_ost5", "forma_polonii_pkt_ost5", "forma_rywala_pkt_ost5",
    "rywal_miejsce_wszech_czasow", "rywal_sezony_ekstraklasa", "rywal_tytuly_mistrza", "odleglosc_km",
    "swieto", "dlugi_weekend", "wakacje", "legia_tego_dnia",
    "temp_c", "opad_mm", "szansa_opadu_proc", "wiatr_kmh", "pogoda", "pogoda_stan_na",
    "pierwszy_odczyt", "pierwszy_odczyt_czas", "ostatni_wzrost_czas", "godz_od_ostatniego_wzrostu_do_meczu",
    "ostatni_odczyt", "ostatni_odczyt_czas", "frekwencja", "frekwencja_zrodlo", "mecz_url",
    # stawka meczu i atrakcje (dodane na końcu, żeby nie przesuwać starszych kolumn)
    "kolejek_do_konca", "strata_polonii_do_barazy", "polonia_w_grze", "rywal_w_grze", "atrakcja", "atrakcja_artykuly",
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
RE_ATRAKCJE = re.compile(
    r"piknik|festiwal|urodzin|jubileusz|atrakcj|koncert|pokaz\w* (?:sztuczn|ogni|laser|dron)|"
    r"dzie[ńn] (?:dziecka|kibica|rodziny)|otwart\w* stadion|promocj\w* (?:bilet|cenow)|pożegnani\w* lata|majówk|\d+[- ]?leci|obchod|"
    r"bilet\w* za (?:złotówkę|1 zł|darmo)|wst[ęe]p (?:wolny|bezpłatny|darmowy)|darmow\w* (?:wej|bilet)",
    re.IGNORECASE)
RE_RELACJA = re.compile(  # relacje po fakcie (galeria, kulisy, fragmenty koncertu) – to nie zapowiedź atrakcji
    r"fragment|kulis|galeri|skrót|obiektyw|relacj|zdjęć|zaśpiewał|wystąpił|świętowaliśmy|podsumow", re.IGNORECASE)
RE_KIBICE_GOSCI = re.compile(r"kibic\w* gości|sektor\w* gości|kibic\w* przyjezdn|kibic\w* gosci|sektor\w* gosci", re.IGNORECASE)
RE_SEZON = re.compile(r"(20\d\d)/(20\d\d)")
RE_KOLEJKA = re.compile(r"Kolejka\s+(\d{1,2})\b")
RE_WIERSZ_TABELI = re.compile(
    r"(?<![\d.])(\d{1,2})\.\s+([^\d|]{3,60}?)\s+(\d{1,2})\s+(\d{1,3})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,3})-(\d{1,3})")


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
        _migruj_naglowek(sciezka, kolumny)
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


def _migruj_naglowek(sciezka: Path, kolumny: list[str]) -> None:
    """Gdy nowa wersja skryptu dodała kolumny, przepisuje istniejący plik do nowego układu."""
    if not sciezka.exists() or sciezka.stat().st_size == 0:
        return
    with sciezka.open(encoding="utf-8-sig", newline="") as f:
        naglowek = next(csv.reader(f, delimiter=";"), [])
    if naglowek != kolumny:
        if not zapisz_csv_calosc(sciezka, kolumny, czytaj_csv(sciezka)):
            raise PermissionError(sciezka)
        log(f"{sciezka.name}: zaktualizowano układ kolumn")


def zapisz_csv_calosc(sciezka: Path, kolumny: list[str], wiersze: list[dict]) -> bool:
    tmp = sciezka.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=kolumny, delimiter=";", extrasaction="ignore", restval="")
        w.writeheader()
        w.writerows(wiersze)
    try:
        os.replace(tmp, sciezka)
        return True
    except PermissionError:
        tmp.unlink(missing_ok=True)
        log(f"UWAGA: {sciezka.name} zablokowany (otwarty w Excelu?) – zaktualizuję przy następnym uruchomieniu")
        return False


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
                     "o_atrakcjach": 1 if RE_ATRAKCJE.search(f"{tytul} {tresc}") else 0,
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
_GODZINOWE = "temperature_2m,precipitation,weather_code,wind_speed_10m"


def _pogoda_z_json(j: dict) -> dict:
    h = j["hourly"]
    wynik = {}
    szansa = h.get("precipitation_probability")
    for i, t in enumerate(h["time"]):
        if h["temperature_2m"][i] is None:
            continue
        kod = h["weather_code"][i]
        wynik[t] = {"temp_c": h["temperature_2m"][i], "opad_mm": h["precipitation"][i],
                    "szansa_opadu_proc": szansa[i] if szansa and szansa[i] is not None else "",
                    "wiatr_kmh": h["wind_speed_10m"][i],
                    "pogoda": POGODA_OPIS.get(kod, f"kod {kod}") if kod is not None else ""}
    return wynik


def pobierz_pogode() -> dict:
    """Prognoza + ostatnie 7 dni (dla bieżących meczów)."""
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={STADION_LAT}&longitude={STADION_LON}"
           f"&hourly={_GODZINOWE},precipitation_probability&timezone=Europe%2FWarsaw&past_days=7&forecast_days=16")
    return _pogoda_z_json(json.loads(pobierz(url)))


def pobierz_pogode_okres(od: str, do: str) -> dict:
    """Pogoda historyczna (archiwum Open-Meteo) dla dat RRRR-MM-DD; najświeższe dni uzupełnia z prognozy."""
    url = (f"https://archive-api.open-meteo.com/v1/archive?latitude={STADION_LAT}&longitude={STADION_LON}"
           f"&start_date={od}&end_date={do}&hourly={_GODZINOWE}&timezone=Europe%2FWarsaw")
    wynik = _pogoda_z_json(json.loads(pobierz(url)))
    if (dt.date.today() - dt.date.fromisoformat(do)).days < 10:
        url2 = (f"https://api.open-meteo.com/v1/forecast?latitude={STADION_LAT}&longitude={STADION_LON}"
                f"&hourly={_GODZINOWE}&timezone=Europe%2FWarsaw&past_days=92&forecast_days=1")
        for k, v in _pogoda_z_json(json.loads(pobierz(url2))).items():
            wynik.setdefault(k, v)
    return wynik


def pogoda_na_godzine(pogoda: dict, start: dt.datetime) -> dict | None:
    godzina = (start + dt.timedelta(minutes=30)).replace(minute=0)  # zaokrąglenie do pełnej godziny
    return pogoda.get(godzina.strftime("%Y-%m-%dT%H:%M"))


def klimat(teraz: dt.datetime) -> dict:
    """Średnia wieloletnia pogoda przy stadionie: {(miesiąc, godzina): {...}} – dla meczów poza zasięgiem prognozy.
    Liczona raz w roku z archiwum Open-Meteo (5 ostatnich pełnych lat), zapisywana w klimat_konwiktorska.csv."""
    dane = czytaj_csv(KLIMAT_CSV)
    if not dane or KLIMAT_CSV.stat().st_mtime < (teraz - dt.timedelta(days=365)).timestamp():
        y = teraz.year
        url = (f"https://archive-api.open-meteo.com/v1/archive?latitude={STADION_LAT}&longitude={STADION_LON}"
               f"&start_date={y - 5}-01-01&end_date={y - 1}-12-31&hourly={_GODZINOWE}&timezone=Europe%2FWarsaw")
        h = json.loads(pobierz(url))["hourly"]
        sumy: dict = {}
        for i, t in enumerate(h["time"]):
            if h["temperature_2m"][i] is None:
                continue
            k = (int(t[5:7]), int(t[11:13]))
            a = sumy.setdefault(k, [0, 0.0, 0.0, 0.0])
            a[0] += 1
            a[1] += h["temperature_2m"][i]
            a[2] += h["precipitation"][i] or 0
            a[3] += h["wind_speed_10m"][i] or 0
        dane = [{"miesiac": m, "godzina": g, "temp_c": round(a[1] / a[0], 1), "opad_mm": round(a[2] / a[0], 2),
                 "wiatr_kmh": round(a[3] / a[0], 1)} for (m, g), a in sorted(sumy.items())]
        zapisz_csv_calosc(KLIMAT_CSV, KOLUMNY_KLIMAT, dane)
        log(f"Policzono średnią wieloletnią pogodę ({y - 5}–{y - 1})")
    return {(int(r["miesiac"]), int(r["godzina"])): {"temp_c": float(r["temp_c"]), "opad_mm": float(r["opad_mm"]),
                                                    "wiatr_kmh": float(r["wiatr_kmh"])} for r in dane}


# ================================================================ archiwum artykułów kspolonia.pl (atrakcje, kibice gości)
def _artykul_z_item(item, tz) -> dict | None:
    from email.utils import parsedate_to_datetime
    link = (item.findtext("link") or "").strip()
    if not link:
        return None
    tytul = (item.findtext("title") or "").strip().replace(";", ",")
    kategorie = ", ".join(c.text.strip() for c in item.findall("category") if c.text).replace(";", ",")
    tresc_html = " ".join(filter(None, [item.findtext("description"),
                                        item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")]))
    tekst = html_na_tekst(tresc_html, linki=False)
    try:
        pub = parsedate_to_datetime(item.findtext("pubDate") or "")
        pub = pub.astimezone(tz) if tz else pub.astimezone()
    except Exception:
        return None
    caly = f"{tytul} {tekst}"
    return {"czas_publikacji": czas_txt(pub), "tytul": tytul, "kategorie": kategorie,
            "o_biletach": 1 if RE_BILETY.search(caly) else 0,
            "o_atrakcjach": 1 if RE_ATRAKCJE.search(caly) else 0,
            "o_kibicach_gosci": 1 if RE_KIBICE_GOSCI.search(caly) else 0,
            "link": link, "tekst": tekst[:700].replace(";", ",")}


def aktualizuj_archiwum(max_stron: int = 5, przerwa_s: float = 1.0) -> list[dict]:
    """Dopisuje nowe artykuły z kanału RSS (strona po stronie, od najnowszych) do kspolonia_artykuly.csv.
    Zatrzymuje się na stronie bez nowych wpisów albo po dojściu do ARCHIWUM_OD. Zwraca całe archiwum."""
    import xml.etree.ElementTree as ET
    archiwum = czytaj_csv(ARCHIWUM_CSV)
    znane = {a["link"] for a in archiwum}
    tz = _strefa_warszawa()
    nowe: list[dict] = []
    for strona in range(1, max_stron + 1):
        url = FEED_URL if strona == 1 else f"{FEED_URL}?paged={strona}"
        try:
            kanal = ET.fromstring(pobierz(url, proby=1).encode("utf-8"))
        except Exception:
            break  # koniec archiwum (404) albo chwilowy błąd – dokończymy następnym razem
        arty = [a for a in (_artykul_z_item(i, tz) for i in kanal.iter("item")) if a]
        if not arty:
            break
        swieze = [a for a in arty if a["link"] not in znane]
        nowe += swieze
        znane |= {a["link"] for a in swieze}
        najstarszy = min(a["czas_publikacji"] for a in arty)
        if not swieze or najstarszy[:10] < ARCHIWUM_OD.isoformat():
            break
        time.sleep(przerwa_s)
    if nowe:
        nowe = [a for a in nowe if a["czas_publikacji"][:10] >= ARCHIWUM_OD.isoformat()]
        nowe.sort(key=lambda a: a["czas_publikacji"])
        dopisz_csv(ARCHIWUM_CSV, KOLUMNY_ARCHIWUM, nowe)
        log(f"Archiwum artykułów: +{len(nowe)} (łącznie {len(archiwum) + len(nowe)})")
    return archiwum + nowe


def _rdzen(t: str) -> str:
    """Początek słowa odporny na odmianę: miedz -> Miedzią, wisla -> Wisłę, ruch -> Ruchem (krótkie słowa – całe)."""
    return t if len(t) <= 4 else t[:min(len(t) - 1, 5)]


def _wspomina(slowa: list[str], nazwa: str, pomin: set[str]) -> bool:
    rdzenie = {_rdzen(t) for t in tokeny(nazwa) - pomin}
    return any(w.startswith(r) for r in rdzenie for w in slowa)


def atrakcje_meczu(archiwum: list[dict], rywal: str, start: dt.datetime, dni: int = 17,
                   inni: tuple | list = ()) -> tuple[int, str]:
    """Zapowiedzi atrakcji/promocji (piknik, festiwal, urodziny, Pożegnanie Lata…) opublikowane w ciągu `dni` dni
    przed meczem. Liczy się tylko tytuł artykułu; artykuł, którego tytuł wymienia innego rywala, a nie tego meczu,
    jest pomijany (zapowiedź dotyczy wtedy innego spotkania). Program Kumple z Trybuny nie jest atrakcją (jest co mecz)."""
    od, do = czas_txt(start - dt.timedelta(days=dni)), czas_txt(start)
    nasze = tokeny(NASZA_DRUZYNA) | {"warszawa", "warszawy", "polonii"}
    rywale = set(inni) | {k.get("klub", "") for k in czytaj_csv(RENOMA_CSV)}
    rywale = {r for r in rywale if r and podobienstwo(r, rywal) < 0.5}
    tytuly = []
    for a in archiwum:
        if not (od <= a.get("czas_publikacji", "") < do):
            continue
        tytul = a.get("tytul", "")
        if not RE_ATRAKCJE.search(tytul) or RE_RELACJA.search(tytul):
            continue
        slowa = [w for w in normuj(tytul).split() if not w.startswith(("warsz", "polon"))]
        ten = _wspomina(slowa, rywal, nasze)
        inny = any(_wspomina(slowa, r, nasze | tokeny(rywal)) for r in rywale)
        if inny and not ten:
            continue
        tytuly.append(tytul)
    return (1 if tytuly else 0), " | ".join(tytuly)[:300]


def generuj_historie(teraz: dt.datetime | None = None, przerwa_s: float = 3, stron_archiwum: int = 5) -> int:
    """Wszystkie mecze domowe Polonii z sezonów SEZONY_HISTORIA -> polonia_historia_mecze.csv.
    Rozegrane: z frekwencją. Nierozegrane (bieżący sezon): bez frekwencji – to wiersze do prognozy.
    Zwraca liczbę zapisanych meczów (0 = nic nie zapisano)."""
    teraz = teraz or teraz_lokalnie()
    renoma = wczytaj_renome(teraz)
    miasta = wczytaj_miasta()
    try:
        klim = klimat(teraz)
    except Exception as e:
        log(f"HISTORIA: BŁĄD średniej wieloletniej pogody: {e}")
        klim = {}
    try:
        prognoza = pobierz_pogode()
    except Exception as e:
        log(f"HISTORIA: BŁĄD prognozy pogody: {e}")
        prognoza = {}
    try:
        archiwum = aktualizuj_archiwum(stron_archiwum)
    except Exception as e:
        log(f"HISTORIA: BŁĄD archiwum artykułów: {e}")
        archiwum = czytaj_csv(ARCHIWUM_CSV)
    wiersze: list[dict] = []
    teraz_n = teraz.replace(tzinfo=None)
    for url_ligi, url_ekstra in SEZONY_HISTORIA:
        try:
            sezon = parsuj_sezon(pobierz(url_ligi))
        except Exception as e:
            log(f"HISTORIA: BŁĄD sezonu {url_ligi}: {e}")
            continue
        time.sleep(przerwa_s)
        try:
            legia = terminy_legii(parsuj_sezon(pobierz(url_ekstra)))
        except Exception as e:
            log(f"HISTORIA: BŁĄD Ekstraklasy {url_ekstra}: {e}")
            legia = None
        time.sleep(przerwa_s)

        nasza = dopasuj(NASZA_DRUZYNA, sezon["druzyny"])
        domowe = [m for m in sezon["mecze"] if m["gosp"] == nasza]
        rozegrane = [m for m in domowe if m["bg"] is not None]
        pogoda = {}
        if rozegrane:
            try:
                pogoda = pobierz_pogode_okres(min(m["data"] for m in rozegrane), max(m["data"] for m in rozegrane))
            except Exception as e:
                log(f"HISTORIA: BŁĄD pogody {sezon['sezon']}: {e}")
        przyszle = 0
        for mecz in domowe:
            zagrany = mecz["bg"] is not None
            if not zagrany and mecz["start"] < teraz_n - dt.timedelta(days=1):
                continue  # mecz przełożony / bez wyniku w przeszłości – pomijamy
            start = mecz["start"] if mecz["godz"] else mecz["start"].replace(hour=18)
            w = {k: "" for k in KOLUMNY_MECZE}
            w.update({"mecz_data": mecz["data"], "mecz_godzina": mecz["godz"], "przeciwnik": mecz["gosc"],
                      "dzien_tygodnia": DNI[mecz["start"].weekday()]})
            w.update(kontekst_ligowy(sezon, mecz["gosc"], mecz["data"], mecz["start"] if zagrany else teraz_n))
            uzupelnij_staly_kontekst(w, mecz["start"], renoma, miasta, legia)
            w["atrakcja"], w["atrakcja_artykuly"] = atrakcje_meczu(archiwum, mecz["gosc"], start, inni=sezon["druzyny"])
            p = pogoda_na_godzine(pogoda if zagrany else prognoza, start)
            if p:
                w.update(p)
                if not zagrany:
                    w["pogoda_stan_na"] = "prognoza " + czas_txt(teraz)
            elif not zagrany:
                godz = (start + dt.timedelta(minutes=30)).hour
                if (k := klim.get((start.month, godz))):
                    w.update(k)
                    w["pogoda"] = "średnia wieloletnia"
                    w["pogoda_stan_na"] = "średnia wieloletnia"
            for k in ("temp_c", "opad_mm", "wiatr_kmh"):
                w[k] = liczba_pl(w[k])
            if not zagrany:
                for k in ("wynik", "frekwencja", "frekwencja_zrodlo"):
                    w[k] = ""
                przyszle += 1
            wiersze.append(w)
        log(f"HISTORIA: {sezon['sezon']} – {len(rozegrane)} rozegranych meczów domowych "
            f"({sum(1 for m in rozegrane if m['widzow'])} z frekwencją), {przyszle} zaplanowanych")
    if not wiersze:
        log("HISTORIA: nic nie pobrano – plik bez zmian")
        return 0
    # rozegrane najpierw (po dacie), potem zaplanowane (po dacie) – arkusz Excela tego wymaga
    wiersze.sort(key=lambda w: (w["frekwencja"] == "", w["mecz_data"], w["mecz_godzina"]))
    zapisz_csv_calosc(HISTORIA_CSV, KOLUMNY_MECZE, wiersze)
    zapisz_miasta(miasta)
    log(f"HISTORIA: zapisano {len(wiersze)} meczów do {HISTORIA_CSV.name}")
    return len(wiersze)


# ================================================================ kontekst: sezon z 90minut.pl (terminarz, wyniki, widzowie)
def parsuj_sezon(html: str) -> dict:
    """Z jednej strony sezonu na 90minut.pl: tabela, lista drużyn i wszystkie mecze
    (kolejka, gospodarz, gość, wynik, data, godzina, liczba widzów)."""
    tekst = html_na_tekst(html, linki=False)
    tabela = parsuj_tabele(html)
    for w in tabela:
        w["druzyna"] = w["druzyna"].strip(" *-–")
    druzyny = [w["druzyna"] for w in tabela]
    ms = RE_SEZON.search(tekst)
    rok0 = int(ms.group(1)) if ms else teraz_lokalnie().year
    alt = "|".join(re.escape(d) for d in sorted(druzyny, key=len, reverse=True))
    re_mecz = re.compile(
        rf"(?<![\w-])({alt})\s+(?:(\d{{1,2}})\s*-\s*(\d{{1,2}})|-\s*(?::\s*-)?)\s+({alt})\s+(\d{{1,2}})\s+"
        rf"({'|'.join(MIESIACE)})(?:\s+(20\d\d))?\s*,?\s*(\d{{1,2}}:\d{{2}})?(?:\s*\(\s*(\d[\d\s]*?)\s*\))?")
    naglowki = [(k.start(), int(k.group(1))) for k in RE_KOLEJKA.finditer(tekst)]
    mecze: dict[tuple, dict] = {}
    for m in re_mecz.finditer(tekst):
        gosp, gosc = m.group(1), m.group(4)
        if gosp == gosc:
            continue
        kolejka = None
        for poz, k in naglowki:
            if poz < m.start():
                kolejka = k
            else:
                break
        mies = MIESIACE.index(m.group(6)) + 1
        rok = int(m.group(7)) if m.group(7) else (rok0 if mies >= 7 else rok0 + 1)
        godz = m.group(8).zfill(5) if m.group(8) else ""
        try:
            start = dt.datetime.strptime(f"{rok}-{mies:02d}-{int(m.group(5)):02d} {godz or '00:00'}", "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        mecz = {"kolejka": kolejka, "gosp": gosp, "gosc": gosc,
                "bg": int(m.group(2)) if m.group(2) else None, "bgo": int(m.group(3)) if m.group(3) else None,
                "data": start.strftime("%Y-%m-%d"), "godz": godz, "start": start,
                "widzow": int(re.sub(r"\D", "", m.group(9))) if m.group(9) else None}
        stary = mecze.get((gosp, gosc))
        if stary is None or (stary["kolejka"] is None and kolejka is not None):
            mecze[(gosp, gosc)] = mecz
    return {"sezon": f"{rok0}/{rok0 + 1}", "tabela": tabela, "druzyny": druzyny,
            "mecze": sorted(mecze.values(), key=lambda x: x["start"])}


def tabela_z_wynikow(mecze: list[dict], druzyny: list[str], przed: dt.datetime | None,
                     kolejka_przed: int | None = None) -> list[dict]:
    """Tabela odtworzona z wyników: tylko mecze rozegrane przed `przed` i z kolejek < `kolejka_przed`.
    Kolejność: punkty, bilans, bramki zdobyte (bez meczów bezpośrednich – przybliżenie)."""
    s = {d: {"druzyna": d, "mecze": 0, "pkt": 0, "bz": 0, "bs": 0} for d in druzyny}
    for m in mecze:
        if m["bg"] is None or (przed and m["start"] >= przed):
            continue
        if kolejka_przed and m["kolejka"] and m["kolejka"] >= kolejka_przed:
            continue
        for d, bz, bs in ((m["gosp"], m["bg"], m["bgo"]), (m["gosc"], m["bgo"], m["bg"])):
            if d in s:
                s[d]["mecze"] += 1
                s[d]["bz"] += bz
                s[d]["bs"] += bs
                s[d]["pkt"] += 3 if bz > bs else 1 if bz == bs else 0
    wiersze = sorted(s.values(), key=lambda w: (-w["pkt"], -(w["bz"] - w["bs"]), -w["bz"], w["druzyna"]))
    for i, w in enumerate(wiersze, 1):
        w["poz"] = i
    return wiersze


def forma(mecze: list[dict], druzyna: str, przed: dt.datetime, ile: int = 5) -> tuple[str, int]:
    """Ostatnie wyniki drużyny przed datą: np. ('WRWPW', 10). W = wygrana, R = remis, P = porażka."""
    rozegrane = [m for m in mecze if m["bg"] is not None and m["start"] < przed and druzyna in (m["gosp"], m["gosc"])]
    litery, pkt = "", 0
    for m in rozegrane[-ile:]:
        bz, bs = (m["bg"], m["bgo"]) if m["gosp"] == druzyna else (m["bgo"], m["bg"])
        litery += "W" if bz > bs else "R" if bz == bs else "P"
        pkt += 3 if bz > bs else 1 if bz == bs else 0
    return litery, pkt


def kontekst_ligowy(sezon: dict, rywal: str, data_iso: str, start: dt.datetime | None) -> dict:
    """Kolumny ligowe dla meczu domowego Polonii (start bez strefy czasowej)."""
    druzyny = sezon["druzyny"]
    nasza, ich = dopasuj(NASZA_DRUZYNA, druzyny), dopasuj(rywal, druzyny)
    w: dict = {"sezon": sezon["sezon"]}
    row = next((x for x in sezon["mecze"] if x["gosp"] == nasza and x["gosc"] == ich), None) if nasza and ich else None
    if row and data_iso and abs((dt.date.fromisoformat(row["data"]) - dt.date.fromisoformat(data_iso)).days) > 7:
        row = None  # ten sam rywal, ale inny termin – np. mecz pucharowy
    w["rozgrywki"] = "liga" if row else "puchar/inne"
    if row:
        w["kolejka"] = row["kolejka"] or ""
        if row["bg"] is not None:
            w["wynik"] = f"{row['bg']}-{row['bgo']}"
        if row["widzow"]:
            w["frekwencja"], w["frekwencja_zrodlo"] = row["widzow"], "90minut.pl"
        start = start or row["start"]
    if not start:
        return w
    tab = tabela_z_wynikow(sezon["mecze"], druzyny, start, row["kolejka"] if row else None)
    if any(t["mecze"] for t in tab):
        for t in tab:
            if t["druzyna"] == nasza:
                w["poz_polonii"], w["pkt_polonii"] = t["poz"], t["pkt"]
            if t["druzyna"] == ich:
                w["poz_rywala"], w["pkt_rywala"] = t["poz"], t["pkt"]
    # stawka meczu: walka o awans / baraże / utrzymanie w końcówce sezonu
    kolejek_lacznie = 2 * (len(druzyny) - 1)
    if row and row["kolejka"]:
        w["kolejek_do_konca"] = kolejek_lacznie - row["kolejka"]
    pkt = {t["druzyna"]: t["pkt"] for t in tab}
    pkt_poz = {t["poz"]: t["pkt"] for t in tab}
    if any(t["mecze"] for t in tab) and nasza and 6 in pkt_poz:
        koncowka = w.get("kolejek_do_konca", "") != "" and w["kolejek_do_konca"] <= 10
        w["strata_polonii_do_barazy"] = pkt_poz[6] - pkt[nasza]
        w["polonia_w_grze"] = 1 if koncowka and pkt_poz[6] - pkt[nasza] <= 6 else 0
        if ich:
            strefa_spadkowa = pkt_poz.get(len(druzyny) - 2, 0)  # pierwsze miejsce spadkowe (16. przy 18 drużynach)
            w["rywal_w_grze"] = 1 if koncowka and (pkt_poz[6] - pkt[ich] <= 6 or pkt[ich] - strefa_spadkowa <= 3) else 0
    else:
        w["polonia_w_grze"] = 0
        w["rywal_w_grze"] = 0
    if nasza:
        w["forma_polonii_ost5"], w["forma_polonii_pkt_ost5"] = forma(sezon["mecze"], nasza, start)
    if ich:
        w["forma_rywala_pkt_ost5"] = forma(sezon["mecze"], ich, start)[1]
    return w


def terminy_legii(sezon_ekstraklasy: dict) -> dict[str, str]:
    """{data: 'dom 17:30' / 'wyjazd 20:15'} dla meczów Legii w sezonie."""
    legia = dopasuj(LEGIA, sezon_ekstraklasy["druzyny"])
    wynik = {}
    for m in sezon_ekstraklasy["mecze"]:
        if legia in (m["gosp"], m["gosc"]):
            wynik[m["data"]] = f"{'dom' if m['gosp'] == legia else 'wyjazd'} {m['godz']}".strip()
    return wynik


# ================================================================ kontekst: kalendarz (święta, długie weekendy, wakacje)
def _wielkanoc(y: int) -> dt.date:
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mies = (h + l - 7 * m + 114) // 31
    return dt.date(y, mies, (h + l - 7 * m + 114) % 31 + 1)


def swieta_pl(y: int) -> dict[dt.date, str]:
    w = _wielkanoc(y)
    s = {dt.date(y, 1, 1): "Nowy Rok", dt.date(y, 1, 6): "Trzech Króli", w: "Wielkanoc",
         w + dt.timedelta(days=1): "Poniedziałek Wielkanocny", dt.date(y, 5, 1): "Święto Pracy",
         dt.date(y, 5, 3): "Święto Konstytucji 3 Maja", w + dt.timedelta(days=49): "Zielone Świątki",
         w + dt.timedelta(days=60): "Boże Ciało", dt.date(y, 8, 15): "Wniebowzięcie NMP",
         dt.date(y, 11, 1): "Wszystkich Świętych", dt.date(y, 11, 11): "Święto Niepodległości",
         dt.date(y, 12, 25): "Boże Narodzenie", dt.date(y, 12, 26): "Drugi dzień Bożego Narodzenia"}
    if y >= 2025:
        s[dt.date(y, 12, 24)] = "Wigilia"
    return s


def info_kalendarz(d: dt.date) -> dict:
    sw = {**swieta_pl(d.year - 1), **swieta_pl(d.year), **swieta_pl(d.year + 1)}
    wolny = lambda x: x.weekday() >= 5 or x in sw  # noqa: E731

    def dlugosc_wolnego(x: dt.date) -> int:
        if not wolny(x):
            return 0
        a = b = x
        while wolny(a - dt.timedelta(days=1)):
            a -= dt.timedelta(days=1)
        while wolny(b + dt.timedelta(days=1)):
            b += dt.timedelta(days=1)
        return (b - a).days + 1

    ost_piatek_czerwca = dt.date(d.year, 6, 30) - dt.timedelta(days=(dt.date(d.year, 6, 30).weekday() - 4) % 7)
    return {"swieto": sw.get(d, ""),
            "dlugi_weekend": 1 if max(dlugosc_wolnego(d), dlugosc_wolnego(d + dt.timedelta(days=1))) >= 3 else 0,
            "wakacje": 1 if ost_piatek_czerwca <= d <= dt.date(d.year, 8, 31) else 0}


# ================================================================ kontekst: odległość rywala od Warszawy
NADPISANIA_MIAST = {"resovia": "Rzeszów", "cracovia": "Kraków", "termalica": "Nieciecza", "lks lodz": "Łódź"}


def wczytaj_miasta() -> dict[str, dict]:
    return {r["klub"]: r for r in czytaj_csv(MIASTA_CSV)}


def zapisz_miasta(miasta: dict[str, dict]) -> None:
    zapisz_csv_calosc(MIASTA_CSV, KOLUMNY_MIASTA, list(miasta.values()))


def _geokoduj(nazwa: str) -> tuple[float, float] | None:
    from urllib.parse import quote
    url = (f"https://geocoding-api.open-meteo.com/v1/search?name={quote(nazwa)}"
           "&count=10&language=pl&format=json&countryCode=PL")
    wyniki = [r for r in json.loads(pobierz(url)).get("results", []) if normuj(r.get("name", "")) == normuj(nazwa)]
    if not wyniki:
        return None
    r = max(wyniki, key=lambda r: r.get("population") or 0)
    return r["latitude"], r["longitude"]


def odleglosc_km(klub: str, miasta: dict[str, dict]) -> int | str:
    if klub not in miasta:
        n = normuj(klub)
        kandydaci = [v for k, v in NADPISANIA_MIAST.items() if k in n]
        slowa = klub.split()
        kandydaci += [" ".join(slowa[-2:]), slowa[-1]] if len(slowa) >= 2 else [klub]
        miasta[klub] = {"klub": klub, "miasto": "", "lat": "", "lon": ""}
        for kand in kandydaci:
            try:
                wsp = _geokoduj(kand)
            except Exception as e:
                log(f"BŁĄD geokodowania {kand}: {e}")
                del miasta[klub]  # spróbuj ponownie następnym razem
                return ""
            if wsp:
                miasta[klub] = {"klub": klub, "miasto": kand, "lat": wsp[0], "lon": wsp[1]}
                break
    r = miasta[klub]
    if r.get("lat") in ("", None):
        return ""
    import math
    lat1, lon1, lat2, lon2 = map(math.radians, (STADION_LAT, STADION_LON, float(r["lat"]), float(r["lon"])))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return round(6371 * 2 * math.asin(math.sqrt(a)))


# ================================================================ kontekst: wspólne uzupełnianie meczu
def uzupelnij_staly_kontekst(m: dict, start: dt.datetime | None, renoma, miasta, legia) -> None:
    """Renoma, odległość, kalendarz i mecz Legii – to, co nie zależy od chwili pomiaru."""
    rywal = m.get("przeciwnik", "")
    if renoma and m.get("rywal_sezony_ekstraklasa", "") == "":
        klub = dopasuj(rywal, [r["klub"] for r in renoma])
        r = next((x for x in renoma if x["klub"] == klub), None)
        m["rywal_miejsce_wszech_czasow"] = r["miejsce"] if r else ""
        m["rywal_sezony_ekstraklasa"] = r["sezony"] if r else 0
        m["rywal_tytuly_mistrza"] = r["tytuly"] if r else 0
    if miasta is not None and rywal and m.get("odleglosc_km", "") == "":
        m["odleglosc_km"] = odleglosc_km(rywal, miasta)
    if start:
        m.update(info_kalendarz(start.date()))
        if legia is not None:
            m["legia_tego_dnia"] = legia.get(start.strftime("%Y-%m-%d"), "")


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
    sezon = None
    try:
        sezon = parsuj_sezon(pobierz(LIGA_90MINUT_URL))
        zapisz_historie_tabeli(stan, sezon["tabela"], teraz)
    except Exception as e:
        log(f"BŁĄD tabeli/terminarza ligi: {e}")

    legia = None
    try:
        legia = terminy_legii(parsuj_sezon(pobierz(EKSTRAKLASA_90MINUT_URL)))
    except Exception as e:
        log(f"BŁĄD terminarza Ekstraklasy (Legia): {e}")

    renoma = wczytaj_renome(teraz)
    miasta = wczytaj_miasta()
    try:
        archiwum = aktualizuj_archiwum(3)
    except Exception as e:
        log(f"BŁĄD archiwum artykułów: {e}")
        archiwum = czytaj_csv(ARCHIWUM_CSV)

    pogoda = None
    if any((s := start_meczu(m, tz)) and teraz < s + dt.timedelta(hours=3) for m in mecze.values()):
        try:
            pogoda = pobierz_pogode()
        except Exception as e:
            log(f"BŁĄD pogody: {e}")

    for m in mecze.values():
        start = start_meczu(m, tz)
        naiwny = start.replace(tzinfo=None) if start else None
        if sezon:
            m.update(kontekst_ligowy(sezon, m.get("przeciwnik", ""), m.get("mecz_data", ""), naiwny))
        uzupelnij_staly_kontekst(m, naiwny, renoma, miasta, legia)
        if naiwny:
            m["atrakcja"], m["atrakcja_artykuly"] = atrakcje_meczu(archiwum, m.get("przeciwnik", ""), naiwny,
                                                                  inni=sezon["druzyny"] if sezon else ())
        if pogoda and start and teraz < start + dt.timedelta(hours=3):
            p = pogoda_na_godzine(pogoda, start)
            if p:
                m.update(p)
                m["pogoda_stan_na"] = czas_txt(teraz)

    zapisz_miasta(miasta)

    ostatnio = z_txt(stan.get("historia_ostatnio", ""), tz)
    if not ostatnio or teraz - ostatnio >= dt.timedelta(hours=HISTORIA_CO_GODZIN):
        try:
            if generuj_historie(teraz):
                stan["historia_ostatnio"] = czas_txt(teraz)
        except Exception as e:
            log(f"BŁĄD historii: {e}")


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
        try:  # archiwum prognoz (raz na dobę + 7 dni, 3 dni, 1 dzień i 3 godziny przed meczem)
            import polonia_prognozy
            polonia_prognozy.aktualizuj_archiwum_prognoz(teraz)
        except Exception as e:
            log(f"BŁĄD archiwum prognoz: {e}")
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
