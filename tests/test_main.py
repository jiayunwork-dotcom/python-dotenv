import io
import logging
import os
import stat
import sys
import textwrap
import threading
from unittest import mock

import pytest
import sh

import dotenv


def test_set_key_no_file(tmp_path):
    nx_path = tmp_path / "nx"
    logger = logging.getLogger("dotenv.main")

    with mock.patch.object(logger, "warning"):
        result = dotenv.set_key(nx_path, "foo", "bar")

    assert result == (True, "foo", "bar")
    assert nx_path.exists()


@pytest.mark.parametrize(
    "before,key,value,expected,after",
    [
        ("", "a", "", (True, "a", ""), "a=''\n"),
        ("", "a", "b", (True, "a", "b"), "a='b'\n"),
        ("", "a", "'b'", (True, "a", "'b'"), "a='\\'b\\''\n"),
        ("", "a", '"b"', (True, "a", '"b"'), "a='\"b\"'\n"),
        ("", "a", "b'c", (True, "a", "b'c"), "a='b\\'c'\n"),
        ("", "a", 'b"c', (True, "a", 'b"c'), "a='b\"c'\n"),
        ("a=b", "a", "c", (True, "a", "c"), "a='c'\n"),
        ("a=b\n", "a", "c", (True, "a", "c"), "a='c'\n"),
        ("a=b\n\n", "a", "c", (True, "a", "c"), "a='c'\n\n"),
        ("a=b\nc=d", "a", "e", (True, "a", "e"), "a='e'\nc=d"),
        ("a=b\nc=d\ne=f", "c", "g", (True, "c", "g"), "a=b\nc='g'\ne=f"),
        ("a=b\n", "c", "d", (True, "c", "d"), "a=b\nc='d'\n"),
        ("a=b", "c", "d", (True, "c", "d"), "a=b\nc='d'\n"),
    ],
)
def test_set_key(dotenv_path, before, key, value, expected, after):
    logger = logging.getLogger("dotenv.main")
    dotenv_path.write_text(before)

    with mock.patch.object(logger, "warning") as mock_warning:
        result = dotenv.set_key(dotenv_path, key, value)

    assert result == expected
    assert dotenv_path.read_text() == after
    mock_warning.assert_not_called()


def test_set_key_encoding(dotenv_path):
    encoding = "latin-1"

    result = dotenv.set_key(dotenv_path, "a", "é", encoding=encoding)

    assert result == (True, "a", "é")
    assert dotenv_path.read_text(encoding=encoding) == "a='é'\n"


def test_set_key_permission_error(dotenv_path):
    dotenv_path.chmod(0o000)

    with pytest.raises(Exception):
        dotenv.set_key(dotenv_path, "a", "b")

    dotenv_path.chmod(0o600)
    assert dotenv_path.read_text() == ""


def test_get_key_no_file(tmp_path):
    nx_path = tmp_path / "nx"
    logger = logging.getLogger("dotenv.main")

    with (
        mock.patch.object(logger, "info") as mock_info,
        mock.patch.object(logger, "warning") as mock_warning,
    ):
        result = dotenv.get_key(nx_path, "foo")

    assert result is None
    mock_info.assert_has_calls(
        calls=[
            mock.call("python-dotenv could not find configuration file %s.", nx_path)
        ],
    )
    mock_warning.assert_has_calls(
        calls=[mock.call("Key %s not found in %s.", "foo", nx_path)],
    )


def test_get_key_not_found(dotenv_path):
    logger = logging.getLogger("dotenv.main")

    with mock.patch.object(logger, "warning") as mock_warning:
        result = dotenv.get_key(dotenv_path, "foo")

    assert result is None
    mock_warning.assert_called_once_with("Key %s not found in %s.", "foo", dotenv_path)


def test_get_key_ok(dotenv_path):
    logger = logging.getLogger("dotenv.main")
    dotenv_path.write_text("foo=bar")

    with mock.patch.object(logger, "warning") as mock_warning:
        result = dotenv.get_key(dotenv_path, "foo")

    assert result == "bar"
    mock_warning.assert_not_called()


def test_get_key_encoding(dotenv_path):
    encoding = "latin-1"
    dotenv_path.write_text("é=è", encoding=encoding)

    result = dotenv.get_key(dotenv_path, "é", encoding=encoding)

    assert result == "è"


def test_get_key_none(dotenv_path):
    logger = logging.getLogger("dotenv.main")
    dotenv_path.write_text("foo")

    with mock.patch.object(logger, "warning") as mock_warning:
        result = dotenv.get_key(dotenv_path, "foo")

    assert result is None
    mock_warning.assert_not_called()


def test_unset_with_value(dotenv_path):
    logger = logging.getLogger("dotenv.main")
    dotenv_path.write_text("a=b\nc=d")

    with mock.patch.object(logger, "warning") as mock_warning:
        result = dotenv.unset_key(dotenv_path, "a")

    assert result == (True, "a")
    assert dotenv_path.read_text() == "c=d"
    mock_warning.assert_not_called()


def test_unset_no_value(dotenv_path):
    logger = logging.getLogger("dotenv.main")
    dotenv_path.write_text("foo")

    with mock.patch.object(logger, "warning") as mock_warning:
        result = dotenv.unset_key(dotenv_path, "foo")

    assert result == (True, "foo")
    assert dotenv_path.read_text() == ""
    mock_warning.assert_not_called()


def test_unset_encoding(dotenv_path):
    encoding = "latin-1"
    dotenv_path.write_text("é=x", encoding=encoding)

    result = dotenv.unset_key(dotenv_path, "é", encoding=encoding)

    assert result == (True, "é")
    assert dotenv_path.read_text(encoding=encoding) == ""


def test_set_key_unauthorized_file(dotenv_path):
    dotenv_path.chmod(0o000)

    with pytest.raises(PermissionError):
        dotenv.set_key(dotenv_path, "a", "x")


def test_unset_non_existent_file(tmp_path):
    nx_path = tmp_path / "nx"
    logger = logging.getLogger("dotenv.main")

    with mock.patch.object(logger, "warning") as mock_warning:
        result = dotenv.unset_key(nx_path, "foo")

    assert result == (None, "foo")
    assert not nx_path.exists()
    mock_warning.assert_called_once_with(
        "Can't delete from %s - it doesn't exist.",
        nx_path,
    )


def test_unset_missing_key_does_not_touch_file(dotenv_path):
    dotenv_path.write_bytes(b"a=b\n# comment\n")
    dotenv_path.chmod(0o640)
    before = dotenv_path.stat()
    logger = logging.getLogger("dotenv.main")

    with mock.patch.object(logger, "warning") as mock_warning:
        result = dotenv.unset_key(dotenv_path, "missing")

    after = dotenv_path.stat()
    assert result == (None, "missing")
    assert dotenv_path.read_bytes() == b"a=b\n# comment\n"
    assert after.st_mtime_ns == before.st_mtime_ns
    assert stat.S_IMODE(after.st_mode) == 0o640
    mock_warning.assert_called_once_with(
        "Key %s not removed from %s - key doesn't exist.", "missing", dotenv_path
    )


@pytest.mark.parametrize(
    "before,key,value,after",
    [
        # Each replaced record keeps its own line ending; the file may mix them.
        (b"a=1\r\nb=2\na=3\n", "a", "x", b"a='x'\r\nb=2\na='x'\n"),
        (b"a=1\rb=2\r", "a", "x", b"a='x'\rb=2\r"),
        # A record without an ending gets an LF.
        (b"a=1", "a", "x", b"a='x'\n"),
        # All occurrences of the key are replaced.
        (b"a=1\na=2\r\na=3", "a", "x", b"a='x'\na='x'\r\na='x'\n"),
        # Appending adds a separating LF only when one is missing.
        (b"a=b", "c", "d", b"a=b\nc='d'\n"),
        (b"a=b\n", "c", "d", b"a=b\nc='d'\n"),
        (b"a=b\r\n", "c", "d", b"a=b\r\nc='d'\n"),
        (b"a=b\r", "c", "d", b"a=b\rc='d'\n"),
        # Untouched regions, including quoted multiline values and blank or
        # comment lines, are preserved byte for byte.
        (
            b"# header\r\n\r\na=1\nm='line1\nline2'\n  \n",
            "a",
            "z",
            b"# header\r\n\r\na='z'\nm='line1\nline2'\n  \n",
        ),
        # Empty values and keys without an equals sign are ordinary records.
        (b"empty=\nnoeq\n", "empty", "", b"empty=''\nnoeq\n"),
        (b"empty=\nnoeq\n", "noeq", "v", b"empty=\nnoeq='v'\n"),
    ],
)
def test_set_key_preserves_bytes_and_line_endings(dotenv_path, before, key, value, after):
    dotenv_path.write_bytes(before)

    result = dotenv.set_key(dotenv_path, key, value)

    assert result == (True, key, value)
    assert dotenv_path.read_bytes() == after


def test_set_key_export_option_unchanged(dotenv_path):
    dotenv_path.write_bytes(b"a=old\r\n")

    result = dotenv.set_key(dotenv_path, "a", "new", export=True)

    assert result == (True, "a", "new")
    assert dotenv_path.read_bytes() == b"export a='new'\r\n"


@pytest.mark.parametrize(
    "before,key,after",
    [
        # The record and its own line ending are removed; surrounding blank
        # and comment lines survive byte for byte.
        (b"# c\n\na=1\n\nb=2\r\n\na=3\r", "a", b"# c\n\n\nb=2\r\n\n"),
        (b"\r\na=1\r\nb=2\r\n", "a", b"\r\nb=2\r\n"),
        (b"a=1\r\n\r\nb=2\n", "a", b"\r\nb=2\n"),
        (b"a=1\rb=2\r", "a", b"b=2\r"),
        # A key without an equals sign is a record too.
        (b"only\nrest=1\n", "only", b"rest=1\n"),
        # Repeated records are all removed, each with its own ending.
        (b"a=1\na=2\r\nb=3\n", "a", b"b=3\n"),
        # A quoted multiline value is removed as a single record.
        (b"m='line1\nline2'\nb=2\n", "m", b"b=2\n"),
    ],
)
def test_unset_key_preserves_bytes_and_line_endings(dotenv_path, before, key, after):
    dotenv_path.write_bytes(before)

    result = dotenv.unset_key(dotenv_path, key)

    assert result == (True, key)
    assert dotenv_path.read_bytes() == after


def test_set_key_creates_new_file_with_owner_only_mode(tmp_path):
    path = tmp_path / "new.env"

    result = dotenv.set_key(path, "a", "b")

    assert result == (True, "a", "b")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_bytes() == b"a='b'\n"


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o751, 0o600])
def test_set_and_unset_keep_existing_mode(dotenv_path, mode):
    dotenv_path.write_bytes(b"a=1\nb=2\n")
    dotenv_path.chmod(mode)

    dotenv.set_key(dotenv_path, "a", "x")
    assert stat.S_IMODE(dotenv_path.stat().st_mode) == mode

    dotenv.unset_key(dotenv_path, "b")
    assert stat.S_IMODE(dotenv_path.stat().st_mode) == mode


def test_edit_leaves_no_staging_files(dotenv_path):
    dotenv_path.write_bytes(b"a=1\n")
    directory = dotenv_path.parent

    dotenv.set_key(dotenv_path, "a", "x")
    dotenv.set_key(dotenv_path, "b", "y")
    dotenv.unset_key(dotenv_path, "a")

    assert [p.name for p in directory.iterdir()] == [dotenv_path.name]


def test_set_key_edit_conflict_raises_and_preserves_file(dotenv_path):
    from dotenv import main as dotenv_main

    dotenv_path.write_bytes(b"a=1\n")
    original_read = dotenv_main._read_edit_base

    def read_with_external_commit(path, encoding):
        result = original_read(path, encoding)
        if read_with_external_commit.calls == 1:  # the verification read
            path.write_bytes(b"a=external\n")
            return original_read(path, encoding)
        read_with_external_commit.calls += 1
        return result

    read_with_external_commit.calls = 0

    with mock.patch.object(dotenv_main, "_read_edit_base", read_with_external_commit):
        with pytest.raises(BlockingIOError, match="dotenv edit conflict"):
            dotenv.set_key(dotenv_path, "a", "x")

    assert dotenv_path.read_bytes() == b"a=external\n"
    assert [p.name for p in dotenv_path.parent.iterdir()] == [dotenv_path.name]


def test_unset_key_edit_conflict_raises_and_preserves_file(dotenv_path):
    from dotenv import main as dotenv_main

    dotenv_path.write_bytes(b"a=1\n")
    original_read = dotenv_main._read_edit_base

    def read_with_external_commit(path, encoding):
        result = original_read(path, encoding)
        if read_with_external_commit.calls == 1:
            path.write_bytes(b"a=external\n")
            return original_read(path, encoding)
        read_with_external_commit.calls += 1
        return result

    read_with_external_commit.calls = 0

    with mock.patch.object(dotenv_main, "_read_edit_base", read_with_external_commit):
        with pytest.raises(BlockingIOError, match="dotenv edit conflict"):
            dotenv.unset_key(dotenv_path, "a")

    assert dotenv_path.read_bytes() == b"a=external\n"


def test_failed_publication_keeps_original_file(dotenv_path):
    from dotenv import main as dotenv_main

    dotenv_path.write_bytes(b"a=1\n")
    before = dotenv_path.stat()

    with mock.patch.object(dotenv_main.os, "replace", side_effect=OSError("boom")):
        with pytest.raises(OSError, match="boom"):
            dotenv.set_key(dotenv_path, "a", "x")

    assert dotenv_path.read_bytes() == b"a=1\n"
    assert dotenv_path.stat().st_ino == before.st_ino
    assert [p.name for p in dotenv_path.parent.iterdir()] == [dotenv_path.name]


def test_concurrent_edits_are_serialized_without_lost_updates(dotenv_path):
    dotenv_path.write_bytes(b"base=1\n")
    errors = []

    def worker(index):
        try:
            for iteration in range(25):
                dotenv.set_key(dotenv_path, f"k{index}", str(iteration))
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    content = dotenv_path.read_bytes()
    assert content.startswith(b"base=1\n")
    for index in range(4):
        records = [
            line for line in content.splitlines() if line.startswith(f"k{index}=".encode())
        ]
        assert records == [f"k{index}='24'".encode()]
    assert [p.name for p in dotenv_path.parent.iterdir()] == [dotenv_path.name]


def prepare_file_hierarchy(path):
    """
    Create a temporary folder structure like the following:

        test_find_dotenv0/
        └── child1
            ├── child2
            │   └── child3
            │       └── child4
            └── .env

    Then try to automatically `find_dotenv` starting in `child4`
    """

    leaf = path / "child1" / "child2" / "child3" / "child4"
    leaf.mkdir(parents=True, exist_ok=True)
    return leaf


def test_find_dotenv_no_file_raise(tmp_path):
    leaf = prepare_file_hierarchy(tmp_path)
    os.chdir(leaf)

    with pytest.raises(IOError):
        dotenv.find_dotenv(raise_error_if_not_found=True, usecwd=True)


def test_find_dotenv_no_file_no_raise(tmp_path):
    leaf = prepare_file_hierarchy(tmp_path)
    os.chdir(leaf)

    result = dotenv.find_dotenv(usecwd=True)

    assert result == ""


def test_find_dotenv_found(tmp_path):
    leaf = prepare_file_hierarchy(tmp_path)
    os.chdir(leaf)
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_bytes(b"TEST=test\n")

    result = dotenv.find_dotenv(usecwd=True)

    assert result == str(dotenv_path)


@mock.patch.dict(os.environ, {}, clear=True)
def test_load_dotenv_existing_file(dotenv_path):
    dotenv_path.write_text("a=b")

    result = dotenv.load_dotenv(dotenv_path)

    assert result is True
    assert os.environ == {"a": "b"}


def test_load_dotenv_no_file_verbose():
    logger = logging.getLogger("dotenv.main")

    with mock.patch.object(logger, "info") as mock_info:
        result = dotenv.load_dotenv(".does_not_exist", verbose=True)

    assert result is False
    mock_info.assert_called_once_with(
        "python-dotenv could not find configuration file %s.", ".does_not_exist"
    )


@mock.patch.dict(os.environ, {"a": "c"}, clear=True)
def test_load_dotenv_existing_variable_no_override(dotenv_path):
    dotenv_path.write_text("a=b")

    result = dotenv.load_dotenv(dotenv_path, override=False)

    assert result is True
    assert os.environ == {"a": "c"}


@mock.patch.dict(os.environ, {"a": "c"}, clear=True)
def test_load_dotenv_existing_variable_override(dotenv_path):
    dotenv_path.write_text("a=b")

    result = dotenv.load_dotenv(dotenv_path, override=True)

    assert result is True
    assert os.environ == {"a": "b"}


@mock.patch.dict(os.environ, {"a": "c"}, clear=True)
def test_load_dotenv_redefine_var_used_in_file_no_override(dotenv_path):
    dotenv_path.write_text('a=b\nd="${a}"')

    result = dotenv.load_dotenv(dotenv_path)

    assert result is True
    assert os.environ == {"a": "c", "d": "c"}


@mock.patch.dict(os.environ, {"a": "c"}, clear=True)
def test_load_dotenv_redefine_var_used_in_file_with_override(dotenv_path):
    dotenv_path.write_text('a=b\nd="${a}"')

    result = dotenv.load_dotenv(dotenv_path, override=True)

    assert result is True
    assert os.environ == {"a": "b", "d": "b"}


@mock.patch.dict(os.environ, {}, clear=True)
def test_load_dotenv_string_io_utf_8():
    stream = io.StringIO("a=à")

    result = dotenv.load_dotenv(stream=stream)

    assert result is True
    assert os.environ == {"a": "à"}


@mock.patch.dict(os.environ, {}, clear=True)
def test_load_dotenv_file_stream(dotenv_path):
    dotenv_path.write_text("a=b")

    with dotenv_path.open() as f:
        result = dotenv.load_dotenv(stream=f)

    assert result is True
    assert os.environ == {"a": "b"}


def test_load_dotenv_in_current_dir(tmp_path):
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_bytes(b"a=b")
    code_path = tmp_path / "code.py"
    code_path.write_text(
        textwrap.dedent("""
        import dotenv
        import os

        dotenv.load_dotenv(verbose=True)
        print(os.environ['a'])
    """)
    )
    os.chdir(tmp_path)

    result = sh.Command(sys.executable)(code_path)

    assert result == "b\n"


def test_dotenv_values_file(dotenv_path):
    dotenv_path.write_text("a=b")

    result = dotenv.dotenv_values(dotenv_path)

    assert result == {"a": "b"}


@pytest.mark.parametrize(
    "env,string,interpolate,expected",
    [
        # Defined in environment, with and without interpolation
        ({"b": "c"}, "a=$b", False, {"a": "$b"}),
        ({"b": "c"}, "a=$b", True, {"a": "$b"}),
        ({"b": "c"}, "a=${b}", False, {"a": "${b}"}),
        ({"b": "c"}, "a=${b}", True, {"a": "c"}),
        ({"b": "c"}, "a=${b:-d}", False, {"a": "${b:-d}"}),
        ({"b": "c"}, "a=${b:-d}", True, {"a": "c"}),
        # Defined in file
        ({}, "b=c\na=${b}", True, {"a": "c", "b": "c"}),
        # Undefined
        ({}, "a=${b}", True, {"a": ""}),
        ({}, "a=${b:-d}", True, {"a": "d"}),
        # With quotes
        ({"b": "c"}, 'a="${b}"', True, {"a": "c"}),
        ({"b": "c"}, "a='${b}'", True, {"a": "c"}),
        # With surrounding text
        ({"b": "c"}, "a=x${b}y", True, {"a": "xcy"}),
        # Self-referential
        ({"a": "b"}, "a=${a}", True, {"a": "b"}),
        ({}, "a=${a}", True, {"a": ""}),
        ({"a": "b"}, "a=${a:-c}", True, {"a": "b"}),
        ({}, "a=${a:-c}", True, {"a": "c"}),
        # Reused
        ({"b": "c"}, "a=${b}${b}", True, {"a": "cc"}),
        # Re-defined and used in file
        ({"b": "c"}, "b=d\na=${b}", True, {"a": "d", "b": "d"}),
        ({}, "a=b\na=c\nd=${a}", True, {"a": "c", "d": "c"}),
        ({}, "a=b\nc=${a}\nd=e\nc=${d}", True, {"a": "b", "c": "e", "d": "e"}),
    ],
)
def test_dotenv_values_string_io(env, string, interpolate, expected):
    with mock.patch.dict(os.environ, env, clear=True):
        stream = io.StringIO(string)
        stream.seek(0)

        result = dotenv.dotenv_values(stream=stream, interpolate=interpolate)

        assert result == expected


def test_dotenv_values_file_stream(dotenv_path):
    dotenv_path.write_text("a=b")

    with dotenv_path.open() as f:
        result = dotenv.dotenv_values(stream=f)

    assert result == {"a": "b"}


def test_dotenv_values_without_secret_keys_is_unchanged(dotenv_path):
    dotenv_path.write_text("TOKEN=secret\nPUBLIC=ok")

    result = dotenv.dotenv_values(dotenv_path)

    assert result == {"TOKEN": "secret", "PUBLIC": "ok"}


def test_dotenv_values_filters_secret_key(dotenv_path):
    dotenv_path.write_text("TOKEN=secret\nPUBLIC=ok")

    result = dotenv.dotenv_values(dotenv_path, secret_keys=("TOKEN",))

    assert result == {"PUBLIC": "ok"}


def test_dotenv_values_secret_keys_are_case_sensitive(dotenv_path):
    dotenv_path.write_text("TOKEN=secret\ntoken=other\nPUBLIC=ok")

    result = dotenv.dotenv_values(dotenv_path, secret_keys=("TOKEN",))

    assert result == {"token": "other", "PUBLIC": "ok"}


@pytest.mark.parametrize("secret_keys", [("",), ("OK", "")])
def test_dotenv_values_empty_secret_key_raises(secret_keys):
    with pytest.raises(ValueError):
        dotenv.dotenv_values(stream=io.StringIO("a=b"), secret_keys=secret_keys)


def test_dotenv_values_stream_supports_secret_keys():
    stream = io.StringIO("TOKEN=secret\nDERIVED=p-${TOKEN}\nPUBLIC=ok")

    result = dotenv.dotenv_values(stream=stream, secret_keys=("TOKEN",))

    assert result == {"PUBLIC": "ok"}


def test_dotenv_values_filters_values_derived_from_secrets():
    with mock.patch.dict(os.environ, {}, clear=True):
        stream = io.StringIO(
            "TOKEN=secret\n"
            "DIRECT=${TOKEN}\n"
            "TRANSITIVE=${DIRECT}\n"
            "LITERAL=${MISSING:-default}\n"
            "PLAIN=ok\n"
        )

        result = dotenv.dotenv_values(stream=stream, secret_keys=("TOKEN",))

    assert result == {"LITERAL": "default", "PLAIN": "ok"}


def test_dotenv_values_secret_in_snapshot_protects_references():
    with mock.patch.dict(os.environ, {"TOKEN": "from-env"}, clear=True):
        stream = io.StringIO("DERIVED=${TOKEN}\nPLAIN=ok")

        result = dotenv.dotenv_values(stream=stream, secret_keys=("TOKEN",))

    assert result == {"PLAIN": "ok"}


def test_dotenv_values_missing_secret_uses_literal_default():
    with mock.patch.dict(os.environ, {}, clear=True):
        stream = io.StringIO("A=${TOKEN:-fallback}\nB=${TOKEN}")

        result = dotenv.dotenv_values(stream=stream, secret_keys=("TOKEN",))

    assert result == {"A": "fallback", "B": ""}


def test_dotenv_values_no_equals_assignment_occupies_name():
    with mock.patch.dict(os.environ, {}, clear=True):
        stream = io.StringIO("TOKEN\nA=${TOKEN}\nB=${TOKEN:-ignored}\nC=ok")

        result = dotenv.dotenv_values(stream=stream, secret_keys=("TOKEN",))

    assert result == {"C": "ok"}


def test_dotenv_values_empty_secret_value_still_protects():
    with mock.patch.dict(os.environ, {"TOKEN": ""}, clear=True):
        stream = io.StringIO("A=${TOKEN}\nB=ok")

        result = dotenv.dotenv_values(stream=stream, secret_keys=("TOKEN",))

    assert result == {"B": "ok"}


def test_dotenv_values_redefinition_only_affects_later_references():
    with mock.patch.dict(os.environ, {}, clear=True):
        stream = io.StringIO(
            "BEFORE=${TOKEN}\n"
            "TOKEN=secret\n"
            "AFTER=${TOKEN}\n"
            "TOKEN=clean\n"
            "REUSED=${TOKEN}\n"
        )

        result = dotenv.dotenv_values(stream=stream, secret_keys=("TOKEN",))

    # BEFORE was expanded before TOKEN existed, so it stays public with an
    # empty value; AFTER and REUSED read the secret name and are filtered.
    assert result == {"BEFORE": ""}


def test_dotenv_values_safe_reassignment_clears_protection():
    with mock.patch.dict(os.environ, {}, clear=True):
        stream = io.StringIO("TOKEN=secret\nA=${TOKEN}\nA=safe\nB=${A}")

        result = dotenv.dotenv_values(stream=stream, secret_keys=("TOKEN",))

    assert result == {"A": "safe", "B": "safe"}


def test_dotenv_values_interpolate_false_still_filters_names():
    with mock.patch.dict(os.environ, {"TOKEN": "x"}, clear=True):
        stream = io.StringIO("TOKEN=abc\nA=${TOKEN}\nB=keep")

        result = dotenv.dotenv_values(
            stream=stream,
            interpolate=False,
            secret_keys=("TOKEN",),
        )

    assert result == {"A": "${TOKEN}", "B": "keep"}


def test_dotenv_values_snapshot_taken_before_reading_stream():
    from dotenv import main as dotenv_main

    with mock.patch.dict(os.environ, {"X": "snapshot"}, clear=True):
        original_parse_stream = dotenv_main.parse_stream

        def mutate_environment_while_reading(stream):
            # The snapshot must already exist by the time the stream is read.
            os.environ["X"] = "mutated"
            return original_parse_stream(stream)

        with mock.patch.object(
            dotenv_main, "parse_stream", mutate_environment_while_reading
        ):
            result = dotenv.dotenv_values(
                stream=io.StringIO("A=${X}\n"),
                secret_keys=("OTHER",),
            )

    assert result == {"A": "snapshot"}


def test_dotenv_values_accepts_iterable_of_secret_keys():
    stream = io.StringIO("S1=a\nS2=b\nY=z")

    result = dotenv.dotenv_values(stream=stream, secret_keys=iter(("S1", "S2")))

    assert result == {"Y": "z"}


def test_command_env_removes_secret_and_protected_entries():
    from dotenv.main import DotEnv

    with mock.patch.dict(os.environ, {"TOKEN": "proctok"}, clear=True):
        dotenv = DotEnv(
            None,
            stream=io.StringIO(
                "TOKEN=filetok\nDERIVED=${TOKEN}\nPUBLIC=ok\nNOEQ\n"
            ),
            override=True,
            secret_keys=("TOKEN",),
        )

        env = dotenv.command_env()

    assert env == {"PUBLIC": "ok"}
    assert "TOKEN" not in env
    assert "DERIVED" not in env
    assert "NOEQ" not in env


def test_command_env_secret_only_in_snapshot_is_removed():
    from dotenv.main import DotEnv

    with mock.patch.dict(os.environ, {"TOKEN": "proctok", "PUBLIC": "p"}, clear=True):
        dotenv = DotEnv(
            None,
            stream=io.StringIO("PUBLIC=file\n"),
            override=True,
            secret_keys=("TOKEN",),
        )

        env = dotenv.command_env()

    assert "TOKEN" not in env
    assert env["PUBLIC"] == "file"


def test_command_env_no_override_keeps_snapshot_for_non_secrets():
    from dotenv.main import DotEnv

    with mock.patch.dict(os.environ, {"TOKEN": "t", "PUBLIC": "proc"}, clear=True):
        dotenv = DotEnv(
            None,
            stream=io.StringIO("PUBLIC=file\n"),
            override=False,
            secret_keys=("TOKEN",),
        )

        env = dotenv.command_env()

    assert env == {"PUBLIC": "proc"}
    assert "TOKEN" not in env


def test_command_env_does_not_mutate_process_environment():
    from dotenv.main import DotEnv

    with mock.patch.dict(os.environ, {"TOKEN": "t", "PUBLIC": "p"}, clear=True):
        before = dict(os.environ)
        dotenv = DotEnv(
            None,
            stream=io.StringIO("TOKEN=f\nEXTRA=x\n"),
            secret_keys=("TOKEN",),
        )

        dotenv.command_env()

        assert dict(os.environ) == before
