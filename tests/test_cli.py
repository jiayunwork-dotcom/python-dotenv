import os
import sh
import stat
from pathlib import Path
from typing import Optional

import pytest

import dotenv
from dotenv.cli import cli as dotenv_cli
from dotenv.version import __version__


def stderr_of(result) -> str:
    """Return the captured standard error across Click versions.

    Click >= 8.2 separates streams and exposes ``stderr``; older versions
    merge everything into ``output`` (mixed stderr is only used when there is
    no standard output, which is the case for the conflict tests below).
    """
    return getattr(result, "stderr", result.output)


def stdout_of(result) -> str:
    """Return the captured standard output across Click versions."""
    return getattr(result, "stdout", result.output)


@pytest.mark.parametrize(
    "format,content,expected",
    (
        (None, "x='a b c'", '''x=a b c\n'''),
        ("simple", "x='a b c'", '''x=a b c\n'''),
        ("simple", """x='"a b c"'""", '''x="a b c"\n'''),
        ("simple", '''x="'a b c'"''', '''x='a b c'\n'''),
        ("json", "x='a b c'", '''{\n  "x": "a b c"\n}\n'''),
        ("shell", "x='a b c'", "x='a b c'\n"),
        ("shell", """x='"a b c"'""", '''x='"a b c"'\n'''),
        ("shell", '''x="'a b c'"''', '''x=''"'"'a b c'"'"''\n'''),
        ("shell", "x='a\nb\nc'", "x='a\nb\nc'\n"),
        ("export", "x='a b c'", '''export x='a b c'\n'''),
    )
)
def test_list(cli, dotenv_path, format: Optional[str], content: str, expected: str):
    dotenv_path.write_text(content + '\n')

    args = ['--file', dotenv_path, 'list']
    if format is not None:
        args.extend(['--format', format])

    result = cli.invoke(dotenv_cli, args)

    assert (result.exit_code, result.output) == (0, expected)


def test_list_non_existent_file(cli):
    result = cli.invoke(dotenv_cli, ['--file', 'nx_file', 'list'])

    assert result.exit_code == 2, result.output
    assert "Error opening env file" in result.output


def test_list_not_a_file(cli):
    result = cli.invoke(dotenv_cli, ['--file', '.', 'list'])

    assert result.exit_code == 2, result.output
    assert "Error opening env file" in result.output


def test_list_no_file(cli):
    result = cli.invoke(dotenv.cli.list, [])

    assert (result.exit_code, result.output) == (1, "")


def test_get_existing_value(cli, dotenv_path):
    dotenv_path.write_text("a=b")

    result = cli.invoke(dotenv_cli, ['--file', dotenv_path, 'get', 'a'])

    assert (result.exit_code, result.output) == (0, "b\n")


def test_get_non_existent_value(cli, dotenv_path):
    result = cli.invoke(dotenv_cli, ['--file', dotenv_path, 'get', 'a'])

    assert (result.exit_code, result.output) == (1, "")


def test_get_non_existent_file(cli):
    result = cli.invoke(dotenv_cli, ['--file', 'nx_file', 'get', 'a'])

    assert result.exit_code == 2
    assert "Error opening env file" in result.output


def test_get_not_a_file(cli):
    result = cli.invoke(dotenv_cli, ['--file', '.', 'get', 'a'])

    assert result.exit_code == 2
    assert "Error opening env file" in result.output


def test_unset_existing_value(cli, dotenv_path):
    dotenv_path.write_text("a=b")

    result = cli.invoke(dotenv_cli, ['--file', dotenv_path, 'unset', 'a'])

    assert (result.exit_code, result.output) == (0, "Successfully removed a\n")
    assert dotenv_path.read_text() == ""


def test_unset_non_existent_value(cli, dotenv_path):
    result = cli.invoke(dotenv_cli, ['--file', dotenv_path, 'unset', 'a'])

    assert result.exit_code == 1
    assert stdout_of(result) == ""
    assert dotenv_path.read_text() == ""


def _patch_conflicting_edit(monkeypatch):
    """Make the verification read observe an externally committed change."""
    from dotenv import main as dotenv_main

    original_read = dotenv_main._read_edit_base
    calls = {"count": 0}

    def read_with_external_commit(path, encoding):
        result = original_read(path, encoding)
        calls["count"] += 1
        if calls["count"] == 2:
            with open(path, "wb") as stream:
                stream.write(b"a=external\n")
            return original_read(path, encoding)
        return result

    monkeypatch.setattr(dotenv_main, "_read_edit_base", read_with_external_commit)


def test_set_edit_conflict(cli, dotenv_path, monkeypatch):
    dotenv_path.write_bytes(b"a=1\n")
    _patch_conflicting_edit(monkeypatch)

    result = cli.invoke(dotenv_cli, ['--file', dotenv_path, 'set', 'a', 'x'])

    assert result.exit_code == 2
    assert stdout_of(result) == ""
    assert stderr_of(result) == "dotenv edit conflict\n"
    assert dotenv_path.read_bytes() == b"a=external\n"


def test_unset_edit_conflict(cli, dotenv_path, monkeypatch):
    dotenv_path.write_bytes(b"a=1\n")
    _patch_conflicting_edit(monkeypatch)

    result = cli.invoke(dotenv_cli, ['--file', dotenv_path, 'unset', 'a'])

    assert result.exit_code == 2
    assert stdout_of(result) == ""
    assert stderr_of(result) == "dotenv edit conflict\n"
    assert dotenv_path.read_bytes() == b"a=external\n"


def test_set_keeps_line_endings_and_file_mode(cli, dotenv_path):
    dotenv_path.write_bytes(b"a=1\r\nb=2\n")
    dotenv_path.chmod(0o640)

    result = cli.invoke(dotenv_cli, ['--file', dotenv_path, 'set', 'a', 'x'])

    assert result.exit_code == 0
    assert stdout_of(result) == "a=x\n"
    assert dotenv_path.read_bytes() == b"a='x'\r\nb=2\n"
    assert stat.S_IMODE(dotenv_path.stat().st_mode) == 0o640


def test_unset_keeps_line_endings_and_file_mode(cli, dotenv_path):
    dotenv_path.write_bytes(b"a=1\r\n\r\nb=2\n")
    dotenv_path.chmod(0o751)

    result = cli.invoke(dotenv_cli, ['--file', dotenv_path, 'unset', 'a'])

    assert result.exit_code == 0
    assert stdout_of(result) == "Successfully removed a\n"
    assert dotenv_path.read_bytes() == b"\r\nb=2\n"
    assert stat.S_IMODE(dotenv_path.stat().st_mode) == 0o751


def test_set_creates_missing_file_with_mode_600(cli, tmp_path):
    path = tmp_path / "created.env"

    result = cli.invoke(dotenv_cli, ['--file', str(path), 'set', 'a', 'b'])

    assert result.exit_code == 0
    assert stdout_of(result) == "a=b\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_bytes() == b"a='b'\n"


def test_unset_missing_path_does_not_create_file(cli, tmp_path):
    path = tmp_path / "absent.env"

    result = cli.invoke(dotenv_cli, ['--file', str(path), 'unset', 'a'])

    assert result.exit_code == 1
    assert stdout_of(result) == ""
    assert not path.exists()


@pytest.mark.parametrize(
    "quote_mode,variable,value,expected",
    (
        ("always", "a", "x", "a='x'\n"),
        ("never", "a", "x", 'a=x\n'),
        ("auto", "a", "x", "a=x\n"),
        ("auto", "a", "x y", "a='x y'\n"),
        ("auto", "a", "$", "a='$'\n"),
    )
)
def test_set_quote_options(cli, dotenv_path, quote_mode, variable, value, expected):
    result = cli.invoke(
        dotenv_cli,
        ["--file", dotenv_path, "--export", "false", "--quote", quote_mode, "set", variable, value]
    )

    assert (result.exit_code, result.output) == (0, "{}={}\n".format(variable, value))
    assert dotenv_path.read_text() == expected


@pytest.mark.parametrize(
    "dotenv_path,export_mode,variable,value,expected",
    (
        (Path(".nx_file"), "true", "a", "x", "export a='x'\n"),
        (Path(".nx_file"), "false", "a", "x", "a='x'\n"),
    )
)
def test_set_export(cli, dotenv_path, export_mode, variable, value, expected):
    result = cli.invoke(
        dotenv_cli,
        ["--file", dotenv_path, "--quote", "always", "--export", export_mode, "set", variable, value]
    )

    assert (result.exit_code, result.output) == (0, "{}={}\n".format(variable, value))
    assert dotenv_path.read_text() == expected


def test_set_non_existent_file(cli):
    result = cli.invoke(dotenv.cli.set, ["a", "b"])

    assert (result.exit_code, result.output) == (1, "")


def test_set_no_file(cli):
    result = cli.invoke(dotenv_cli, ["--file", "nx_file", "set"])

    assert result.exit_code == 2
    assert "Missing argument" in result.output


def test_get_default_path(tmp_path):
    with sh.pushd(tmp_path):
        (tmp_path / ".env").write_text("a=b")

        result = sh.dotenv("get", "a")

        assert result == "b\n"


def test_run(tmp_path):
    with sh.pushd(tmp_path):
        (tmp_path / ".env").write_text("a=b")

        result = sh.dotenv("run", "printenv", "a")

        assert result == "b\n"


def test_run_with_existing_variable(tmp_path):
    with sh.pushd(tmp_path):
        (tmp_path / ".env").write_text("a=b")
        env = dict(os.environ)
        env.update({"LANG": "en_US.UTF-8", "a": "c"})

        result = sh.dotenv("run", "printenv", "a", _env=env)

        assert result == "b\n"


def test_run_with_existing_variable_not_overridden(tmp_path):
    with sh.pushd(tmp_path):
        (tmp_path / ".env").write_text("a=b")
        env = dict(os.environ)
        env.update({"LANG": "en_US.UTF-8", "a": "c"})

        result = sh.dotenv("run", "--no-override", "printenv", "a", _env=env)

        assert result == "c\n"


def test_run_with_none_value(tmp_path):
    with sh.pushd(tmp_path):
        (tmp_path / ".env").write_text("a=b\nc")

        result = sh.dotenv("run", "printenv", "a")

        assert result == "b\n"


def test_run_with_other_env(dotenv_path):
    dotenv_path.write_text("a=b")

    result = sh.dotenv("--file", dotenv_path, "run", "printenv", "a")

    assert result == "b\n"


def test_run_without_cmd(cli):
    result = cli.invoke(dotenv_cli, ['run'])

    assert result.exit_code == 2
    assert "Invalid value for '-f'" in result.output


def test_run_with_invalid_cmd(cli):
    result = cli.invoke(dotenv_cli, ['run', 'i_do_not_exist'])

    assert result.exit_code == 2
    assert "Invalid value for '-f'" in result.output


def test_run_with_version(cli):
    result = cli.invoke(dotenv_cli, ['--version'])

    assert result.exit_code == 0
    assert result.output.strip().endswith(__version__)


SECRET_FILE = (
    "TOKEN=secret\n"
    "DERIVED=pre-${TOKEN}-post\n"
    "PUBLIC=ok\n"
    "token=lower\n"
    "LITERAL=${MISSING:-fallback}\n"
)


def test_list_with_secret_key(cli, dotenv_path):
    dotenv_path.write_text(SECRET_FILE)

    result = cli.invoke(
        dotenv_cli,
        ['--file', dotenv_path, '--secret-key', 'TOKEN', 'list'],
    )

    assert result.exit_code == 0, result.output
    assert 'TOKEN' not in result.output
    assert 'secret' not in result.output
    assert 'DERIVED' not in result.output
    assert 'PUBLIC=ok' in result.output
    assert 'token=lower' in result.output
    assert 'LITERAL=fallback' in result.output


def test_list_with_repeated_secret_keys(cli, dotenv_path):
    dotenv_path.write_text("S1=a\nS2=b\nX=${S1}${S2}\nY=z\n")

    result = cli.invoke(
        dotenv_cli,
        ['--file', dotenv_path,
         '--secret-key', 'S1', '--secret-key', 'S2', 'list'],
    )

    assert result.exit_code == 0, result.output
    assert result.output == 'Y=z\n'


def test_list_with_secret_key_json_format(cli, dotenv_path):
    import json

    dotenv_path.write_text(SECRET_FILE)

    result = cli.invoke(
        dotenv_cli,
        ['--file', dotenv_path, '--secret-key', 'TOKEN',
         'list', '--format', 'json'],
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        'PUBLIC': 'ok',
        'token': 'lower',
        'LITERAL': 'fallback',
    }


def test_list_with_secret_key_shell_format(cli, dotenv_path):
    dotenv_path.write_text("TOKEN=a b\nDERIVED=${TOKEN}\nPUBLIC=x\n")

    result = cli.invoke(
        dotenv_cli,
        ['--file', dotenv_path, '--secret-key', 'TOKEN',
         'list', '--format', 'shell'],
    )

    assert result.exit_code == 0, result.output
    assert 'TOKEN' not in result.output
    assert result.output == 'PUBLIC=x\n'


def test_get_secret_key_is_like_missing(cli, dotenv_path):
    dotenv_path.write_text(SECRET_FILE)

    for key in ('TOKEN', 'DERIVED'):
        result = cli.invoke(
            dotenv_cli,
            ['--file', dotenv_path, '--secret-key', 'TOKEN', 'get', key],
        )

        assert (result.exit_code, result.output) == (1, "")


def test_get_non_secret_key_with_secret_filter(cli, dotenv_path):
    dotenv_path.write_text(SECRET_FILE)

    result = cli.invoke(
        dotenv_cli,
        ['--file', dotenv_path, '--secret-key', 'TOKEN', 'get', 'PUBLIC'],
    )

    assert (result.exit_code, result.output) == (0, "ok\n")


def test_empty_secret_key_name_is_parameter_error(cli, dotenv_path):
    dotenv_path.write_text("A=b\n")

    for command in (['list'], ['get', 'A'], ['run', '--', 'true']):
        result = cli.invoke(
            dotenv_cli,
            ['--file', dotenv_path, '--secret-key', ''] + command,
        )

        assert result.exit_code == 2, result.output
        assert "Invalid value for '--secret-key'" in result.output


def test_run_with_secret_key(tmp_path):
    with sh.pushd(tmp_path):
        (tmp_path / ".env").write_text(
            "TOKEN=fromfile\nDERIVED=${TOKEN}-x\nPUBLIC=ok\nNOEQ\n"
        )
        env = dict(os.environ)
        env.update({"LANG": "en_US.UTF-8", "TOKEN": "procvalue"})

        public = sh.dotenv("--secret-key", "TOKEN", "run", "printenv",
                           "PUBLIC", _env=env)
        assert public == "ok\n"

        missing = sh.dotenv("--secret-key", "TOKEN", "run", "printenv",
                            "TOKEN", _env=env, _ok_code=[1])
        assert missing == ""

        derived = sh.dotenv("--secret-key", "TOKEN", "run", "printenv",
                            "DERIVED", _env=env, _ok_code=[1])
        assert derived == ""

        noeq = sh.dotenv("--secret-key", "TOKEN", "run", "printenv",
                         "NOEQ", _env=env, _ok_code=[1])
        assert noeq == ""


def test_run_with_secret_key_and_no_override(tmp_path):
    with sh.pushd(tmp_path):
        (tmp_path / ".env").write_text("TOKEN=fromfile\nPUBLIC=file\n")
        env = dict(os.environ)
        env.update({"LANG": "en_US.UTF-8",
                    "TOKEN": "procvalue", "PUBLIC": "procpublic"})

        result = sh.dotenv("--secret-key", "TOKEN", "run", "--no-override",
                           "printenv", "PUBLIC", _env=env)
        assert result == "procpublic\n"

        missing = sh.dotenv("--secret-key", "TOKEN", "run", "--no-override",
                            "printenv", "TOKEN", _env=env, _ok_code=[1])
        assert missing == ""


def test_run_without_secret_key_keeps_behavior(tmp_path):
    with sh.pushd(tmp_path):
        (tmp_path / ".env").write_text("a=b")

        result = sh.dotenv("run", "printenv", "a")

        assert result == "b\n"
