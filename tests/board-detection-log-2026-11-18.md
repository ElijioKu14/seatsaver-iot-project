# Detection log summary · tracks-20261118-001125.csv

- Length: 2.3 min, 173 camera frames (1.3 per s)
- Person IDs: 19 (10 shorter than 2 s: walk-pasts or flicker)
- Likely ID breaks (same person, new ID): **1** (45.8 per person-hour)

## Bags and laptops

| Table | Kind | Seconds seen | Mean score |
|---|---|---|---|
| - | backpack | 16 | 55 |
| - | suitcase | 1 | 48 |

## ID breaks

| Old ID | New ID | Gap |
|---|---|---|
| 17 | 18 | 3.0 s |

## Longest tracks

| ID | Table | Seen for | Frames | Table switches | Gaps > 1 s |
|---|---|---|---|---|---|
| 15 | - | 23 s | 23 | 0 | 8 |
| 9 | - | 14 s | 20 | 0 | 5 |
| 5 | - | 13 s | 55 | 0 | 2 |
| 12 | - | 13 s | 19 | 0 | 6 |
| 17 | - | 5 s | 5 | 0 | 3 |
| 14 | - | 4 s | 18 | 0 | 0 |
| 1 | - | 3 s | 5 | 0 | 1 |
| 19 | - | 3 s | 3 | 0 | 2 |
| 3 | - | 3 s | 10 | 0 | 0 |
| 18 | - | 1 s | 4 | 0 | 0 |
| 6 | - | 0 s | 3 | 0 | 0 |
| 2 | - | 0 s | 1 | 0 | 0 |
| 4 | - | 0 s | 1 | 0 | 0 |
| 7 | - | 0 s | 1 | 0 | 0 |
| 8 | - | 0 s | 1 | 0 | 0 |

Low *person found* → lower CONF_THRESHOLD or move the camera; many ID breaks → raise trackTimeoutMs;
high *person seen when not* → check the zone boxes in Room setup (a neighbour's chair inside the zone).
