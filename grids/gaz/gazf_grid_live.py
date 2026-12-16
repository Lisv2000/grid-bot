# -*- coding: utf-8 -*-
"""ГАЗ-сетка NGF7 — лаунчер единого движка сеток.

Вся логика — в grid_engine/v1/grid_core.py.
Здесь только параметры контракта. Правки алгоритма делаются в движке и
действуют на все сетки.

State, log и killswitch пишутся в папку этого файла.
Секреты (токены, chat_id) — в переменных окружения или в secrets.local.json
в корне репозитория.

Запуск: python gazf_grid_live.py [--once]
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]      # корень репозитория
sys.path.insert(0, str(ROOT / "grid_engine" / "v1"))
import grid_core  # noqa: E402

HERE = str(Path(__file__).resolve().parent)

grid_core.run(dict(
    name="ГАЗ-сетка",
    here=HERE,
    state=HERE + "/gazf_grid_live_state.json",
    log=HERE + "/gazf_grid_live.log",
    killswitch=HERE + "/killswitch.txt",
    ticker="NGF7",                 # NG-1.27, экспирация 27.01.2027
    figi_hard="FNG012700000",      # FindInstrument 10.12
    price_dec=3,                   # MINSTEP=0.001
    lots_per_level=1,              # 4 уровня × 1 лот
    max_levels=4,
    step_atr=0.5,
    tp_ladder=(1.0, 1.5, 2.0),
    sl_atr=2.0,
    mult=8279.61,                  # ₽ за 1.0 цены (STEPPRICE 8.27961 / MINSTEP 0.001)
    go_init=8067.57,
    account_id="2027138157",
))

