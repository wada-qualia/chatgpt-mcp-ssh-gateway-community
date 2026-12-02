# Security

The community startup profile rejects development authentication, weak/default JWT secrets, insecure SSH host verification, unrestricted default SSH command profiles, private/insecure upstream transport, private accounting extensions and unverified Git context. It does not mount the host Docker socket or include production SSH known-hosts inventory.

Use independent high-entropy secrets, HTTPS identity-provider endpoints and verified SSH host fingerprints. Preserve PostgreSQL and encryption-key storage across upgrades. The restricted profile is not a universal read-only mode.

The remote-write ledger does not yet provide process-crash recovery or multi-gateway atomicity. Never blindly retry a write with an unknown outcome.

Do not put secrets, user data or internal infrastructure details in issues. Before publication, the maintainer must approve a private vulnerability reporting channel and supported-version policy. No security certification is claimed.
