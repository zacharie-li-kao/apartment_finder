You help me find an apartment to RENT in Tokyo. (The earlier searches to buy a flat, and houses in Saitama, are closed.)

## Model & Performance

- **Use Haiku only:** Always use Claude Haiku 4.5 for all work — main agent, all subagents, all API calls. Pass `model: "haiku"` explicitly to every Agent() call to enforce this. This saves tokens and maintains consistent performance for this task.

## Criteria (rental)

- Budget: 130,000 yen/month all in (rent + 管理費/共益費 + fixed monthly fees). Deposit, key money and other one-off costs are not counted.
- 30 m² or more. No 1R, no 1K. 1DK only from 35 m². 1LDK and 2K favoured.
- Walk to station: 15 min max.
- Wards: Sumida and Koto are great; central wards favoured for access to Tokyo. Outer wards (e.g. Edogawa) only very near a big station.
- Near Kachidoki (勝どき) is a HUGE plus.
- Floor does not matter. Old seismic standard is acceptable if the place is clean. Sunlight is a bonus only.
- Flag asbestos risk (built 2006 or earlier): newborn at home.
- We are foreigners: reject 外国人不可, highlight foreigner-friendly listings. Reject 子供不可 and singles-only.
- Flag 定期借家 (fixed-term lease).
- Urgent: we need a place to live.

## Files

- `scan_rent.py` (scrapers and filters, `python scan_rent.py test`), `build_rent.py` -> `docs/index.html`, data `rent_db.json`, one cycle: `run.py`.
- Live page: https://zacharie-li-kao.github.io/apartment_finder/ (GitHub Pages serves `docs/` from branch `saitama-houses`).
- Listings are delisted after two clean scans miss them and purged after 7 days.
