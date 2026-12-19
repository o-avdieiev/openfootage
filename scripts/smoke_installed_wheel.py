"""Install a built wheel into a fresh virtual environment and talk to `openfootage serve` over stdio.

Usage: uv run python scripts/smoke_installed_wheel.py dist/openfootage-*.whl

Checks that the four tools are listed and that list_sources answers. list_sources needs no network; the only
network access is installing the wheel's dependencies. Exits non-zero on any failure.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import anyio

from mcp import Client, StdioServerParameters

EXPECTED_TOOLS = {"list_sources", "search_footage", "get_clip_details", "download_clip"}
TIMEOUT_S = 60


def venv_bin(venv: Path, name: str) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / f"{name}.exe"
    return venv / "bin" / name


def install(wheel: Path, venv: Path) -> None:
    uv = shutil.which("uv")
    if uv:
        subprocess.run([uv, "venv", "--quiet", "--python", sys.executable, str(venv)], check=True)
        python = venv_bin(venv, "python")
        subprocess.run([uv, "pip", "install", "--quiet", "--python", str(python), str(wheel)], check=True)
    else:
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        subprocess.run([str(venv_bin(venv, "python")), "-m", "pip", "install", "--quiet", str(wheel)], check=True)


async def check(params: StdioServerParameters) -> None:
    with anyio.fail_after(TIMEOUT_S):
        async with Client(params) as client:
            tools = {tool.name for tool in (await client.list_tools()).tools}
            if tools != EXPECTED_TOOLS:
                raise SystemExit(f"unexpected tools: {sorted(tools)}")
            result = await client.call_tool("list_sources", {})
            if result.is_error or not isinstance(result.structured_content, dict):
                raise SystemExit(f"list_sources failed: {result.content}")
            sources = result.structured_content.get("sources")
            if not isinstance(sources, list) or not sources:
                raise SystemExit("list_sources returned no sources")
            sys.stdout.write(f"ok: {len(tools)} tools, {len(sources)} sources\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("wheel", type=Path)
    parser.add_argument(
        "--entry",
        choices=("serve", "function"),
        default="serve",
        help="'serve' runs the console script `openfootage serve`; 'function' calls openfootage.server.run_stdio() directly",
    )
    args = parser.parse_args()
    wheel: Path = args.wheel.resolve()
    if not wheel.is_file() or wheel.suffix != ".whl":
        raise SystemExit(f"not a wheel: {wheel}")
    with tempfile.TemporaryDirectory(prefix="openfootage-smoke-") as tmp:
        venv = Path(tmp) / "venv"
        install(wheel, venv)
        if args.entry == "serve":
            command, cmd_args = str(venv_bin(venv, "openfootage")), ["serve"]
        else:
            command, cmd_args = str(venv_bin(venv, "python")), ["-c", "from openfootage.server import run_stdio; run_stdio()"]
        # Run from the temp dir so the source tree cannot shadow the installed package.
        params = StdioServerParameters(command=command, args=cmd_args, cwd=tmp, env={"OPENFOOTAGE_LOG_LEVEL": "WARNING"})
        anyio.run(check, params)


if __name__ == "__main__":
    main()
