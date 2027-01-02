"""Build a self-contained WBSM Agent Plugin directory from repository skills."""

import argparse
import json
from pathlib import Path
import shutil
from urllib.parse import urlsplit


def build_plugin(output, mcp_url):
    parsed = urlsplit(mcp_url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.fragment or parsed.query
            or (parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "::1", "localhost"})):
        raise ValueError("Use a loopback HTTP or an HTTPS MCP URL without credentials, query or fragment.")
    source = Path(__file__).resolve().parent
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    manifest = {
        "name": "wbsm-operations",
        "version": "0.4.23",
        "description": "Windows task receipts and approved maintenance workflows for WBSM.",
    }
    schema = "https://agent-plugins.org/schemas/1.0.0/"
    files = {
        "plugin.json": {"$schema": schema + "plugin.schema.json", **manifest},
        ".codex-plugin/plugin.json": manifest,
        ".agents/plugins/marketplace.json": {
            "name": "wbsm-local",
            "interface": {"displayName": "WBSM Local"},
            "plugins": [{
                "name": manifest["name"],
                "source": {"source": "local", "path": "./"},
                "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                "category": "Productivity",
            }],
        },
        "mcp.json": {"$schema": schema + "mcp.schema.json", "mcpServers": {
            "wbsm": {"type": "streamable-http", "url": mcp_url},
        }},
        ".claude-plugin/plugin.json": manifest,
        ".mcp.json": {"mcpServers": {"wbsm": {
            "type": "http", "url": mcp_url, "headers": {"X-API-Key": "${WBSM_API_KEY}"},
        }}},
    }
    for name, data in files.items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    for name in ("wbsm-browser", "wbsm-operations"):
        shutil.copytree(source / "skills" / name, output / "skills" / name)
    for name in ("remote_cli.py", "management_client.py", "approve_app.py"):
        shutil.copyfile(source / name, output / name)
    shutil.copyfile(source / "LICENSE", output / "LICENSE")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--mcp-url", default="http://127.0.0.1:8765/mcp")
    arguments = parser.parse_args()
    build_plugin(arguments.output, arguments.mcp_url)
