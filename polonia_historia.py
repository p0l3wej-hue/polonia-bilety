#!/usr/bin/env python3
"""
Polonia Warszawa – jednorazowe uzupełnienie historii meczów domowych w I lidze.

Dla każdego rozegranego meczu domowego Polonii w sezonach z listy SEZONY zapisuje do
polonia_historia_mecze.csv te same kolumny co polonia_mecze.csv:
sezon, kolejka, data, godzina, dzień tygodnia, rywal, wynik, frekwencja, tabela przed kolejką,
forma z 5 ostatnich meczów, renoma rywala, odległość, święta / długi weekend / wakacje,
mecz Legii tego dnia i pogoda na godzinę meczu (archiwum Open-Meteo).
Kolumny sprzedaży (odczyty licznika) zostają puste – tamtych danych już nie da się odzyskać.

Uruchomienie: python polonia_historia.py   (plik jest nadpisywany przy każdym uruchomieniu)
Wymaga polonia_bilety.py w tym samym folderze.
"""

from __future__ import annotations

import sys
import time

import polonia_bilety as pb

# (strona Betclic/Fortuna I ligi, strona Ekstraklasy z tego samego sezonu) na 90minut.pl
SEZONY = [
    ("http://www.90minut.pl/liga/1/liga12905.html", "http://www.90minut.pl/liga/1/liga12904.html"),  # 2023/2024
    ("http://www.90minut.pl/liga/1/liga13483.html", "http://www.90minut.pl/liga/1/liga13482.html"),  # 2024/2025
    ("http://www.90minut.pl/liga/1/liga14073.html", "http://www.90minut.pl/liga/1/liga14072.html"),  # 2025/2026
    (pb.LIGA_90MINUT_URL, pb.EKSTRAKLASA_90MINUT_URL),                                               # bieżący
]
WYJSCIE = pb.DANE_DIR / "polonia_historia_mecze.csv"
PRZERWA_S = 3  # odstęp między pobraniami stron, żeby nie obciążać 90minut.pl


def main() -> int:
    teraz = pb.teraz_lokalnie()
    renoma = pb.wczytaj_renome(teraz)
    miasta = pb.wczytaj_miasta()
    wiersze: list[dict] = []
    bledy = 0

    for url_ligi, url_ekstra in SEZONY:
        try:
            sezon = pb.parsuj_sezon(pb.pobierz(url_ligi))
        except Exception as e:
            pb.log(f"HISTORIA: BŁĄD sezonu {url_ligi}: {e}")
            bledy += 1
            continue
        time.sleep(PRZERWA_S)

        try:
            legia = pb.terminy_legii(pb.parsuj_sezon(pb.pobierz(url_ekstra)))
        except Exception as e:
            pb.log(f"HISTORIA: BŁĄD Ekstraklasy {url_ekstra}: {e}")
            legia = None
        time.sleep(PRZERWA_S)

        nasza = pb.dopasuj(pb.NASZA_DRUZYNA, sezon["druzyny"])
        domowe = [m for m in sezon["mecze"] if m["gosp"] == nasza and m["bg"] is not None]
        if not domowe:
            pb.log(f"HISTORIA: {sezon['sezon']} – brak rozegranych meczów domowych Polonii ({url_ligi})")
            continue

        pogoda = {}
        try:
            pogoda = pb.pobierz_pogode_okres(min(m["data"] for m in domowe), max(m["data"] for m in domowe))
        except Exception as e:
            pb.log(f"HISTORIA: BŁĄD pogody {sezon['sezon']}: {e}")

        for mecz in domowe:
            w = {k: "" for k in pb.KOLUMNY_MECZE}
            w.update({"mecz_data": mecz["data"], "mecz_godzina": mecz["godz"], "przeciwnik": mecz["gosc"],
                      "dzien_tygodnia": pb.DNI[mecz["start"].weekday()]})
            w.update(pb.kontekst_ligowy(sezon, mecz["gosc"], mecz["data"], mecz["start"]))
            pb.uzupelnij_staly_kontekst(w, mecz["start"], renoma, miasta, legia)
            if mecz["godz"] and (p := pb.pogoda_na_godzine(pogoda, mecz["start"])):
                w.update(p)
            for k in ("temp_c", "opad_mm", "wiatr_kmh"):
                w[k] = pb.liczba_pl(w[k])
            wiersze.append(w)
        pb.log(f"HISTORIA: {sezon['sezon']} – {len(domowe)} meczów domowych "
               f"({sum(1 for m in domowe if m['widzow'])} z frekwencją)")

    wiersze.sort(key=lambda w: (w["mecz_data"], w["mecz_godzina"]))
    pb.zapisz_csv_calosc(WYJSCIE, pb.KOLUMNY_MECZE, wiersze)
    pb.zapisz_miasta(miasta)
    pb.log(f"HISTORIA: zapisano {len(wiersze)} meczów do {WYJSCIE.name}")
    return 1 if bledy == len(SEZONY) or not wiersze else 0


if __name__ == "__main__":
    sys.exit(main())
