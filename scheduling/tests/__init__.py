"""Testes do módulo de escalas.

Os cenários usam datas fictícias de dezembro de 2026. Para que continuem
tratando essas atividades como futuras (antes da regra de "atividade já
aconteceu"), o relógio do módulo fica congelado em 1º/12/2026 durante a suíte.
Os testes que exercitam a regra sobrescrevem `local_now` explicitamente.
"""
from datetime import datetime
from unittest.mock import patch

from scheduling.services import activity_time

FICTIONAL_NOW = datetime(
    2026, 12, 1, 12, 0, tzinfo=activity_time.SAO_PAULO,
)

_clock_patch = patch.object(
    activity_time, 'local_now', return_value=FICTIONAL_NOW,
)
_clock_patch.start()
