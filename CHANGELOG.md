# Changelog

## 0.5.0

- Check recorded Inner traffic independently of legacy pair detection. Report misclassified connections and proxy bytes in the audit and the 24-hour doctor check.
- Group suspected transfers by service and domain. Filter and page through the evidence while keeping the original totals visible. Verify common bytes per minute and direction.
- Add an optional `budget --audit` estimate using the IP leg’s node rate. The dashboard shows daily totals first, then the reference estimate. Original bills and provider readings are unchanged.
- Add a complete seven-day window ending yesterday in the dashboard and CLI. A partial SQLite index speeds up forwarding checks without additional collection tasks.

## 0.4.0

- Add the read-only `traffic-ledger` CLI and a companion agent skill. Queries return versioned JSON from saved data, including when the collector is offline.
- Filter by process and service, page through all connection and anomaly matches, and diagnose local collection with `traffic-ledger doctor`.
- Audit potential duplicate observations in older proxy history without modifying the records or the budget. Explain relay traffic using recorded owners, inbound types, exit nodes and destination services.
- Compare consecutive periods by process and service. Backfill the new daily service totals once from retained hourly data and update them alongside the original daily ledger.
- Align the dashboard and CLI to the same 60-minute window. Report unsampled minutes and the longest gap in each time range.
- Share local plan settings across the dashboard and CLI. Compare manually entered provider usage with a point-in-time estimate for each billing cycle.
- Skip repeated scans for idle unidentified sockets and add synthetic collection and 30-day query benchmarks to CI.

## 0.3.0

- Align 7-day and 30-day presets to local calendar dates across the dashboard and daily ledger.
- Match local proxy sockets by listener port, identify relay processes, and separate confirmed Mihomo Inner traffic from the proxy budget. Preserve existing routing history.
- Add destination service groups, anomaly drilldowns and monthly allowance estimates with per-node rates and configurable reset dates.
- Build hourly and connection summaries from retained samples on upgrade. Maintain summaries in the same transactions as minute detail and handle partial hours and connections spanning the chosen period.
- Reduce idle collector work, batch per-process updates and skip unnecessary filesystem lookups in macOS socket scans.

## 0.2.0

- Warm neutral dashboard with system/light/dark themes and local fonts.
- Separate overview, connection detail and daily ledger views; process drilldown retains all connection metadata.
- Lazy connection pagination (50 per page), current-page CSV export, bounded trend aggregation and consistent read snapshots.
- Reused SQLite writer with 10-second / 5,000-row-change transaction commits, graceful flush and rollback of delta state on write failure.
- Explicit disclosure of pending-write loss on forced termination and delayed display of committed statistics.
- Background browser refresh timers stop while hidden; overview refreshes every ten seconds, other views refresh on demand.
- Nineteen backend regression tests and a reproducible synthetic collector benchmark.
- Existing database schema and daily history remain compatible.

## 0.1.0

- Per-process upload/download accounting from a local Mihomo Unix socket.
- macOS socket endpoint attribution with executable paths and PID detail.
- Local dashboard with process drilldown, host rankings, date and route filters, CSV export.
- Thirty-day connection detail and persistent daily process summaries.
- macOS launch agent installation and removal without deleting historical data.
- Bounded attribution cache, conditional process scans, idle-write throttling and offline backoff.
- Ten regression tests covering counter accounting, route filters, retention and resource cleanup.
