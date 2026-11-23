"""Prefix-equivalent technicals with linear EMA recurrence, no future inputs."""

from decimal import Decimal

from app.contexts.market.domain.models import TechnicalSnapshot


def technical_series(bars):
    closes = []
    returns = []
    ema12 = ema26 = signal = None
    output = []
    for bar in bars:
        close = bar.close
        if closes:
            returns.append(close / closes[-1] - 1)
        closes.append(close)
        ema12 = close if ema12 is None else (close - ema12) * (Decimal(2) / Decimal(13)) + ema12
        ema26 = close if ema26 is None else (close - ema26) * (Decimal(2) / Decimal(27)) + ema26
        macd = ema12 - ema26
        signal = macd if signal is None else (macd - signal) * (Decimal(2) / Decimal(10)) + signal
        smas = [sum(closes[-n:]) / Decimal(n) if len(closes) >= n else None for n in [20, 50, 200]]
        rsi = None
        if len(closes) >= 15:
            changes = [closes[i] - closes[i - 1] for i in range(len(closes) - 14, len(closes))]
            gain = sum((max(v, Decimal(0)) for v in changes), Decimal(0)) / 14
            loss = sum((max(-v, Decimal(0)) for v in changes), Decimal(0)) / 14
            rsi = Decimal(100) if loss == 0 else Decimal(100) - Decimal(100) / (1 + gain / loss)
        volatility = None
        if len(returns) >= 20:
            recent = returns[-20:]
            mean = sum(recent) / 20
            variance = sum((v - mean) ** 2 for v in recent) / 20
            volatility = variance.sqrt() * Decimal(252).sqrt() * 100
        output.append(
            TechnicalSnapshot(
                *smas, rsi, macd, signal, returns[-1] * 100 if returns else None, volatility
            )
        )
    return output
