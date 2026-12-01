#!/usr/bin/env python3
"""
Polonia Warszawa – archiwum prognoz frekwencji (zapisywane automatycznie, żeby po meczu porównać je z wynikiem).

Model jest ten sam co w Excelu (arkusze Analiza/Prognozy i Trybuny):
  - całość: regresja liniowa na wszystkich meczach z frekwencją z polonia_historia_mecze.csv, 7 czynników:
    renoma rywala (log2(1 + sezony w Ekstraklasie)), pozycja Polonii, temperatura, sezon (rok),
    Polonia w grze, rywal w grze, atrakcja meczowa;
  - Trybuna Główna i Kamienna: regresja na meczach z grafik klubu (grafiki_kibicowskie.csv), 4 czynniki
    (renoma, pozycja Polonii, temperatura, sezon);
  - kibice gości: średnia z grafik dla tego rywala, a bez grafik – średnia dla rywali o podobnej renomie.

Kiedy zapisuje (dla każdego nadchodzącego meczu ligowego):
  - raz na dobę ("dzienna"),
  - w punktach kontrolnych przed meczem: 7 dni, 3 dni, 1 dzień i 3 godziny (pierwszy pomiar po przekroczeniu progu).
Po meczu, gdy 90minut.pl poda frekwencję, uzupełnia w archiwum kolumny frekwencja i blad.
Tylko biblioteka standardowa (działa w GitHub Actions bez instalowania pakietów).
"""
from __future__ import annotations

import datetime as dt
import math

import polonia_bilety as pb

ARCHIWUM_PROGNOZ_CSV = pb.DANE_DIR / "prognozy_archiwum.csv"
GRAFIKI_CSV = pb.DANE_DIR / "grafiki_kibicowskie.csv"
WERSJA_MODELU = "2026-12-01: 7 czynników (log renoma, pozycja, temp., sezon, stawka x2, atrakcja); trybuny 4 czynniki"
ETAPY = [("T-7d", 7 * 24), ("T-3d", 3 * 24), ("T-1d", 24), ("T-3h", 3)]
KOLUMNY_ARCHIWUM = [
    "czas_prognozy", "etap", "mecz_data", "mecz_godzina", "przeciwnik", "godz_do_meczu",
    "prognoza", "prognoza_glowna", "prognoza_kamienna", "prognoza_goscie", "prognoza_suma_trybun",
    "temp_c", "pogoda", "sprzedane_teraz", "pula_teraz", "meczow_w_modelu", "wersja_modelu",
    "frekwencja", "blad", "blad_suma_trybun",
]


# ---------------------------------------------------------------- pomocnicze
def _f(x, domyslna=None):
    if x in ("", None):
        return domyslna
    try:
        return float(str(x).replace(",", "."))
    except ValueError:
        return domyslna


def _ols(X: list[list[float]], y: list[float]) -> list[float] | None:
    """Najmniejsze kwadraty (z wyrazem wolnym). Kolumny stałe (np. same zera) dostają współczynnik 0 – jak REGLINP w Excelu."""
    if len(y) < 3:
        return None
    k = len(X[0])
    uzyte = [j for j in range(k) if max(r[j] for r in X) - min(r[j] for r in X) > 1e-12]
    A = [[1.0] + [r[j] for j in uzyte] for r in X]
    m = len(A[0])
    ata = [[sum(a[i] * a[j] for a in A) for j in range(m)] for i in range(m)]
    aty = [sum(a[i] * yy for a, yy in zip(A, y)) for i in range(m)]
    # eliminacja Gaussa z wyborem elementu głównego
    M = [row[:] + [v] for row, v in zip(ata, aty)]
    for c in range(m):
        p = max(range(c, m), key=lambda r: abs(M[r][c]))
        if abs(M[p][c]) < 1e-9:
            return None
        M[c], M[p] = M[p], M[c]
        for r in range(m):
            if r != c:
                f = M[r][c] / M[c][c]
                M[r] = [a - f * b for a, b in zip(M[r], M[c])]
    b = [M[i][m] / M[i][i] for i in range(m)]
    wsp = [0.0] * (k + 1)
    wsp[0] = b[0]
    for idx, j in enumerate(uzyte):
        wsp[j + 1] = b[idx + 1]
    return wsp


def _prognoza(wsp, x):
    return wsp[0] + sum(w * v for w, v in zip(wsp[1:], x))


def _cechy(w: dict, sr_temp: float) -> list[float]:
    sezony = _f(w.get("rywal_sezony_ekstraklasa"), 0.0)
    return [
        math.log2(1 + sezony),
        _f(w.get("poz_polonii"), 9.5),
        _f(w.get("temp_c"), sr_temp),
        float(str(w.get("sezon", "0"))[:4] or 0),
        1.0 if _f(w.get("polonia_w_grze"), 0) == 1 else 0.0,
        1.0 if _f(w.get("rywal_w_grze"), 0) == 1 else 0.0,
        1.0 if _f(w.get("atrakcja"), 0) == 1 else 0.0,
    ]


def _start(w: dict, tz) -> dt.datetime | None:
    try:
        godz = (w.get("mecz_godzina") or "18:00")[:5]
        return dt.datetime.strptime(f"{w['mecz_data']} {godz}", "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    except (KeyError, ValueError):
        return None


# ---------------------------------------------------------------- modele
def zbuduj_modele(historia: list[dict]) -> dict | None:
    rozegrane = [w for w in historia if _f(w.get("frekwencja")) is not None]
    temps = [_f(w.get("temp_c")) for w in historia if _f(w.get("temp_c")) is not None]
    sr_temp = sum(temps) / len(temps) if temps else 10.0
    X = [_cechy(w, sr_temp) for w in rozegrane]
    y = [_f(w["frekwencja"]) for w in rozegrane]
    wsp = _ols(X, y)
    if not wsp:
        return None
    modele = {"sr_temp": sr_temp, "calosc": wsp, "n": len(y)}

    # trybuny i goście z grafik klubu
    po_dacie = {w["mecz_data"]: w for w in rozegrane}
    grafiki = [g for g in pb.czytaj_csv(GRAFIKI_CSV)
               if g.get("rozgrywki") == "liga" and _f(g.get("trybuna_glowna")) is not None
               and _f(g.get("trybuna_kamienna")) is not None and g.get("mecz_data") in po_dacie]
    if len(grafiki) >= 8:
        Xt = [_cechy(po_dacie[g["mecz_data"]], sr_temp)[:4] for g in grafiki]
        modele["glowna"] = _ols(Xt, [_f(g["trybuna_glowna"]) for g in grafiki])
        modele["kamienna"] = _ols(Xt, [_f(g["trybuna_kamienna"]) for g in grafiki])
        goscie = []
        for g in grafiki:
            na = _f(g.get("na_meczu"))
            if na is not None:
                goscie.append((g.get("przeciwnik", ""), _f(po_dacie[g["mecz_data"]].get("rywal_sezony_ekstraklasa"), 0.0),
                               na - _f(g["trybuna_glowna"]) - _f(g["trybuna_kamienna"])))
        modele["goscie"] = goscie
    return modele


def _goscie(modele: dict, rywal: str, sezony: float) -> float | None:
    dane = modele.get("goscie") or []
    ten = [v for r, _, v in dane if pb.podobienstwo(r, rywal) >= 0.5]
    if ten:
        return sum(ten) / len(ten)
    grupa = [v for _, s, v in dane if (s >= 30) == (sezony >= 30)]
    return sum(grupa) / len(grupa) if grupa else None


def prognozuj(modele: dict, w: dict) -> dict:
    x = _cechy(w, modele["sr_temp"])
    wynik = {"prognoza": round(_prognoza(modele["calosc"], x))}
    if modele.get("glowna") and modele.get("kamienna"):
        g = max(0, round(_prognoza(modele["glowna"], x[:4])))
        k = max(0, round(_prognoza(modele["kamienna"], x[:4])))
        go = _goscie(modele, w.get("przeciwnik", ""), _f(w.get("rywal_sezony_ekstraklasa"), 0.0))
        wynik.update({"prognoza_glowna": g, "prognoza_kamienna": k})
        if go is not None:
            wynik.update({"prognoza_goscie": round(go), "prognoza_suma_trybun": g + k + round(go)})
    return wynik


# ---------------------------------------------------------------- archiwum
def aktualizuj_archiwum_prognoz(teraz: dt.datetime | None = None) -> None:
    tz = pb._strefa_warszawa()
    teraz = teraz or pb.teraz_lokalnie()
    historia = pb.czytaj_csv(pb.HISTORIA_CSV)
    if not historia:
        return
    archiwum = pb.czytaj_csv(ARCHIWUM_PROGNOZ_CSV)
    zmiany = False

    # 1) uzupełnij wynik w zapisanych prognozach
    frekw = {(w["mecz_data"], w.get("przeciwnik", "")): _f(w.get("frekwencja")) for w in historia}
    for a in archiwum:
        f = frekw.get((a.get("mecz_data"), a.get("przeciwnik")))
        if f is not None and not a.get("frekwencja"):
            a["frekwencja"] = str(int(f))
            if _f(a.get("prognoza")) is not None:
                a["blad"] = str(int(_f(a["prognoza"]) - f))
            if _f(a.get("prognoza_suma_trybun")) is not None:
                a["blad_suma_trybun"] = str(int(_f(a["prognoza_suma_trybun"]) - f))
            zmiany = True

    # 2) nowe prognozy dla nadchodzących meczów
    przyszle = []
    for w in historia:
        s = _start(w, tz)
        if s and _f(w.get("frekwencja")) is None and teraz < s:
            przyszle.append((w, s))
    if przyszle:
        modele = zbuduj_modele(historia)
        licznik = pb.czytaj_csv(pb.DOMYSLNY_CSV)
        nowe = []
        for w, start in przyszle:
            juz = [a for a in archiwum if a.get("mecz_data") == w["mecz_data"] and a.get("przeciwnik") == w.get("przeciwnik")]
            godz = (start - teraz).total_seconds() / 3600
            etap = None
            minione = [nazwa for nazwa, prog in ETAPY if godz <= prog]  # najbliższy meczowi próg, który już minął
            if minione and not any(a.get("etap") == minione[-1] for a in juz):
                etap = minione[-1]
            if etap is None and not any(a.get("czas_prognozy", "")[:10] == teraz.strftime("%Y-%m-%d") for a in juz):
                etap = "dzienna"
            if etap is None or not modele:
                continue
            odczyty = [o for o in licznik if o.get("mecz_data") == w["mecz_data"]]
            ost = odczyty[-1] if odczyty else {}
            nowe.append({
                "czas_prognozy": pb.czas_txt(teraz), "etap": etap, "mecz_data": w["mecz_data"],
                "mecz_godzina": w.get("mecz_godzina", ""), "przeciwnik": w.get("przeciwnik", ""),
                "godz_do_meczu": pb.liczba_pl(round(godz, 1)), **{k: str(v) for k, v in prognozuj(modele, w).items()},
                "temp_c": w.get("temp_c", ""), "pogoda": w.get("pogoda", ""),
                "sprzedane_teraz": ost.get("sprzedane", ""), "pula_teraz": ost.get("pojemnosc", ""),
                "meczow_w_modelu": str(modele["n"]), "wersja_modelu": WERSJA_MODELU,
            })
        if nowe:
            archiwum += nowe
            zmiany = True
            for n in nowe:
                pb.log(f"PROGNOZA {n['etap']}: {n['przeciwnik']} {n['mecz_data']} – {n['prognoza']} widzów")
    if zmiany:
        pb.zapisz_csv_calosc(ARCHIWUM_PROGNOZ_CSV, KOLUMNY_ARCHIWUM, archiwum)


if __name__ == "__main__":
    aktualizuj_archiwum_prognoz()
