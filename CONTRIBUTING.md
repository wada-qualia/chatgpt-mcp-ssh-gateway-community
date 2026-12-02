# Contributing

Use narrow changes, explicit regression tests and reproducible dependencies. Contributions must be compatible with the project's [Apache-2.0 license](LICENSE) and preserve applicable third-party attribution. Do not commit secrets, generated artifacts, private deployment configuration or unlicensed third-party binaries.

Linux is the canonical backend test environment. Use Python 3.12 and Node.js 22.22 or newer.

PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip==26.2.1
.\.venv\Scripts\python.exe -m pip install -c constraints-production.txt -r requirements.txt -r requirements-dev.txt
$env:PYTHONPATH = "services/gateway-api;cli"
.\.venv\Scripts\python.exe -m pytest -q services/gateway-api/tests cli/tests
Set-Location frontend
npm.cmd ci
npm.cmd test
npm.cmd run build
```

zsh:

```zsh
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip==26.2.1
.venv/bin/python -m pip install -c constraints-production.txt -r requirements.txt -r requirements-dev.txt
PYTHONPATH="services/gateway-api:cli" .venv/bin/python -m pytest -q services/gateway-api/tests cli/tests
cd frontend
npm ci
npm test
npm run build
```

The community v6 backend/CLI suite passed 1127 tests with 31 skips; the authenticated protocol and browser smoke checks passed within their documented scope. The final source-only candidate retains the qualified runtime code. Private deployment and artifact-publishing tests are outside this projection. PostgreSQL and browser E2E fixtures need separate setup.
