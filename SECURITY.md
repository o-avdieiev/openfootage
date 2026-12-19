# Security policy

## Supported versions

openfootage is in 0.x. Security fixes go into the latest release only.

| Version | Supported |
|---|---|
| latest 0.x release | yes |
| older releases | no |

## Reporting a vulnerability

**Do not open a public issue for a vulnerability.**

Report it privately through GitHub: go to the repository's **Security** tab and choose **Report a vulnerability** ([direct link](https://github.com/o-avdieiev/openfootage/security/advisories/new)). Only the maintainers can see the report.

Please include:

- what an attacker can do, and under which conditions;
- steps or a proof of concept to reproduce it;
- the openfootage version, Python version and operating system;
- whether the issue is already public.

What to expect: an acknowledgement within 7 days, an assessment within 14 days, and a fix or mitigation plan for confirmed issues as soon as practical. We will credit you in the advisory unless you prefer otherwise.

## Scope

In scope, for example:

- downloads escaping the download folder, overwriting files outside it, or following redirects to hosts outside a source's allowlist or to plain HTTP;
- content checks that let non-video content through as a download;
- secrets (API keys, tokens) appearing in logs, warnings, error messages, cache keys or `.license.json` sidecars;
- crashes or resource exhaustion that malicious upstream responses or tool arguments can trigger;
- anything that writes to stdout during an MCP session and corrupts the protocol.

Out of scope:

- wrong or incomplete license information from an archive (please report it as a [bug](https://github.com/o-avdieiev/openfootage/issues/new?template=bug.yml));
- vulnerabilities in the archives themselves, or in third-party providers installed through the entry point;
- issues that need an attacker who already controls your machine, your environment variables or your MCP client configuration.

## Security design

The safeguards are described in [docs/architecture.md](docs/architecture.md#details-and-downloads): allowlisted HTTPS hosts for every download hop, a size cap, content-type and file-signature checks, generated file names confined to the download root, atomic writes, and secret redaction.
