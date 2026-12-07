# Fonts

Fira Code 6.002 (Nerd Fonts 3.5.1 build), Copyright 2014-2021 The Fira Code Project Authors,
https://github.com/tonsky/FiraCode. Licensed under the SIL Open Font License 1.1 (`OFL.txt`).

These are subsets made with fontTools `pyftsubset`: Latin, common punctuation, arrows, braille (the spinner) and check
marks only, with every OpenType feature kept so the code ligatures still work. The car has no
programmer fonts installed, so the page serves its own. To rebuild one weight:

    pyftsubset FiraCodeNerdFont-Regular.ttf --flavor=woff2 --layout-features='*' \
      --unicodes='U+0020-007E,U+00A0-00FF,U+2010-2027,U+2030-203A,U+2190-21FF,U+2212,U+2264,U+2265,U+2260,U+2713-2717,U+25CF,U+00D7,U+2800-28FF' \
      --output-file=FiraCode-Regular.woff2
