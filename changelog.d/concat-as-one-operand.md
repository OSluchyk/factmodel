- **`fact equivalence` keeps a `CONCAT` one operand of the operator around it.** The neutral dialect reads `CONCAT(a, b) * 2` as `(a || b) * 2`. The text for SQLite, DuckDB and PostgreSQL was `a || b * 2`, and an engine that binds the operator tighter than `||` took the call apart. DuckDB gave `'210'` for `CONCAT(i, j) * 2` over 2 and 5, SQLite gave the text `'-25'` and not the number -25 for `-CONCAT(i, j)`, and DuckDB gave the whole text for `CONCAT(s, t)[1]`. Now a `CONCAT` of two or more arguments has parentheses in these places, except as said below:

  - an operand of `+`, `-`, `*`, `/`, `%`, `DIV` or `MOD`, and the right operand of `&`, `|`, `<<`, `>>` or `^`. DuckDB and PostgreSQL gave a wrong value, but not each of them for each operator: on PostgreSQL `DIV` was right, and so was the left side of `/` where sqlglot writes a cast around it, as in `CONCAT(a, b) / 2`; on DuckDB `^` was right. SQLite binds `||` tighter than these;
  - under the sign `-` or `~`: wrong on all three;
  - before an index, a slice or `COLLATE`, and as the zone of `AT TIME ZONE`: DuckDB and PostgreSQL took only the argument next to it. That gave a wrong value or an error, or by luck the right value;
  - the path of a JSON extraction, or the first one where there are several. SQLite refused the query, or read the first part of the path only and joined the rest to the result, for `JSON_EXTRACT`, `JSON_EXTRACT_SCALAR`, `JSON_EXTRACT_PATH_TEXT`, `->` and `->>`. DuckDB did so for `JSON_EXTRACT_SCALAR`, `JSON_EXTRACT_PATH_TEXT` and `->>`. Inside a function sqlglot reads `js -> CONCAT(...)` with a bare column name as a lambda. There the call as a path has parentheses on SQLite only, and DuckDB was right without them. SQLite is as before where something else than the call is written right after that arrow, such as the `NOT` of `NOT IN` or `IS NOT NULL`, a `CAST` for `/` or a `LOWER` for `ILIKE`.

  Inside a call that gets parentheses, two more things get their own, since an engine could take them apart: an operand of a text join that is written as an operation, such as `i + 1`, or `MOD(i, 3)`, which becomes `i % 3`; and a function that is written as an operation and is an operand of another operator, as in `MOD(i, 3) * 2`. The rest is written as before. So SQLite takes the element that the path `CONCAT('$[', MOD(i, 3), ']')` names, and no other. Right after a sign or before an index, a JSON extraction with such a path gets parentheses too, as in `-JSON_EXTRACT_SCALAR(js, CONCAT('$.', k))`.

  What changes for a model that exists: nothing, unless an expression of a layer, a reference or the SQL of a consumer holds such a call. With one, each engine now has the value of the call as one operand, except as said below, so an item of an accepted run can change its outcome. That can be an error too: DuckDB and PostgreSQL have no `*` for a text and a number. Write the reading that is meant, for example `item.s || (item.i * 2)`. A script that `fact equivalence script` wrote before, and the answers that `factmodel.bench` kept, hold the old text until they are written again.

  What stays as it was, outside a call that gets parentheses:

  - a `CONCAT` that is an operand of `||` or an argument of another `CONCAT` (but an operand of `||` right after the arrow of such a lambda on SQLite has parentheses), since PostgreSQL refuses `s || (i || j)` for two whole numbers;
  - the arguments of a `CONCAT` that gets no parentheses;
  - a `CONCAT` as the left operand of `&`, `|`, `<<`, `>>` or `^`, before a `.field` or before `AT TIME ZONE`, except the first two right after such an arrow on SQLite;
  - a `CONCAT` as the path of a JSON extraction on PostgreSQL, as a second or later path of `JSON_EXTRACT`, or in `GET_EXTRACT` or a JSONB function;
  - a `CONCAT` as an argument of another function that an engine writes as an operator, such as `DATE_ADD` or `SAFE_DIVIDE`;
  - a `CONCAT` of one argument, two string literals side by side (`'a' 'b'`), and every dialect but these three.

  PostgreSQL still refuses a `CONCAT` of two whole numbers.
