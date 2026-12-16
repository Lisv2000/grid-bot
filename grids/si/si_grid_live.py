# -*- coding: utf-8 -*-
"""Si-сетка SiH7 — лаунчер единого движка сеток.

Вся логика — в grid_engine/v1/grid_core.py.
Здесь только параметры контракта. Правки алгоритма делаются в движке и
действуют на все сетки.

State, log и killswitch пишутся в папку этого файла.
Секреты (токены, chat_id) — в переменных окружения или в secrets.local.json
в корне репозитория.

Запуск: python si_grid_live.py [--once]
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]      # корень репозитория
sys.path.insert(0, str(ROOT / "grid_engine" / "v1"))
import grid_core  # noqa: E402

HERE = str(Path(__file__).resolve().parent)

grid_core.run(dict(
    name="Si-сетка",
    here=HERE,
    state=HERE + "/si_grid_live_state.json",
    log=HERE + "/si_grid_live.log",
    killswitch=HERE + "/killswitch.txt",
    ticker="SiH7",                 # Si-3.27, экспирация 17.03.2027
    figi_hard="FUTSi0327000",      # FindInstrument 11.12
    price_dec=0,                   # MINSTEP=1 пункт
    lots_per_level=2,              # 5 уровней × 2 лота = 10
    max_levels=5,
    step_atr=0.35,                 # бэктест SiH7: WR 96.0%, PF 5.83
    tp_ladder=(1.2, 1.8, 2.4),
    sl_atr=2.0,
    mult=1.0,
    go_init=13263.11,
    account_id="2027138157",
))

