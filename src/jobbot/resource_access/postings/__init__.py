"""One module per job source. Each declares NAME (used by config and --only), async fetch(gateway, now) -> list[Posting],
and parse_recorded(body, query, status, now) -> list[Posting], which replays a bronze record with the same parser."""
