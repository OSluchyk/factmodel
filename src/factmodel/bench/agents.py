"""An answer source that runs a command the user names: the way a model is called.

The command gets one JSON object on standard input, ``{"model", "arm", "item", "run",
"prompt"}``, and prints one JSON object, ``{"sql": ..., "input_tokens": ..., "output_tokens":
...}`` (the token counts are optional). The package holds no client of any model, reads no key
and opens no connection: the command does, with the key from its own environment.
"""

import dataclasses
import json
import shlex
import subprocess

from factmodel.bench import Answer, Ask, Source


def command_source(command: str, timeout: float = 120.0) -> Source:
    argv = shlex.split(command)

    def answer(ask: Ask) -> Answer:
        sent = json.dumps(dataclasses.asdict(ask))
        try:
            done = subprocess.run(
                argv, input=sent, capture_output=True, text=True, timeout=timeout, check=False
            )
            got = json.loads(done.stdout) if done.returncode == 0 else {}
        except (OSError, subprocess.TimeoutExpired, ValueError):
            got = {}
        sql = got.get("sql") if isinstance(got, dict) else None
        if not isinstance(sql, str) or not sql.strip():
            return Answer(None)
        given, written = got.get("input_tokens"), got.get("output_tokens")
        return Answer(
            sql,
            given if isinstance(given, int) else None,
            written if isinstance(written, int) else None,
        )

    return answer
