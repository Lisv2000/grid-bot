# -*- coding: utf-8 -*-
"""ГАЗПРОМ-сетка GZH7 — лаунчер единого движка сеток.

Вся логика — в grid_engine/v1/grid_core.py.
Здесь только параметры контракта. Правки алгоритма делаются в движке и
действуют на все сетки.

State, log и killswitch пишутся в папку этого файла.
Секреты (токены, chat_id) — в переменных окружения или в secrets.local.json
в корне репозитория.

Запуск: python gazr_grid_live.py [--once]
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]      # корень репозитория
sys.path.insert(0, str(ROOT / "grid_engine" / "v1"))
import grid_core  # noqa: E402

HERE = str(Path(__file__).resolve().parent)

grid_core.run(dict(
    name="ГАЗПРОМ-сетка",
    here=HERE,
    state=HERE + "/gazr_grid_live_state.json",
    log=HERE + "/gazr_grid_live.log",
    killswitch=HERE + "/killswitch.txt",
    ticker="GZH7",                 # GAZR-3.27, экспирация 18.03.2027
    figi_hard="FGAZR0327000",      # T-Invest FindInstrument 15.12
    price_dec=0,                   # MINSTEP=1 пункт
    lots_per_level=10,             # 4 уровня × 10 лотов = 40
    max_levels=4,
    step_atr=0.5,
    tp_ladder=(1.0, 1.5, 2.0),
    sl_atr=2.0,
    mult=1.0,                      # 1 пункт = 1 ₽
    go_init=1965.51,
    account_id="2027138157",
))

