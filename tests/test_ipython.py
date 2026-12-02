import os
from unittest import mock

import pytest


pytest.importorskip("IPython")


@mock.patch.dict(os.environ, {}, clear=True)
def test_ipython_existing_variable_no_override(tmp_path):
    from IPython.terminal.embed import InteractiveShellEmbed

    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text("a=b\n")
    os.chdir(tmp_path)
    os.environ["a"] = "c"

    ipshell = InteractiveShellEmbed()
    ipshell.run_line_magic("load_ext", "dotenv")
    ipshell.run_line_magic("dotenv", "")

    assert os.environ == {"a": "c"}


@mock.patch.dict(os.environ, {}, clear=True)
def test_ipython_existing_variable_override(tmp_path):
    from IPython.terminal.embed import InteractiveShellEmbed

    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text("a=b\n")
    os.chdir(tmp_path)
    os.environ["a"] = "c"

    ipshell = InteractiveShellEmbed()
    ipshell.run_line_magic("load_ext", "dotenv")
    ipshell.run_line_magic("dotenv", "-o")

    assert os.environ == {"a": "b"}


@mock.patch.dict(os.environ, {}, clear=True)
def test_ipython_new_variable(tmp_path):
    from IPython.terminal.embed import InteractiveShellEmbed

    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text("a=b\n")
    os.chdir(tmp_path)

    ipshell = InteractiveShellEmbed()
    ipshell.run_line_magic("load_ext", "dotenv")
    ipshell.run_line_magic("dotenv", "")

    assert os.environ == {"a": "b"}


def _shell():
    from IPython.terminal.embed import InteractiveShellEmbed

    ipshell = InteractiveShellEmbed()
    ipshell.run_line_magic("load_ext", "dotenv")
    return ipshell


@mock.patch.dict(os.environ, {"a": "base"}, clear=True)
def test_ipython_scope_opens_and_closes(tmp_path):
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text("a=scoped\nb=new\n")
    os.chdir(tmp_path)

    ipshell = _shell()
    ipshell.run_line_magic("dotenv", "--scope dev")

    assert os.environ == {"a": "base", "b": "new"}

    ipshell.run_line_magic("dotenv", "--close-scope dev")

    assert os.environ == {"a": "base"}


@mock.patch.dict(os.environ, {"a": "base"}, clear=True)
def test_ipython_scope_override_flag(tmp_path):
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text("a=scoped\n")
    os.chdir(tmp_path)

    ipshell = _shell()
    ipshell.run_line_magic("dotenv", "--scope dev -o")

    assert os.environ == {"a": "scoped"}

    ipshell.run_line_magic("dotenv", "--close-scope dev")

    assert os.environ == {"a": "base"}


@mock.patch.dict(os.environ, {}, clear=True)
def test_ipython_scope_uses_path_argument(tmp_path):
    os.chdir(tmp_path)
    (tmp_path / ".env").write_text("a=default\n")
    other = tmp_path / "other.env"
    other.write_text("a=other\n")

    ipshell = _shell()
    ipshell.run_line_magic("dotenv", f"--scope dev {other}")

    assert os.environ == {"a": "other"}

    ipshell.run_line_magic("dotenv", "--close-scope dev")

    assert os.environ == {}


@mock.patch.dict(os.environ, {}, clear=True)
def test_ipython_scope_duplicate_name_is_usage_error(tmp_path):
    from IPython.core.error import UsageError

    (tmp_path / ".env").write_text("a=one\n")
    os.chdir(tmp_path)

    ipshell = _shell()
    ipshell.run_line_magic("dotenv", "--scope dev")

    with pytest.raises(UsageError):
        ipshell.run_line_magic("dotenv", "--scope dev")

    # The environment is left exactly as the first scope set it.
    assert os.environ == {"a": "one"}

    ipshell.run_line_magic("dotenv", "--close-scope dev")

    assert os.environ == {}


@mock.patch.dict(os.environ, {}, clear=True)
def test_ipython_scope_empty_name_is_usage_error(tmp_path):
    from IPython.core.error import UsageError

    (tmp_path / ".env").write_text("a=one\n")
    os.chdir(tmp_path)

    ipshell = _shell()

    with pytest.raises(UsageError):
        ipshell.run_line_magic("dotenv", "--scope ''")

    with pytest.raises(UsageError):
        ipshell.run_line_magic("dotenv", "--close-scope ''")

    assert os.environ == {}


@mock.patch.dict(os.environ, {}, clear=True)
def test_ipython_close_unknown_scope_is_usage_error(tmp_path):
    from IPython.core.error import UsageError

    (tmp_path / ".env").write_text("a=one\n")
    os.chdir(tmp_path)

    ipshell = _shell()

    with pytest.raises(UsageError):
        ipshell.run_line_magic("dotenv", "--close-scope missing")

    assert os.environ == {}
