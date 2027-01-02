# Oracle export (CSV)

What the queries that `fact export-sql` prints for engine `oracle` gave on Oracle AI Database 26ai Free 23.26.4 for a made-up schema `S`. Metadata only, no rows. The names `SYS_C...` and `BIN$...` are the engine's.

The schema has a materialized view `MV`, a view `V` with a key, a foreign key `FK_C1` written in another column order than the key it references, disabled keys (`UQ_Q_OFF`, `PK_R_OFF`, `PK_V`), a foreign key that is not validated (`FK_Q_NV`), a foreign key to another schema (`FK_X`), a column whose name holds a blank, and the key of a dropped table that is not purged.
