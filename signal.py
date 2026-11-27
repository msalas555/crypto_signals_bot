from strategy import KrakenMeanReversion

if __name__ == "__main__":
    trader = KrakenMeanReversion()
    signal, price, reason = trader.get_signal()
    print(f"Current signal: {signal}, Price: {price}, Reason: {reason}")

