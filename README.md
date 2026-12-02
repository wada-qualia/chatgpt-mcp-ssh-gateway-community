# ChatGPT MCP SSH Gateway

Self-hosted MCP gateway connecting AI assistants to enrolled thin clients, remote workspaces, SSH devices, and upstream MCP servers.

Community edition is prepared as an Apache-2.0 source-only release candidate. The code may be built locally; prebuilt images and binary releases are outside the initial release scope. Publication is pending separate maintainer authorization.

## Architecture

```mermaid
flowchart TD
    C[MCP clients] --> G[FastAPI Gateway]
    I[HTTPS identity provider] --> G
    G --> D[(PostgreSQL)]
    G --> T[Thin clients]
    G --> S[SSH devices]
    G --> M[Upstream MCP servers]
    G --> W[React administration UI]
```

## Quick start

Requirements: Docker with Compose and BuildKit, a configured HTTPS Keycloak realm and confidential client, Python 3.12 for source development, and Node.js 22.22 or newer for frontend work.

Copy the environment template, then fill in the identity-provider settings and independently generated hexadecimal database and JWT secrets. Run the generator twice, once per secret. Never commit the populated file.

PowerShell:

```powershell
Copy-Item .env.community.example .env.community
python -c "import secrets; print(secrets.token_hex(32))"
docker compose --env-file .env.community -f compose.community.yaml config -q
docker compose --env-file .env.community -f compose.community.yaml up --build
```

zsh:

```zsh
cp .env.community.example .env.community
python3 -c 'import secrets; print(secrets.token_hex(32))'
docker compose --env-file .env.community -f compose.community.yaml config -q
docker compose --env-file .env.community -f compose.community.yaml up --build
```

PostgreSQL starts first; the one-shot migration service initializes the schema, then the gateway starts. Check `/health`, `/ready` and the local UI at port 8000. The listener binds to localhost. Remote use requires a reviewed HTTPS deployment.

The CLI has no default update channel in this projection. Configure only a trusted, signed release channel.

See [security](SECURITY.md), [contributing](CONTRIBUTING.md), [known limitations](KNOWN_LIMITATIONS.md), [license](LICENSE), [release scope](LICENSE-STATUS.md), and [third-party notices](THIRD_PARTY_NOTICES.md).
