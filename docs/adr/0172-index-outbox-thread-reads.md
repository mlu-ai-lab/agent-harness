# 0172 · Index outbox thread reads with a bytewise key range

Status: proposed for Mi's review in #193

- Read the encoded thread prefix as an inclusive lower bound and the same prefix with its final comma advanced one byte as an exclusive upper bound. Reason: the range matches the existing encoding exactly, including quotes, Unicode and wildcard characters, and includes keys stored before the migration.
- Use SQLite's existing unique key index and add a Postgres index with C collation in the normal migrations. Reason: both comparisons can use a B-tree with bytewise ordering, independent of the database's locale.
