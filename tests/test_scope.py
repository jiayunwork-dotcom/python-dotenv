import io
import os
import threading
import time
from unittest import mock

import pytest

import dotenv
from dotenv.main import _close_named_scope, _open_named_scope


def test_scope_sets_and_closes_values(tmp_path):
    path = tmp_path / ".env"
    path.write_text("A=file\nB=${A}-b\n")

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        handle = dotenv.dotenv_scope(path, override=True)

        assert os.environ == {"A": "file", "B": "file-b"}

        handle.close()

        assert os.environ == {"A": "base"}


def test_scope_close_is_idempotent(dotenv_path):
    dotenv_path.write_text("A=file\n")

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        handle = dotenv.dotenv_scope(dotenv_path, override=True)

        handle.close()
        handle.close()

        assert os.environ == {"A": "base"}


def test_scope_skips_visible_keys_without_override(dotenv_path):
    dotenv_path.write_text("A=file\nB=new\n")

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        handle = dotenv.dotenv_scope(dotenv_path)

        assert os.environ == {"A": "base", "B": "new"}

        # A was skipped on open and must not be backfilled later either.
        del os.environ["A"]
        handle.close()

        # B was injected by the scope, so closing removes it; A was never
        # injected and is not restored.
        assert os.environ == {}


def test_scope_override_takes_file_value(dotenv_path):
    dotenv_path.write_text("A=file\n")

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        handle = dotenv.dotenv_scope(dotenv_path, override=True)

        assert os.environ == {"A": "file"}

        handle.close()

        assert os.environ == {"A": "base"}


def test_scope_expansion_uses_underlying_environment_only(tmp_path):
    inner = tmp_path / ".env"
    inner.write_text("C=${A}-${B}\n")

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        outer = dotenv.dotenv_scope(stream=io.StringIO("B=outer\nA=outer\n"))
        handle = dotenv.dotenv_scope(inner, override=True)

        # B is supplied by the open scope but is not part of the underlying
        # environment, so it must not take part in expansion.
        assert os.environ["C"] == "base-"

        handle.close()
        outer.close()


def test_scope_stream_and_default_search(tmp_path):
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text("A=found\n")
    os.chdir(tmp_path)

    with mock.patch.dict(os.environ, {}, clear=True):
        from_stream = dotenv.dotenv_scope(stream=io.StringIO("S=1\n"))
        assert os.environ["S"] == "1"
        from_stream.close()

        # With neither a path nor a stream the default search is used, just
        # like load_dotenv.
        with mock.patch(
            "dotenv.main.find_dotenv", return_value=str(dotenv_file)
        ) as search:
            found = dotenv.dotenv_scope(override=True)

        search.assert_called_once_with()
        assert os.environ["A"] == "found"
        found.close()

        assert os.environ == {}


def test_scope_missing_source_raises_oserror(tmp_path):
    missing = tmp_path / "missing.env"

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        with pytest.raises(OSError):
            dotenv.dotenv_scope(missing)

        assert os.environ == {"A": "base"}


def test_scope_unreadable_source_raises_oserror(dotenv_path):
    dotenv_path.chmod(0o000)

    with pytest.raises(OSError):
        dotenv.dotenv_scope(dotenv_path)

    dotenv_path.chmod(0o600)


def test_scope_invalid_entry_raises_valueerror_without_writes(dotenv_path):
    dotenv_path.write_text("A=ok\nB=x\x00y\n")

    with mock.patch.dict(os.environ, {}, clear=True):
        with pytest.raises(ValueError):
            dotenv.dotenv_scope(dotenv_path, override=True)

        assert os.environ == {}


def test_nested_scopes_lowest_first(tmp_path):
    one = tmp_path / "one.env"
    one.write_text("A=one\nC=one\n")
    two = tmp_path / "two.env"
    two.write_text("A=two\n")

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        lower = _open_named_scope("lower", one, None, True)
        upper = _open_named_scope("upper", two, None, True)

        assert (os.environ["A"], os.environ["C"]) == ("two", "one")

        # Closing the lower layer leaves the upper value visible.
        _close_named_scope("lower")

        assert os.environ["A"] == "two"
        assert "C" not in os.environ

        _close_named_scope("upper")

        assert os.environ == {"A": "base"}

        lower.close()
        upper.close()


def test_nested_scopes_highest_first(tmp_path):
    one = tmp_path / "one.env"
    one.write_text("A=one\n")
    two = tmp_path / "two.env"
    two.write_text("A=two\n")

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        lower = _open_named_scope("lower", one, None, True)
        upper = _open_named_scope("upper", two, None, True)

        upper.close()

        assert os.environ["A"] == "one"

        lower.close()

        assert os.environ["A"] == "base"


def test_named_scope_errors():
    with mock.patch.dict(os.environ, {}, clear=True):
        with pytest.raises(ValueError):
            _open_named_scope("", None, io.StringIO("A=1\n"), False)

        handle = _open_named_scope("dev", None, io.StringIO("A=1\n"), False)

        with pytest.raises(ValueError):
            _open_named_scope("dev", None, io.StringIO("B=2\n"), False)

        # The failed attempt left the environment untouched.
        assert os.environ == {"A": "1"}

        _close_named_scope("dev")

        with pytest.raises(ValueError):
            _close_named_scope("dev")

        assert os.environ == {}
        handle.close()


def test_load_dotenv_is_permanent_under_scope(tmp_path):
    scope_file = tmp_path / "scope.env"
    scope_file.write_text("A=temp\n")

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        handle = dotenv.dotenv_scope(scope_file, override=True)
        assert os.environ["A"] == "temp"

        dotenv.load_dotenv(stream=io.StringIO("A=perm\nE=extra\n"), override=True)

        # The temporary value stays on top while the scope is open.
        assert os.environ["A"] == "temp"
        assert os.environ["E"] == "extra"

        handle.close()

        assert os.environ["A"] == "perm"
        assert os.environ["E"] == "extra"


def test_load_dotenv_without_override_uses_underlying_environment(dotenv_path):
    dotenv_path.write_text("A=perm\nD=d\n")

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        handle = dotenv.dotenv_scope(stream=io.StringIO("A=temp\n"), override=True)
        dotenv.load_dotenv(dotenv_path)

        assert os.environ["A"] == "temp"
        assert os.environ["D"] == "d"

        handle.close()

        # A was already in the underlying environment, so the permanent load
        # skipped it rather than replacing it.
        assert os.environ["A"] == "base"


def test_load_dotenv_expansion_ignores_scope_values(tmp_path):
    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        handle = dotenv.dotenv_scope(stream=io.StringIO("B=scoped\n"))

        dotenv.load_dotenv(stream=io.StringIO("C=${B}\nD=${A}\n"), override=True)

        assert os.environ["C"] == ""
        assert os.environ["D"] == "base"

        handle.close()


def test_external_change_invalidates_temporary_writes():
    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        lower = dotenv.dotenv_scope(stream=io.StringIO("A=one\n"), override=True)
        upper = dotenv.dotenv_scope(stream=io.StringIO("A=two\n"), override=True)

        lower.close()
        os.environ["A"] = "manual"

        # The external change becomes the new underlying state and the
        # remaining temporary write for A is discarded.
        upper.close()

        assert os.environ["A"] == "manual"


def test_external_change_during_close_is_kept(dotenv_path):
    dotenv_path.write_text("A=temp\nB=temp\n")

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        handle = dotenv.dotenv_scope(dotenv_path, override=True)

        del os.environ["A"]
        os.environ["B"] = "manual"

        handle.close()

        assert "A" not in os.environ
        assert os.environ["B"] == "manual"


def test_scope_close_only_removes_its_own_keys(tmp_path):
    scope_file = tmp_path / "scope.env"
    scope_file.write_text("A=temp\n")

    with mock.patch.dict(os.environ, {"A": "base", "OTHER": "keep"}, clear=True):
        handle = dotenv.dotenv_scope(scope_file, override=True)
        os.environ["EXTRA"] = "manual"

        handle.close()

        assert os.environ == {"A": "base", "OTHER": "keep", "EXTRA": "manual"}


def test_slow_stream_does_not_block_closing_another_scope():
    started = threading.Event()
    release = threading.Event()

    class SlowStream(io.StringIO):
        def read(self, *args):
            started.set()
            release.wait(5)
            return "B=slow\n"

    with mock.patch.dict(os.environ, {"A": "base"}, clear=True):
        existing = dotenv.dotenv_scope(stream=io.StringIO("A=one\n"), override=True)

        opened = {}

        def open_slow():
            opened["handle"] = dotenv.dotenv_scope(stream=SlowStream())

        thread = threading.Thread(target=open_slow)
        thread.start()
        assert started.wait(5)

        begin = time.monotonic()
        existing.close()
        elapsed = time.monotonic() - begin

        assert elapsed < 2
        assert os.environ["A"] == "base"

        release.set()
        thread.join(5)

        assert os.environ["B"] == "slow"
        opened["handle"].close()


def test_concurrent_scopes_leave_no_residue():
    with mock.patch.dict(os.environ, {}, clear=True):
        def worker(index):
            for attempt in range(20):
                handle = dotenv.dotenv_scope(
                    stream=io.StringIO(f"K{index}_{attempt}=v\n"),
                    override=True,
                )
                handle.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)

        assert os.environ == {}
