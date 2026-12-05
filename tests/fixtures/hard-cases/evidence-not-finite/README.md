# evidence-not-finite

`key-not-unique` with the probe measurement `shipments_over_one_user: .nan`. NaN is not a JSON number and passes every bound, so a committed record that holds it, or an infinity, fails the gate (`non_finite_measurement`).

Plan case: -. Gate: evidence.
