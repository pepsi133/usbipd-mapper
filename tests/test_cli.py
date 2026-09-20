import contextlib
import io
import json
import subprocess
import sys

import pytest

from usbipd_mapper import cli


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture(autouse=True)
def isolated_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("USBIPD_MAPPER_CONFIG_DIR", str(tmp_path / "cfg"))


def test_json_bogus_command_is_usage_error():
    code, out, err = run(["--json", "bogus"])
    assert code == 2
    envelope = json.loads(out)  # must parse: nothing else was written to stdout
    assert envelope["ok"] is False
    assert envelope["error"]["code"] == "usage_error"
    assert err == ""


def test_no_command_is_usage_error():
    code, out, _ = run(["--json"])
    assert code == 2
    assert json.loads(out)["error"]["code"] == "usage_error"


def test_human_mode_usage_error_goes_to_stderr_not_stdout():
    code, out, err = run(["bogus"])
    assert code == 2
    assert out == ""
    assert "error:" in err


def test_subprocess_json_bogus_command_parses_and_exits_2():
    """End-to-end acceptance: the console-script entry point behaves the
    same as the in-process call above."""
    proc = subprocess.run(
        [sys.executable, "-m", "usbipd_mapper", "--json", "bogus"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2
    envelope = json.loads(proc.stdout)
    assert envelope["ok"] is False
    assert envelope["error"]["code"] == "usage_error"


def test_json_after_the_command_is_a_usage_error_and_readme_says_where_it_goes():
    """closure D11: `--json` is a global flag. It only parses before the
    command, and the README has to say so with an example."""
    from pathlib import Path

    code, out, err = run(["list", "--json"])
    assert code == 2
    code, _, _ = run(["--json", "list", "--json"])
    assert code == 2
    readme = Path(__file__).resolve().parent.parent.joinpath("README.md").read_text()
    assert "`--json` is a global flag" in readme
    assert "usbipd-mapper --json list" in readme


@pytest.mark.parametrize("argv", [["--version"], ["--json", "--version"], ["--version", "list"]])
def test_version_prints_the_bare_string_and_exits_0(argv):
    """closure task 5: `--version` prints exactly `0.1.0` to stdout, ignores
    `--json`, and exits 0."""
    from usbipd_mapper import __version__

    assert __version__ == "0.1.0"
    code, out, err = run(argv)
    assert code == 0
    assert out == "0.1.0\n"
    assert err == ""
