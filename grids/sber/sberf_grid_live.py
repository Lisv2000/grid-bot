# -*- coding: utf-8 -*-
"""СБЕР-сетка SRH7 — лаунчер единого движка сеток.

Вся логика — в grid_engine/v1/grid_core.py.
Здесь только параметры контракта. Правки алгоритма делаются в движке и
действуют на все сетки.

State, log и killswitch пишутся в папку этого файла.
Секреты (токены, chat_id) — в переменных окружения или в secrets.local.json
в корне репозитория.

Запуск: python sberf_grid_live.py [--once]
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]      # корень репозитория
sys.path.insert(0, str(ROOT / "grid_engine" / "v1"))
import grid_core  # noqa: E402

HERE = str(Path(__file__).resolve().parent)

grid_core.run(dict(
    name="SBERF live",
    here=HERE,
    state=HERE + "/sberf_grid_live_state.json",
    log=HERE + "/sberf_grid_live.log",
    killswitch=HERE + "/killswitch.txt",
    ticker="SRH7",                 # SBRF-3.27, экспирация 18.03.2027
    figi_hard="FSBRF0327000",      # FindInstrument 14.12
    price_dec=1,                   # MINSTEP=1 ₽
    lots_per_level=10,             # 4 уровня × 10 лотов = 40
    max_levels=4,
    step_atr=0.5,
    tp_ladder=(1.0, 1.5, 2.0),
    sl_atr=1.5,
    mult=1.0,                      # ₽ за 1 пункт
    go_init=5457.8,
    account_id="2027138157",
))

