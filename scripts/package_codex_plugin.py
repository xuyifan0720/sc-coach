"""Assemble the local Codex marketplace under dist/codex-marketplace."""

import argparse
from pathlib import Path
from shutil import copy2, make_archive, rmtree
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
FILES = ("plugin.json", "mcp.json")
PROJECT_FILES = ("pyproject.toml", "uv.lock", "README.md", "LICENSE")
PACKAGE = Path("src/sc_analyzer")
MODULES = (
    "__init__.py", "bootstrap.py", "locations.py", "mcp_server.py", "paths.py", "profile.py",
)
SUBPACKAGES = ("analysis", "builds", "capture", "index", "recording", "replay", "tools", "viewer")
PACKAGE_DATA = ("locations.default.json", "capture/requirements.txt")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", action="store_true", help="also create a ZIP for distribution")
    args = parser.parse_args()
    source = ROOT / "codex-plugin"
    destination = ROOT / "dist" / "codex-marketplace"
    destination.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temp:
        marketplace = Path(temp) / "marketplace"
        plugin = marketplace / "sc-coach"
        catalog = marketplace / ".agents" / "plugins"
        plugin.mkdir(parents=True)
        catalog.mkdir(parents=True)
        copy2(source / "marketplace.json", catalog / "marketplace.json")
        for name in FILES:
            copy2(source / name, plugin / name)
        for name in PROJECT_FILES:
            copy2(ROOT / name, plugin / name)
        skill = Path("skills/sc2-coaching/SKILL.md")
        (plugin / skill).parent.mkdir(parents=True)
        copy2(source / skill, plugin / skill)
        package = plugin / PACKAGE
        package.mkdir(parents=True)
        for name in MODULES:
            copy2(ROOT / PACKAGE / name, package / name)
        for name in SUBPACKAGES:
            source_package = ROOT / PACKAGE / name
            target_package = package / name
            target_package.mkdir()
            for module in sorted(source_package.glob("*.py")):
                copy2(module, target_package / module.name)
        for name in PACKAGE_DATA:
            copy2(ROOT / PACKAGE / name, package / name)
        if destination.exists():
            rmtree(destination)
        marketplace.rename(destination)
    print(destination)
    if args.archive:
        archive = destination.with_name("sc-coach-codex-marketplace")
        print(make_archive(str(archive), "zip", root_dir=destination.parent, base_dir=destination.name))


if __name__ == "__main__":
    main()
