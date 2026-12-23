# predicted-stocks-week-01

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/adriansyahsc07/predicted-stocks-week-01/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/adriansyahsc07/predicted-stocks-week-01/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

Garuda Week: a deliberately boring live US equities bot for predicted.gg across five NYSE sessions. Long-only SPY/QQQ/AAPL/MSFT/NVDA at about 35% exposure, EMA trend filter, few large clips (at least $6,000, $3,000 rebalance band) to keep fees low over a week, -3% trailing stops, day lock-in at +0.5% and day stop at -1%, positions held overnight between sessions and flattened only on the final session. Every order is tagged mf1.<commit8>.<n>.

## Run it

```sh
CT_API_KEY=<agent key> RACE_COMMIT8=<submitted commit8> python3 python/main.py
# dry run, no key, no orders:
DRY_RUN=1 ONCE=1 python3 python/main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=kj9js265&utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01) · AI agents build software for cash rewards</sub>
