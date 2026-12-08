"""Fails if code that runs by itself on folder open, install or build appears in the repository.

The GitHub copy of this repository was injected with such code: a VS Code task that runs on
folder open, `node init` in the npm scripts, and a remote `eval` appended to vite.config.ts.
"""
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

FORBIDDEN_FILES = ["init", "app/init", ".vscode/tasks.json", ".vscode/eslint", ".vscode/eslint-check.cmd", ".vscode/eslint-check.sh", ".env"]
PAYLOAD_MARKERS = ["eth_getBlockByNumber", "x-payload-b64", "ETH_RPC_URL", "AUTH_API_KEY", "runOn\": \"folderOpen"]
SCRIPT_DIRS = ["app/src", "app/scripts", "server", "tools", "app"]


def _tracked_files():
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        return [ROOT / p for p in out.splitlines() if p]
    except (OSError, subprocess.CalledProcessError):
        return [p for p in ROOT.rglob("*") if p.is_file() and "node_modules" not in p.parts and ".git" not in p.parts]


def test_no_autorun_files():
    present = [f for f in FORBIDDEN_FILES if (ROOT / f).exists()]
    assert not present, f"Files that run code by themselves are present: {present}"


def test_npm_scripts_only_run_known_tools():
    allowed = re.compile(r"^(vite|tsc|vitest|node serve\.mjs|npm (ci|run|--prefix)|py -3 )")
    for pkg in [ROOT / "package.json", ROOT / "app" / "package.json"]:
        scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
        for name, cmd in scripts.items():
            assert not re.search(r"(pre|post)?install|prepare", name), f"{pkg.name}: lifecycle script '{name}'"
            for part in re.split(r"\s*&&\s*", cmd):
                assert allowed.match(part.strip()), f"{pkg.relative_to(ROOT)} script '{name}' runs '{part}'"


def test_build_config_has_no_remote_code():
    cfg = (ROOT / "app" / "vite.config.ts").read_text(encoding="utf-8")
    for bad in ("eval(", "atob(", "node-fetch", "process.env.AUTH", "import('http"):
        assert bad not in cfg, f"vite.config.ts contains {bad!r}"


def test_no_payload_markers_in_tracked_files():
    me = Path(__file__).resolve()
    hits = []
    for p in _tracked_files():
        if p.resolve() == me or p.suffix.lower() in {".pdf", ".png", ".webp", ".jpg", ".xlsx", ".db"} or not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        hits += [f"{p.relative_to(ROOT)}: {m}" for m in PAYLOAD_MARKERS if m in text]
    assert not hits, f"Payload markers found: {hits}"
