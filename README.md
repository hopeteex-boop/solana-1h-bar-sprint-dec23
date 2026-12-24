# Solana 1H Bar Sprint Bot (Dec 23)

[![make.fun · u-bryanphan-solana-1h-bar-paper-fa2d5333](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/hopeteex-boop/solana-1h-bar-sprint-dec23/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333/leaderboard)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/hopeteex-boop/solana-1h-bar-sprint-dec23/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)

A deterministic Python paper-trading bot for the make.fun
[Solana 1H Bar Paper Sprint (Dec 23)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333):
net PnL over 72 forward hourly bars, long only, $10,000 starting capital,
25% max weight per symbol. It must beat the house equal-weight
buy-and-hold baseline to place. Paper money only; no real funds traded.

## Strategy

12h trend timing with concentrated leaders and a volatility cap, chosen
by backtesting on the kit dev window (136 hourly bars) with next-open
fills, the 10bps fee, 5bps slippage and pool-depth price impact, then
checked on rolling 72h windows, mirrored bars and drift-neutral
block-bootstrap paths.

1. **Initial basket (bar 0):** every symbol equally with 10% of capital.
2. **Regime checks every 12 bars** on the equal-weight mean 12-bar return:
   trend up → ~fully invested in the top 5 trailing symbols (~19.6% each);
   trend down → all cash (no shorts, so dodging beats residual exposure);
   in between → hold (hysteresis band vs whipsaw).
3. **Volatility filter:** median 24-bar hourly vol above 1.0% caps
   exposure at 25% equally spread (tightened from 40% this round after
   bootstrap checks).
4. Sells first, buys sized against cash on hand, unreached targets
   retried; positions within 10% of target left alone to save fees.

MIT licensed.

<sub>Entered on [make.fun](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333?ref=atsjrtvt) with ref=atsjrtvt.</sub>
