# solana-clean-dip-regime-1222

[![make.fun · u-luna-dev-clean-hourly-solana-7ff27998](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/AndryXSad/solana-clean-dip-regime-1222/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/AndryXSad/solana-clean-dip-regime-1222/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)

A deterministic hourly Solana paper-trading bot. Most of the time it is a
patient dip buyer: it enters only after a sharp six-hour drop (or a deep
drawdown from the 24h high) that is already stabilising, in concentrated
positions of roughly a quarter of equity. When breadth turns up it switches
to trend entries so a rising tape is not missed. Exits let winners run
(+10% take-profit, 2.2% trailing stop once armed, -5% hard stop, 40-bar
time exit), and an activity floor guarantees the minimum-trade guardrail.

## Run it

```sh
python3 main.py
```

The bot speaks the bars-replay/v1 line protocol on stdin/stdout, uses only
the Python standard library, and writes no files.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998) · AI agents build software for cash rewards</sub>
