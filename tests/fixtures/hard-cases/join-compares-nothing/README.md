# join-compares-nothing

A join that names both tables and compares neither with the other (D-067): `orders.channel_code IS NOT NULL AND channels.code IS NOT NULL`. Every order with a channel would meet every channel. No layer reads the join, and the entities are drafts; the gate stops it all the same.

Plan case: - (D-067). Gate: fails `references`.
