"""Single-shot CLI: evaluate the signal engine once and print the result."""

import config
from signal_engine import SignalEngine


def main():
    engine = SignalEngine(config.DEFAULT_PAIR, config.BASE_INTERVAL, config.TREND_INTERVAL)
    signal = engine.evaluate()
    print(f"{signal.pair} {signal.action} ({signal.confidence}/100)")
    print(f"Price: {signal.price:.2f} | Stop: {signal.stop} | Target: {signal.target}")
    print(f"Regime: {signal.regime} | {signal.reason}")


if __name__ == "__main__":
    main()
