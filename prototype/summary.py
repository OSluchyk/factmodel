"""One line per table of a chain_stats file: the best chain, and which other conditions hold.

pair      the identifier is never null and (identifier, start) is unique, 1% null starts allowed
key       the table has a single-column key
nolap     90% of the next rows start at or after the end of the row before
follow    the share of next rows that start where the row before ends
"""

import json
import sys

rows = json.load(open(sys.argv[1]))
tables: dict[str, list] = {}
for x in rows:
    if x["succ"] and x["nn"] == x["rows"]:
        x["f"] = (x["eq"] + x["nxt"]) / x["succ"]
        tables.setdefault(x["t"], []).append(x)
for t, found in tables.items():
    pair = [x for x in found if x["tie"] == 0 and x["rows"] - x["s_nn"] <= 0.01 * x["rows"]]
    nolap = [x for x in pair if x["nolap"] >= 0.9 * x["succ"]]
    print(f"{t} rows {found[0]['rows']} key {bool(found[0]['sk'])} pair {sorted({x['c'] for x in pair})} "
          f"nolap {sorted({x['c'] for x in nolap})}")
    for x in sorted(found, key=lambda x: -x["f"])[:3]:
        print(f"    follow {x['f']:.4f} {x['c']} ({x['s']}, {x['e']}) ids {x['d']} next {x['succ']} "
              f"same {x['eq']} next-unit {x['nxt']} overlap {x['over']} open-in-the-middle {x['open_mid']} "
              f"tie {x['tie']} null starts {x['rows'] - x['s_nn']}")
