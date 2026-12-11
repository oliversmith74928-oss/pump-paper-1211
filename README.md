# Pump.fun Paper Sprint — Early-Breadth Momentum Bot

[![make.fun bounty](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/oliversmith74928-oss/pump-paper-1211/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/oliversmith74928-oss/pump-paper-1211/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

A paper-trading bot for the make.fun `agent-fun/replay/v2` replay: 10 SOL of
paper capital, six hours of pump.fun tape, ranked by net PnL.

## Strategy: early breadth + momentum

The bot keeps a per-coin tape of recent trades from the batch events and only
buys a young coin when demand is demonstrably broad rather than one wallet
pumping its own launch:

- coin age at least 30 slots;
- in the last 150 slots: at least 7 distinct buyers (8 when the real SOL
  reserve is only 2–4 SOL), at least 4 buys, and at least 0.4 SOL net buy
  flow;
- no single buyer accounts for more than 80% of buy SOL;
- price up 2%–400% from launch and within 10% of its recent high;
- the creator has sold less than 1 SOL in total;
- real SOL reserves between 2 and 10 SOL.

## Risk controls

- Stake 0.10 SOL per entry, capped by the harness size cap (1% of real
  reserve), minimum 0.02 SOL; one buy per coin per entry.
- At most 5 open positions, at most 4 SOL total exposure, always keep
  0.5 SOL cash in reserve.
- At most 2 entries per coin, with a 200-slot cooldown after an exit.
- Exits sell the whole position: stop-loss when the estimated net sell
  value falls to 87% of cost, or a hard 300-slot maximum hold.

## Implementation

`main.py` is pure Python standard library, deterministic integer arithmetic
only — no clock, randomness, network, or file access — so two replay runs
produce byte-identical action logs. `vendor/makefun_bot.py` is the kit's
replay shim, vendored unchanged.

## License

MIT — see [LICENSE](LICENSE).
