# Third-party notices

Project-owned community source is licensed under Apache-2.0; third-party components retain their own terms. This source-only dependency inventory does not certify binary redistribution compliance. Dependencies are resolved from their upstream distributions at build time; no installed dependency tree or prebuilt frontend bundle is shipped in this source release.

The Python inventory is derived from package metadata extracted from the qualified community runtime image. The frontend inventory is reconciled against the exact npm lockfile and a rendered-module build review. Declared license names are recorded as supplied by packages; classifiers and declarations are not an independent legal determination.

## Component inventory

### Python runtime

SBOM SHA-256: 0abb1c5f642f0081bbb2e0dd8a153277c0589986757c0d33b8a5bc593ae72ea4

| Component | Version | Declared license metadata |
|---|---|---|
| alembic | 1.19.1 | MIT |
| annotated-doc | 0.0.5 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.14.2 | MIT |
| attrs | 26.1.0 | MIT |
| bcrypt | 5.0.0 | Apache-2.0; License :: OSI Approved :: Apache Software License |
| certifi | 2026.10.18 | MPL-2.0; License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0) |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.0 | BSD-3-Clause |
| cryptography | 50.0.0 | Apache-2.0 OR BSD-3-Clause |
| fastapi | 0.141.1 | MIT |
| greenlet | 3.5.5 | MIT AND PSF-2.0 |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpcore2 | 2.12.0 | BSD-3-Clause |
| httptools | 0.8.0 | MIT |
| httpx | 0.28.1 | BSD-3-Clause; License :: OSI Approved :: BSD License |
| httpx2 | 2.12.0 | BSD-3-Clause |
| idna | 3.19 | BSD-3-Clause |
| invoke | 3.0.3 | BSD-2-Clause |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| Mako | 1.4.1 | MIT |
| MarkupSafe | 3.0.3 | BSD-3-Clause |
| mcp | 2.2.0 | MIT |
| mcp-types | 2.2.0 | MIT |
| nats-py | 2.15.0 | Apache-2.0 |
| nkeys | 0.2.1 | License :: OSI Approved :: Apache Software License; declared license of 'nkeys' |
| opentelemetry-api | 1.45.2 | Apache-2.0 |
| paramiko | 5.0.0 | LGPL-2.1 |
| pip | 26.2.1 | MIT |
| playwright | 1.62.0 | Apache-2.0 |
| psycopg | 3.3.4 | LGPL-3.0-only |
| psycopg-binary | 3.3.4 | LGPL-3.0-only |
| pycparser | 3.0 | BSD-3-Clause |
| pydantic | 2.13.5 | MIT |
| pydantic-settings | 2.15.0 | MIT |
| pydantic_core | 2.46.5 | MIT |
| pyee | 13.0.1 | MIT |
| PyJWT | 2.15.0 | MIT |
| PyNaCl | 1.6.2 | Apache-2.0; License :: OSI Approved :: Apache Software License |
| python-dotenv | 1.2.3 | BSD-3-Clause |
| python-multipart | 0.0.32 | Apache-2.0 |
| PyYAML | 6.0.3 | MIT |
| referencing | 0.37.0 | MIT |
| rpds-py | 2026.6.3 | MIT |
| SQLAlchemy | 2.0.52 | MIT |
| sse-starlette | 3.4.8 | BSD-3-Clause |
| starlette | 1.6.0 | BSD-3-Clause |
| truststore | 0.10.4 | MIT |
| typing-inspection | 0.4.4 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| uvicorn | 0.52.4 | BSD-3-Clause |
| uvloop | 0.22.1 | MIT; License :: OSI Approved :: Apache Software License; declared license of 'uvloop' |
| watchfiles | 1.2.0 | MIT |
| websockets | 15.0.1 | BSD-3-Clause; License :: OSI Approved :: BSD License; declared license file: LICENSE |

### Frontend production dependency inventory

Production dependency graph from package-lock.json SHA-256: fb269f6e5adc35755172d237b1768691155c61b039bf15ef2414efd1a015b106. All 15 non-dev lock entries were confirmed present in the installed dependency tree from the identical lockfile. The earlier npm SBOM (SHA-256 558498ad64cfbf9c3ac4c4f3d3c8533a9019de136df2eaef5bd70b4f3767e961) omitted five lockfile entries; do not use it alone as a complete redistribution inventory. Inclusion in this table does not establish that a component is emitted into a browser bundle.

| Component | Version | Declared license metadata |
|---|---|---|
| @babel/runtime | 7.29.7 | MIT |
| @tanstack/query-core | 5.101.2 | MIT |
| @tanstack/react-query | 5.101.2 | MIT |
| cookie-es | 3.1.1 | MIT |
| html-parse-stringify | 3.0.1 | MIT |
| i18next | 26.3.6 | MIT |
| lucide-react | 0.468.0 | ISC |
| react | 19.2.7 | MIT |
| react-dom | 19.2.7 | MIT |
| react-i18next | 17.0.10 | MIT |
| react-router | 8.3.0 | MIT |
| scheduler | 0.27.0 | MIT |
| typescript | 5.9.3 | Apache-2.0 |
| use-sync-external-store | 1.6.0 | MIT |
| void-elements | 3.1.0 | MIT |

### Rendered frontend module review

A separate instrumented Vite build from the qualified source and identical installed lockfile identified 12 package names in rendered modules, with no unresolved package names. In addition to entries above, the build-time dependency `@originjs/vite-plugin-federation` 1.4.1 (declared MulanPSL-2.0) contributes runtime code and requires redistribution review. The rendered-module build produced 27 assets; 26 were byte-identical to the qualified runtime image and `assets/remoteEntry.js` differed. Both remoteEntry.js files were structurally identical after scope-aware canonical renaming of 62 lexical bindings. Their original bytes still differ; this is not a byte-identical build attestation or a formal semantic proof.

Upstream license/notice files were collected for 15 of the 16 inventoried frontend packages in private review evidence. The installed html-parse-stringify 3.0.1 package had no matching top-level license/notice file; its exact npm release integrity matches the lockfile and its upstream commit ce46022f537ef9b050fac592f9fcc30bf838e5ba declares MIT in the README and package metadata, but no full license/notice text was located in that source tree. No later-version text was substituted. It was not identified in rendered modules. Review bundled assets and notices independently before redistribution.

## Redistribution review requirements

- Preserve original copyright, license and NOTICE texts where required; the table alone is not a substitute for those texts.
- Review LGPL obligations for Paramiko, psycopg and psycopg-binary, including applicable source availability and rights to replace or modify the covered libraries. Review MPL obligations for certifi and any modifications to covered files.
- Resolve non-normalized declarations against the upstream license files, including nkeys, uvloop and websockets. Do not infer a project license from dependency licenses.
- Check the actual bundled frontend assets, transitive build-time components incorporated into output, native wheels, Playwright/browser distribution, and Ubuntu operating-system packages before distributing binaries or container images.
- Preserve attribution and applicable notices for every redistributed component. Confirm corresponding source and offer requirements where applicable.
- Private SDK binaries and private deployment tooling remain excluded. Apache-2.0 applies only to project-owned community source; it does not relicense dependencies.

## Open gates

The approved initial release excludes prebuilt binaries, container images and installed dependencies. Binary redistribution remains blocked pending corresponding-source, native-library provenance, relinking and other applicable obligation reviews. The source-only scope and project license are approved by the maintainer; separate publication authorization is still required. Original upstream attribution must be preserved wherever third-party code is redistributed.
