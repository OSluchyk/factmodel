"""A command that answers a bench question without a model: it reads the question on standard
input and prints the same query every time."""

import json
import sys

asked = json.load(sys.stdin)
assert {"model", "arm", "item", "run", "prompt"} <= set(asked)
answer = {"sql": "SELECT COUNT(*) AS value FROM Invoice", "input_tokens": 7, "output_tokens": 3}
print(json.dumps(answer))
