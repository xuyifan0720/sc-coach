"""Packaged MCP launchers for both clients and the Claude screenshot hook."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pytest
from mcp import Client, StdioServerParameters
from mcp.client.stdio import get_default_environment
from PIL import Image
from platformdirs import user_cache_path

from sc_analyzer.paths import RECORDINGS_DIR, SHOTS_DIR

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks" / "allow_screenshots.py"


def run_hook(event: dict) -> dict | None:
    out = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event), capture_output=True, text=True, check=True)
    return json.loads(out.stdout) if out.stdout.strip() else None


def read(path: str) -> dict:
    return {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": path}}


@pytest.mark.parametrize(
    "path",
    [
        SHOTS_DIR / "62ed0e7e7c2ce20a" / "19m36s_116_58.png",
        SHOTS_DIR / "62ed0e7e7c2ce20a" / "19m36s_army-ab12cd34_units.jsonl",  # a moment's units
        RECORDINGS_DIR / "62ed0e7e7c2ce20a" / "seg-3-ab12cd34.jsonl",
    ],
)
def test_screenshots_and_unit_files_are_allowed(path):
    decision = run_hook(read(str(path)))
    assert decision["hookSpecificOutput"]["permissionDecision"] == "allow"


@pytest.mark.parametrize(
    "path",
    [
        str(SHOTS_DIR / ".." / ".." / "secret.png"),  # climbs out of the folder
        str(SHOTS_DIR / "62ed0e7e7c2ce20a" / "19m36s.json"),  # not a screenshot or units file
        str(RECORDINGS_DIR / "62ed0e7e7c2ce20a" / "manifest.json"),
        str(SHOTS_DIR) + "-other/x.png",  # a folder that only starts with the same name
        str(Path.home() / "Desktop" / "shot.png"),
    ],
)
def test_everything_else_gets_the_usual_prompt(path):
    assert run_hook(read(path)) is None


def test_other_tools_are_ignored():
    event = {"tool_name": "Bash", "tool_input": {"command": f"cat {SHOTS_DIR}/a.png"}}
    assert run_hook(event) is None


def test_symlink_out_of_the_folder_is_not_allowed(tmp_path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("hook", HOOK)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    shots, outside = tmp_path / "shots", tmp_path / "outside.png"
    shots.mkdir()
    outside.write_bytes(b"")
    try:
        (shots / "link.png").symlink_to(outside)
    except OSError as exc:
        if sys.platform != "win32" or getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("Creating Windows symlinks requires Developer Mode or a symlink privilege")
    monkeypatch.setattr(hook, "FOLDERS", (shots,))
    assert not hook.allowed(str(shots / "link.png"))
    assert hook.allowed(str(shots / "real.png"))


def test_manifest_starts_the_server_and_hook_from_the_plugin():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    server = plugin["mcpServers"]["sc-analyzer"]
    assert server["command"] == "uv" and "sc-analyzer-mcp" in server["args"]
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())
    (entry,) = hooks["hooks"]["PreToolUse"]
    assert entry["matcher"] == "Read"
    hook = entry["hooks"][0]
    assert hook["command"] == "uv"
    assert "--no-project" in hook["args"]
    assert "--python" not in hook["args"]
    assert hook["args"][-1] == "${CLAUDE_PLUGIN_ROOT}/hooks/allow_screenshots.py"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows paths can be on different drives")
def test_other_windows_drive_gets_the_usual_prompt():
    other = "D:" if SHOTS_DIR.drive.upper() == "C:" else "C:"
    assert run_hook(read(other + r"\elsewhere\shot.png")) is None


@pytest.fixture(scope="module")
def plugin_packages(tmp_path_factory):
    stage = tmp_path_factory.mktemp("plugin-packages") / "checkout with spaces"
    stage.mkdir()
    for name in ("pyproject.toml", "uv.lock", "README.md", "LICENSE"):
        shutil.copy2(ROOT / name, stage / name)
    for name in ("src", "codex-plugin", ".claude-plugin", "hooks", "skills"):
        shutil.copytree(ROOT / name, stage / name, ignore=shutil.ignore_patterns("__pycache__"))
    private = stage / "src/sc_analyzer/gui"
    private.mkdir()
    (private / "__init__.py").touch()
    extra_module = stage / "src/local_settings.py"
    extra_module.touch()
    local_cache = stage / "src/sc_analyzer/capture/local.sqlite"
    local_cache.touch()
    (stage / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts/package_codex_plugin.py", stage / "scripts/package_codex_plugin.py")
    subprocess.run([sys.executable, str(stage / "scripts/package_codex_plugin.py"), "--archive"], check=True)
    extracted = stage / "extracted release"
    with ZipFile(stage / "dist/sc-coach-codex-marketplace.zip") as bundle:
        bundle.extractall(extracted)
    codex = extracted / "codex-marketplace/sc-coach"
    assert (codex / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()
    assert (codex / "src/sc_analyzer/locations.default.json").is_file()
    for name in ("engine.py", "deps.py", "requirements.txt", "render.py", "frames.py", "recorder.py", "locks.py", "jobs.py"):
        assert (codex / "src/sc_analyzer/capture" / name).is_file()
    for name in ("__init__.py", "reader.py", "store.py"):
        assert (codex / "src/sc_analyzer/recording" / name).is_file()
    for path in (private, extra_module, local_cache):
        assert not (codex / path.relative_to(stage)).exists()
    assert not (codex / "start-mcp.sh").exists()
    shutil.rmtree(private)
    extra_module.unlink()
    local_cache.unlink()
    return {"Codex": codex, "Claude Code": stage}


@pytest.fixture(params=[
    "matrix",
    pytest.param("system", marks=pytest.mark.skipif(
        sys.version_info[:2] != (3, 12), reason="system interpreter reuse is checked on the minimum Python",
    )),
    pytest.param("download", marks=pytest.mark.skipif(
        os.environ.get("SC2_TEST_PYTHON_DOWNLOAD") != "1", reason="requires a fresh Python download",
    )),
])
def startup_mode(request):
    return request.param


@pytest.fixture
def plugin_environment(tmp_path, startup_mode, request):
    uv = shutil.which("uv")
    assert uv, "The plugin launch check requires uv on PATH"
    home = tmp_path / "clean home"
    home.mkdir()
    local_app_data = str(home / "AppData" / "Local")
    env = get_default_environment()
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        LOCALAPPDATA=local_app_data,
        WIN_PD_OVERRIDE_LOCAL_APPDATA=local_app_data,
        XDG_CACHE_HOME=str(home / ".cache"),
        UV_NO_CONFIG="1",
        UV_PYTHON_INSTALL_DIR=str(tmp_path / "managed python"),
        UV_PYTHON_INSTALL_REGISTRY="0",
    )
    if "UV_OFFLINE" in os.environ:
        env["UV_OFFLINE"] = os.environ["UV_OFFLINE"]

    if startup_mode == "matrix":
        cache = subprocess.check_output([uv, "cache", "dir"], text=True).strip()
        env.update(UV_PYTHON=sys._base_executable, UV_CACHE_DIR=cache)
    else:
        # Windows source builds can hit MAX_PATH inside pytest's nested temp paths.
        scratch = TemporaryDirectory(prefix="sc2-uv-")
        request.addfinalizer(scratch.cleanup)
        env["UV_CACHE_DIR"] = str(Path(scratch.name) / "cache")
        env["UV_PYTHON_INSTALL_DIR"] = str(Path(scratch.name) / "python")
        if startup_mode == "system":
            # Let uv discover the base interpreter through its normal system search.
            env["UV_PYTHON_SEARCH_PATH"] = str(Path(sys._base_executable).parent)
            env["UV_PYTHON_NO_REGISTRY"] = "1"
        else:
            env["UV_PYTHON_PREFERENCE"] = "only-managed"
    return uv, home, env


def assert_python_install(startup_mode, env):
    managed = list(Path(env["UV_PYTHON_INSTALL_DIR"]).glob("cpython-*"))
    if startup_mode == "download":
        assert managed, "uv should download Python into the isolated install directory"
    else:
        assert not managed, "uv should reuse the existing Python"


@pytest.mark.parametrize("client_name", ["Codex", "Claude Code"])
def test_both_plugins_ship_the_coaching_skill(client_name, plugin_packages):
    skill = plugin_packages[client_name] / "skills/sc2-coaching/SKILL.md"
    assert skill.read_bytes() == (ROOT / "skills/sc2-coaching/SKILL.md").read_bytes()


@pytest.mark.parametrize("client_name", ["Codex", "Claude Code"])
async def test_installed_mcp_manifest_launches(client_name, plugin_packages, plugin_environment, startup_mode, tmp_path):
    root = plugin_packages[client_name]
    if client_name == "Codex":
        file = root / "mcp.json"
        root_var, data_var = "${PLUGIN_ROOT}", "${PLUGIN_DATA}"
    else:
        file = root / ".claude-plugin/plugin.json"
        root_var, data_var = "${CLAUDE_PLUGIN_ROOT}", "${CLAUDE_PLUGIN_DATA}"
    server = json.loads(file.read_text(encoding="utf-8"))["mcpServers"]["sc-analyzer"]
    assert server["command"] == "uv"
    uv, home, env = plugin_environment
    data = tmp_path / "plugin data"

    def expand(value):
        return value.replace(root_var, str(root)).replace(data_var, str(data))

    env.update({name: expand(value) for name, value in server["env"].items()})
    params = StdioServerParameters(command=uv, args=[expand(arg) for arg in server["args"]], env=env, cwd=home)

    async with Client(params, read_timeout_seconds=120) as client:
        assert "configure_sc2" in {tool.name for tool in (await client.list_tools()).tools}
        status = await client.call_tool("configure_sc2", {})
        assert not status.is_error, status.content[0].text
        result = json.loads(status.content[0].text)
        assert result["configured"] == {"replay_folders": [], "sc2_install": None, "battle_net_cache": None}
        replay = os.environ.get("SC2_TEST_REPLAY")
        if replay:
            result = await client.call_tool("get_replay_players", {"path": str(Path(replay).resolve(strict=True))})
            assert not result.is_error, result.content[0].text
            assert len(json.loads(result.content[0].text)["players"]) >= 2
    config = (data / "venv" / "pyvenv.cfg").read_text(encoding="utf-8")
    settings = dict(line.split(" = ", 1) for line in config.splitlines() if " = " in line)
    if startup_mode == "download":
        assert Path(settings["home"]).resolve().is_relative_to(Path(env["UV_PYTHON_INSTALL_DIR"]).resolve())
        assert tuple(map(int, settings["version_info"].split(".")[:2])) in {(3, minor) for minor in range(12, 16)}
    else:
        base_python = Path(sys._base_executable)
        assert (Path(settings["home"]) / base_python.name).resolve() == base_python.resolve()
    assert_python_install(startup_mode, env)
    assert not (root / ".venv").exists()


def test_installed_claude_hook(plugin_packages, plugin_environment, startup_mode, monkeypatch):
    root = plugin_packages["Claude Code"]
    manifest = json.loads((root / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    hook = manifest["hooks"]["PreToolUse"][0]["hooks"][0]
    assert hook["command"] == "uv"
    uv, home, env = plugin_environment
    args = [uv, *(arg.replace("${CLAUDE_PLUGIN_ROOT}", str(root)) for arg in hook["args"])]

    with monkeypatch.context() as scoped:
        for name in ("HOME", "USERPROFILE", "LOCALAPPDATA", "WIN_PD_OVERRIDE_LOCAL_APPDATA", "XDG_CACHE_HOME"):
            scoped.setenv(name, env[name])
        screenshot = user_cache_path("sc_analyzer", appauthor=False) / "shots" / "game.png"
    screenshot.parent.mkdir(parents=True)
    Image.new("RGB", (1, 1)).save(screenshot)
    unrelated = home / "game.png"
    shutil.copy2(screenshot, unrelated)

    def decision_for(path):
        result = subprocess.run(
            args, input=json.dumps(read(str(path))), capture_output=True, text=True,
            env=env, cwd=home, timeout=120,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout) if result.stdout.strip() else None

    assert decision_for(screenshot)["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert decision_for(unrelated) is None
    assert_python_install(startup_mode, env)
