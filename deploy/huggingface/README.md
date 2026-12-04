---
title: EPIC ROCKET AI
emoji: 🚀
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
short_description: Statistical analysis & virtual simulation for Rocket rounds
---

# EPIC ROCKET AI

Statistical analysis, virtual simulation and screenshot (OCR) import for rocket multiplier rounds.
Arabic screenshot-analysis page: `/ar`.

**Analysis and virtual simulation only.** No real bets, no wallets, no Telegram passwords or codes.
Historical results never guarantee or reliably predict the next round.

## Required Space secrets (Settings → Variables and secrets → New secret)

| Name | Value |
|---|---|
| `EPIC_ACCESS_USER` | the user name for signing in to the site |
| `EPIC_ACCESS_PASSWORD` | a password of at least 12 characters |

Without both secrets the container refuses to start, so the public URL is never left open.
`/healthz` is the only page that does not ask for the password.

Data on a free Space is temporary: it is lost when the Space restarts or goes to sleep.
