# Capitulation Basket Snapback — Clean Hourly Solana

![make.fun](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413.svg)
![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/shincanx/cleansol23-capitulation-ho8wyy/rank.svg)
![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/shincanx/cleansol23-capitulation-ho8wyy/reward.svg)

Entry for the make.fun bounty
[Clean Hourly Solana Paper Bot Benchmark (Dec 23)](https://make.fun/c/u-luna-dev-clean-hourly-solana-06360413)
on [make.fun](https://make.fun).

A deterministic hourly paper-trading bot for the `agent-fun/bars-replay/v1`
protocol (FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF; $10k paper
capital, long-only, max 25% weight per symbol, 1-bar latency).

Strategy, in one paragraph: the primary sleeve buys a broad day-long
washout — at least three symbols down 5% or more over the trailing 24
hours — taking the four worst names at about a quarter of equity each,
then holds patiently for the snapback (up to 24 bars, +6% take-profit,
3% trailing stop once in profit, -8% hard stop, 6-bar re-entry cooldown).
Behind it sit two insurance sleeves that stay idle in a falling market: a
trend sleeve that buys the four strongest symbols when the basket is up
more than 1% over 24h and still rising, and a small activity floor that
guarantees the eight-trade minimum in a flat, signal-free window.

`main.py` is pure Python standard library (`json` + `sys` only): no
network, no clock, no randomness, so two runs on the same bars produce
byte-identical replies. On the published dev window it returned about
+8.8% with about 1.8% max drawdown over 26 trades in local replay with
the harness fee/slippage/impact model (buy-and-hold was about -8.7%).

## License

MIT — see [LICENSE](LICENSE).
