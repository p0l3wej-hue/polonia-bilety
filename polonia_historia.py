#!/usr/bin/env python3
"""
Polonia Warszawa – ręczne odświeżenie pliku polonia_historia_mecze.csv.

Plik zawiera wszystkie mecze domowe Polonii w I lidze od sezonu 2023/24:
rozegrane (z frekwencją) i zaplanowane w bieżącym sezonie (bez frekwencji – do prognozy).
Przy ręcznym uruchomieniu pobiera też pełne archiwum artykułów kspolonia.pl (atrakcje meczowe)
– przy pierwszym razie trwa to kilka minut.
Skrypt polonia_bilety.py odświeża plik sam raz na dobę (dociągając tylko nowe artykuły).
Listę sezonów zmienia się w polonia_bilety.py (SEZONY_HISTORIA).
"""
import sys

import polonia_bilety as pb

if __name__ == "__main__":
    sys.exit(0 if pb.generuj_historie(stron_archiwum=400) else 1)
