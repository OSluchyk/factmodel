- **`fact probe intake` and `fact equivalence run --results` say in one line that a results file cannot be opened.** When no file had the name, or the name was a folder, both commands ended in a traceback. Now each names the file and the cause on standard error, for example `none.jsonl: the results file cannot be opened (No such file or directory)`, as `fact bench --replay` does for a missing file. The exit code is 1, as before, and no result is written.

  A file or a folder that is given itself and has no read permission is refused with the usage of the command and exit 2, as before. A file in a folder that the user may not enter gets the new line.

  What changes for a model that exists: nothing.
