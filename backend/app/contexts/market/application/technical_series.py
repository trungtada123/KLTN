"""Versioned, prefix-consistent daily indicators."""

from collections import deque
from collections.abc import Iterable
from decimal import Decimal

from app.contexts.market.domain.models import PriceBar, TechnicalSnapshot

FEATURE_SET_VERSION = "technical-v2"
ZERO = Decimal(0)
ONE = Decimal(1)
RSI_PERIOD = 14
SMA_PERIODS = (20, 50, 200)


class _Ema:
    def __init__(self, period: int):
        self.period = period
        self.multiplier = Decimal(2) / Decimal(period + 1)
        self.seed = ZERO
        self.count = 0
        self.value: Decimal | None = None

    def add(self, value: Decimal) -> Decimal | None:
        if self.value is not None:
            self.value += (value - self.value) * self.multiplier
        else:
            self.seed += value
            self.count += 1
            if self.count == self.period:
                self.value = self.seed / self.period
        return self.value


def technical_series(bars: Iterable[PriceBar]) -> list[TechnicalSnapshot]:
    closes: deque[Decimal] = deque(maxlen=max(SMA_PERIODS))
    totals = [ZERO] * len(SMA_PERIODS)
    returns: deque[Decimal] = deque(maxlen=20)
    fast, slow, signal_ema = _Ema(12), _Ema(26), _Ema(9)
    gain = loss = ZERO
    output: list[TechnicalSnapshot] = []
    for index, bar in enumerate(bars):
        close = bar.close
        rsi = change_pct = None
        if closes:
            previous = closes[-1]
            change = close - previous
            up, down = max(change, ZERO), max(-change, ZERO)
            daily_return = close / previous - ONE
            change_pct = daily_return * 100
            returns.append(daily_return)
            if index <= RSI_PERIOD:
                gain += up
                loss += down
                if index == RSI_PERIOD:
                    gain /= RSI_PERIOD
                    loss /= RSI_PERIOD
            else:
                gain = (gain * (RSI_PERIOD - 1) + up) / RSI_PERIOD
                loss = (loss * (RSI_PERIOD - 1) + down) / RSI_PERIOD
            if index >= RSI_PERIOD:
                # A wholly flat seed has neither upward nor downward momentum.
                rsi = Decimal(50) if gain == loss == 0 else 100 * gain / (gain + loss)

        smas = []
        for i, period in enumerate(SMA_PERIODS):
            totals[i] += close
            if len(closes) >= period:
                totals[i] -= closes[-period]
            smas.append(totals[i] / period if index + 1 >= period else None)
        closes.append(close)
        ema12, ema26 = fast.add(close), slow.add(close)
        macd = ema12 - ema26 if ema12 is not None and ema26 is not None else None
        signal = signal_ema.add(macd) if macd is not None else None
        volatility = None
        if len(returns) == returns.maxlen:
            mean = sum(returns) / 20
            variance = sum((v - mean) ** 2 for v in returns) / 20
            volatility = variance.sqrt() * Decimal(252).sqrt() * 100
        output.append(TechnicalSnapshot(*smas, rsi, macd, signal, change_pct, volatility))
    return output
