# Marker-driven release (`boobook-release`, off by default)

A rented machine should stop costing money once its owner has saved everything, even at night. The owner (or a
script that has checked the uploads) writes a marker file, e.g. `/data/RELEASE_READY`. Rule: **nothing may be
written after the marker** in its directory; a later file means "not finished after all" and blocks the release.

```json
"release": {"enabled": true, "markers": ["/data/RELEASE_READY"],
            "verify_cmd": "test \"$(vastai show instance $CONTAINER_ID --raw | jq -r .id)\" = \"$CONTAINER_ID\"",
            "cmd": "vastai stop instance $CONTAINER_ID", "interval_s": 600}
```
Run it on the machine, in tmux or as a service: `boobook-release --config boobook.json` (`--dry-run --once` first).

* Only **stop**. A `cmd` containing destroy / delete / terminate is refused; stopped machines keep their disk.
* `verify_cmd` (optional, recommended) must exit 0 before `cmd` runs: check that the instance about to be stopped
  is this one (id from the container's environment vs. the provider's answer). A cloud CLI example:
  `aws ec2 stop-instances --instance-ids "$INSTANCE_ID"` (with `INSTANCE_ID` set from the instance metadata service when the machine starts).
* No `cmd`: the marker is only logged as "waiting for release"; nothing is stopped.
* After a successful stop: `RELEASED` next to the marker, a line in `release.log`, exit 0. A failed stop is retried
  every `interval_s`. Commands get `BOOBOOK_MARKER`. Keys for the provider's CLI are yours to place; this tool never
  reads or prints them.
