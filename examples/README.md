# MCP client configuration examples

| File | Client | Where it goes |
|---|---|---|
| [mcp.json](mcp.json) | Claude Code (project scope) | `.mcp.json` in your project root |
| [claude-desktop.json](claude-desktop.json) | Claude Desktop | `claude_desktop_config.json` (Settings → Developer → Edit Config) |
| [cursor.json](cursor.json) | Cursor | `.cursor/mcp.json` in your project, or `~/.cursor/mcp.json` |

The PyPI package is not published yet, so these run openfootage from GitHub (`uvx --from git+https://github.com/o-avdieiev/openfootage …`). Once it is on PyPI, replace `args` with `["openfootage", "serve"]`.

Settings go in `env`; see the [configuration table](../README.md#configuration). Replace or remove the example `OPENFOOTAGE_CONTACT` value.
