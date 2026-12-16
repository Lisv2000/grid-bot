# -*- coding: utf-8 -*-
"""NASDAQ-сетка NAH7 — лаунчер единого движка сеток.

Вся логика — в grid_engine/v1/grid_core.py.
Здесь только параметры контракта. Правки алгоритма делаются в движке и
действуют на все сетки.

State, log и killswitch пишутся в папку этого файла.
Секреты (токены, chat_id) — в переменных окружения или в secrets.local.json
в корне репозитория.

Запуск: python nasd_grid_live.py [--once]
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]      # корень репозитория
sys.path.insert(0, str(ROOT / "grid_engine" / "v1"))
import grid_core  # noqa: E402

HERE = str(Path(__file__).resolve().parent)

grid_core.run(dict(
    name="NASDAQ-сетка",
    here=HERE,
    state=HERE + "/nasd_grid_live_state.json",
    log=HERE + "/nasd_grid_live.log",
    killswitch=HERE + "/killswitch.txt",
    ticker="NAH7",                 # NASD-3.27 Nasdaq 100, экспирация 19.03.2027
    figi_hard="FNASD0327000",      # T-Invest FindInstrument 15.12
    price_dec=0,                   # MINSTEP=1 пункт
    lots_per_level=5,              # 4 уровня × 5 лотов = 20
    max_levels=4,
    step_atr=0.5,
    tp_ladder=(1.0, 1.5, 2.0),
    sl_atr=2.0,
    mult=0.83482,                  # ₽ за 1 пункт (STEPPRICE 0.83482 / MINSTEP 1)
    go_init=2248.14,
    account_id="2027138157",
))

