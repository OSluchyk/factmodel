"""An answer source that runs a command the user names: the way a model is called.

The command gets one JSON object on standard input, ``{"model", "arm", "item", "run",
"prompt"}``, and prints one JSON object, ``{"sql": ..., "input_tokens": ..., "output_tokens":
...}`` (the token counts are optional). The package holds no client of any model, reads no key
and opens no connection: the command does, with the key from its own environment.
"""

import dataclasses
import json
import shlex
import shutil
import subprocess

from factmodel.bench import Answer, Ask, BenchError, Source, tokens


def command_source(command: str, timeout: float = 120.0) -> Source:
    """The source that runs ``command``. A command that cannot be started at all (text that
    does not split into words, no word, a program that is not found) raises ``BenchError``
    here, before any question is asked."""
    try:
        argv = shlex.split(command)
    except ValueError as error:
        raise BenchError(f"--agent: the command does not read ({error})") from error
    if not argv:
        raise BenchError("--agent: the command is empty")
    if shutil.which(argv[0]) is None:
        raise BenchError(f"--agent: the program {argv[0]!r} is not found or cannot be run")

    def answer(ask: Ask) -> Answer:
        sent = json.dumps(dataclasses.asdict(ask))
        try:
            done = subprocess.run(
                argv, input=sent, capture_output=True, text=True, timeout=timeout, check=False
            )
            got = json.loads(done.stdout) if done.returncode == 0 else {}
        except (OSError, subprocess.TimeoutExpired, ValueError, RecursionError):
            got = {}  # no answer: the run goes on, and the item is an error
        sql = got.get("sql") if isinstance(got, dict) else None
        if not isinstance(sql, str) or not sql.strip():
            return Answer(None)
        return Answer(sql, tokens(got.get("input_tokens")), tokens(got.get("output_tokens")))

    return answer
