- **Three tests no longer read the generated pages of the documentation site.** They read the text files under `docs/` or the root, also those in `docs/_site/pages`, which each build of the site deletes and writes again. When another worker built the site meanwhile, they failed with `FileNotFoundError`, so a pull request could fail in CI for a reason that was not in it. A page left by an earlier build could fail them too. The three now leave that folder out.

  Nothing changes for a model that exists.
