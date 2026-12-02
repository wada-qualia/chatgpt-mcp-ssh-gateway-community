# Known limitations

- This is an approved-scope source-only candidate, pending separate publication authorization.
- Private LLM usage accounting and AFFiNE SDK wheels and private deployment tooling are excluded.
- Host Docker execution and unsafe upstream transport are disabled in the community profile.
- Remote write crash recovery, independent retries and multi-host fencing qualification remain incomplete.
- The community v6 candidate passed 1127 backend/CLI tests with 31 skips; an earlier intermittent authentication-test failure did not recur in the complete rerun, but its root cause is not established.
- Isolated real Keycloak HTTPS OAuth/PKCE and authenticated MCP HTTP protocol checks passed (22/22). Chromium login, Devices, Monitoring, session reload and API checks passed (13/13). These are bounded local qualifications, not production deployment or exhaustive UI coverage.
- The qualified runtime image had no known Python advisories, no OS high/critical or fixable advisory records, and 93 medium plus 8 low residual OS records without fixes in the scanned database. The maintainer accepted the documented residual technical risks; future patch monitoring remains necessary.
- No default update channel is configured.
- Private deployment tests and unreviewed binary visual baselines are excluded.
- The maintainer approved Apache-2.0, source-only scope and preservation of the four stable schema identifiers for compatibility. Binary redistribution and publication require separate approval.
