- **`fact probe intake` says in one line that a results file is not UTF-8 text.** Such a file, for example one saved as UTF-16 with a byte order mark or with an accented letter in Latin-1, ended the command in a traceback that did not name the file. Now the command names the file and the cause on standard error, as `fact equivalence run --results` and `fact bench` do for their files. It still exits 1 and writes nothing.

  What changes for a model that exists: nothing. A results file that is not UTF-8 text is refused as before, not converted.
