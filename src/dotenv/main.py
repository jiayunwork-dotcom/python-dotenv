import io
import logging
import os
import re
import sys
import tempfile
import threading
from collections import OrderedDict
from contextlib import contextmanager
from typing import (IO, Callable, Dict, FrozenSet, Iterable, Iterator, List,
                    Mapping, Optional, Set, Tuple, Union)

from .parser import Binding, parse_stream
from .variables import Literal, Variable, parse_variables

# A type alias for a string path to be used for the paths in this file.
# These paths may flow to `open()`; on platforms without `fcntl` a
# `threading.Lock` takes over the serialization of edits.
StrPath = Union[str, "os.PathLike[str]"]

# Matches the line ending of a record, if it has one. A single file may mix
# LF, CRLF and CR endings and each record keeps its own.
_LINE_ENDING = re.compile(r"(?:\r\n|\n|\r)$")

try:
    import fcntl  # type: ignore[import-not-found]
except ImportError:
    fcntl = None  # type: ignore[assignment]

# Fallback lock for platforms without fcntl: it serializes edits within the
# process, which is the best effort available without an OS-level lock.
_edit_lock_fallback = threading.Lock()

logger = logging.getLogger(__name__)


def with_warn_for_invalid_lines(mappings: Iterator[Binding]) -> Iterator[Binding]:
    for mapping in mappings:
        if mapping.error:
            logger.warning(
                "python-dotenv could not parse statement starting at line %s",
                mapping.original.line,
            )
        yield mapping


class DotEnv:
    def __init__(
        self,
        dotenv_path: Optional[StrPath],
        stream: Optional[IO[str]] = None,
        verbose: bool = False,
        encoding: Optional[str] = None,
        interpolate: bool = True,
        override: bool = True,
        secret_keys: Iterable[str] = (),
    ) -> None:
        secret_keys = tuple(secret_keys)
        if any(not isinstance(name, str) or name == "" for name in secret_keys):
            raise ValueError("Secret key names must be non-empty strings.")

        self.dotenv_path: Optional[StrPath] = dotenv_path
        self.stream: Optional[IO[str]] = stream
        self._dict: Optional[Dict[str, Optional[str]]] = None
        self._resolved: Optional["OrderedDict[str, Optional[str]]"] = None
        self._env_snapshot: Optional[Dict[str, str]] = None
        self._protected_names: Optional[FrozenSet[str]] = None
        self.verbose: bool = verbose
        self.encoding: Optional[str] = encoding
        self.interpolate: bool = interpolate
        self.override: bool = override
        self.secret_keys: Tuple[str, ...] = secret_keys

    @contextmanager
    def _get_stream(self) -> Iterator[IO[str]]:
        if self.dotenv_path and os.path.isfile(self.dotenv_path):
            with open(self.dotenv_path, encoding=self.encoding) as stream:
                yield stream
        elif self.stream is not None:
            yield self.stream
        else:
            if self.verbose:
                logger.info(
                    "python-dotenv could not find configuration file %s.",
                    self.dotenv_path or ".env",
                )
            yield io.StringIO("")

    def dict(self) -> Dict[str, Optional[str]]:
        """Return dotenv as dict, with secret keys and values derived from
        them filtered out when ``secret_keys`` is set."""
        if self._dict is not None:
            return self._dict

        resolved = self.resolved_dict()

        if self.secret_keys:
            self._dict = OrderedDict(
                (name, value)
                for name, value in resolved.items()
                if name not in self.protected_names
            )
        else:
            self._dict = resolved

        return self._dict

    def resolved_dict(self) -> "OrderedDict[str, Optional[str]]":
        """Return the fully resolved dotenv values without any filtering."""
        if self._resolved is not None:
            return self._resolved

        # Snapshot the process environment before reading the file or stream.
        self._env_snapshot = dict(os.environ)
        raw_values = list(self.parse())

        if self.interpolate:
            if self.secret_keys:
                resolved, protected = resolve_variables_with_secrets(
                    raw_values,
                    secret_keys=self.secret_keys,
                    env_snapshot=self._env_snapshot,
                )
            else:
                resolved = OrderedDict(
                    resolve_variables(raw_values, override=self.override)
                )
                protected = frozenset()
        else:
            resolved = OrderedDict(raw_values)
            protected = frozenset(
                name for name, _ in raw_values if name in self.secret_keys
            )

        self._resolved = resolved
        self._protected_names = frozenset(protected)
        return self._resolved

    @property
    def env_snapshot(self) -> Dict[str, str]:
        """Process environment snapshot taken before the file or stream was read."""
        if self._env_snapshot is None:
            # Keep the snapshot consistent even if the property is accessed
            # before the values have been resolved.
            self._env_snapshot = dict(os.environ)
        return self._env_snapshot

    @property
    def protected_names(self) -> FrozenSet[str]:
        """Names of the entries that must be filtered out of public results."""
        if self._protected_names is None:
            self.resolved_dict()
        assert self._protected_names is not None
        return self._protected_names

    def command_env(self) -> Dict[str, str]:
        """Build the environment handed to a command.

        The same environment snapshot and fully resolved values are used, with
        each key resolved according to ``override``. Entries without an equals
        sign do not participate, and secret keys and values derived from them
        are removed on both the file and the snapshot side, so a removed key
        cannot be backfilled from the environment.
        """
        resolved = self.resolved_dict()
        cmd_env = dict(self.env_snapshot)
        # Every secret key is removed from the snapshot side too, so a key
        # absent from the file still cannot reach the command, and a removed
        # key cannot be backfilled from the environment.
        banned_names = self.protected_names.union(self.secret_keys)
        for name in banned_names:
            cmd_env.pop(name, None)
        for name, value in resolved.items():
            if value is None:
                # Entries without an equals sign do not participate in the merge.
                continue
            if name in banned_names:
                continue
            if not self.override and name in self.env_snapshot:
                continue
            cmd_env[name] = value
        return cmd_env

    def parse(self) -> Iterator[Tuple[str, Optional[str]]]:
        with self._get_stream() as stream:
            for mapping in with_warn_for_invalid_lines(parse_stream(stream)):
                if mapping.key is not None:
                    yield mapping.key, mapping.value

    def set_as_environment_variables(self) -> bool:
        """
        Load the current dotenv as system environment variable.
        """
        if not self.dict():
            return False

        for k, v in self.dict().items():
            if k in os.environ and not self.override:
                continue
            if v is not None:
                os.environ[k] = v

        return True

    def get(self, key: str) -> Optional[str]:
        """ """
        data = self.dict()

        if key in data:
            return data[key]

        if self.verbose:
            logger.warning("Key %s not found in %s.", key, self.dotenv_path)

        return None


def get_key(
    dotenv_path: StrPath,
    key_to_get: str,
    encoding: Optional[str] = "utf-8",
) -> Optional[str]:
    """
    Get the value of a given key from the given .env.

    Returns `None` if the key isn't found or doesn't have a value.
    """
    return DotEnv(dotenv_path, verbose=True, encoding=encoding).get(key_to_get)


@contextmanager
def _edit_lock(path: StrPath) -> Iterator[None]:
    """Serialize edits of ``path`` across processes and threads.

    The lock is taken on the containing directory rather than on the file
    itself: the file is replaced atomically during a successful edit, which
    would release a lock held on the old inode. No lock files are left
    behind. On platforms without ``fcntl`` a process-wide lock is used.
    """
    if fcntl is not None:
        directory = os.path.dirname(os.path.abspath(os.fspath(path)))
        lock_fd = os.open(directory, os.O_RDONLY)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
    else:
        with _edit_lock_fallback:
            yield


def _read_edit_base(path: StrPath, encoding: Optional[str]) -> Optional[bytes]:
    """Read the bytes an edit is based on, or ``None`` if the file is absent."""
    try:
        with open(path, "rb") as source:
            return source.read()
    except FileNotFoundError:
        return None


# A standalone blank line contains only whitespace before its line ending
# (or before EOF). Blank lines preceding a record belong to no record and are
# emitted as their own, byte-identical chunks. The non-greedy match stops at
# the first non-whitespace character of the record itself.
_BLANK_RUN = re.compile(r"\s*?(?=\S|$)")


def _record_chunks(content: str) -> Iterator[Tuple[bool, str, Optional[str]]]:
    """Split ``content`` into ``(is_record, text, key)`` pieces.

    Pieces with ``is_record`` False are standalone blank lines, standalone
    comments and invalid lines, copied straight from the input so mixed LF,
    CRLF and CR endings survive an edit byte for byte. Standalone blank
    lines preceding a record belong to no record and are emitted separately
    instead of staying attached to it.

    The parser supplies each binding's exact character span, even across
    quoted multiline values and mixed line endings; every emitted piece is
    sliced verbatim from the raw content using those spans.
    """
    cursor = 0

    for binding in with_warn_for_invalid_lines(parse_stream(io.StringIO(content))):
        start, end = binding.original.span

        # The parser folds standalone blank lines into the next binding's
        # span. Emit any gap first, then split the leading blank run out of
        # the binding itself so it never counts as part of the record.
        if start > cursor:
            yield False, content[cursor:start], None
            cursor = start

        if binding.key is None:
            yield False, content[cursor:end], None
            cursor = end
            continue

        relative = content[start:end]
        blank_match = _BLANK_RUN.match(relative)
        assert blank_match is not None
        blank_end = start + blank_match.end()
        if blank_end > cursor:
            yield False, content[cursor:blank_end], None
            cursor = blank_end

        yield True, content[cursor:end], binding.key
        cursor = end

    if cursor < len(content):
        yield False, content[cursor:], None


def _line_ending(text: str) -> str:
    match = _LINE_ENDING.search(text)
    return match.group(0) if match is not None else ""


# A transform receives the decoded current content and returns the new
# content together with a flag telling whether anything changed.
EditTransform = Callable[[str], Tuple[str, bool]]


def _edit_dotenv(
    path: StrPath,
    encoding: Optional[str],
    transform: "EditTransform",
) -> Optional[bytes]:
    """Apply ``transform`` to ``path`` and publish the result atomically.

    Returns the new bytes when the edit changed the file, and ``None`` when
    the transform decided not to edit anything (a missing key on ``unset``).
    Raises ``BlockingIOError`` if the file changed between the read and the
    publication; the file on disk is then left untouched.
    """
    with _edit_lock(path):
        text_encoding = encoding or "utf-8"
        base_bytes = _read_edit_base(path, encoding)
        base_text = (
            base_bytes.decode(text_encoding) if base_bytes is not None else ""
        )
        output, changed = transform(base_text)

        if not changed:
            return None

        if _read_edit_base(path, encoding) != base_bytes:
            # Another writer (not going through this lock) committed in the
            # meantime: publishing would clobber their change with a stale
            # copy. Refuse the edit instead.
            raise BlockingIOError("dotenv edit conflict")

        directory = os.path.dirname(os.path.abspath(os.fspath(path)))
        existed = base_bytes is not None
        old_mode = os.stat(path).st_mode if existed else None

        # mkstemp creates the staging file with 0600, so the staged content
        # is readable and writable by the owner only while it exists.
        tmp_fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=".dotenv-")
        staging_name: Optional[str] = tmp_name
        try:
            try:
                output_bytes = output.encode(text_encoding)
                with os.fdopen(tmp_fd, "wb") as dest:
                    dest.write(output_bytes)
                    dest.flush()
                    os.fsync(dest.fileno())

                if existed:
                    # Keep the original read, write and execute bits.
                    os.chmod(tmp_name, old_mode)  # type: ignore[arg-type]
                os.replace(tmp_name, path)
                staging_name = None
                try:
                    dir_fd = os.open(directory, os.O_RDONLY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                except OSError:
                    # The rename itself is durable enough; fsync of the
                    # directory is only a best-effort durability hint.
                    pass
            except BaseException:
                # Publication failed: keep the pre-edit file and drop the
                # unpublished staging content.
                if staging_name is not None:
                    os.unlink(staging_name)
                raise
        finally:
            if staging_name is not None and os.path.exists(staging_name):
                os.unlink(staging_name)

        return output_bytes


def _set_transform(
    key_to_set: str,
    line_out: str,
) -> EditTransform:
    def transform(content: str) -> Tuple[str, bool]:
        output = io.StringIO()
        replaced = False

        for is_record, text, key in _record_chunks(content):
            if is_record and key == key_to_set:
                output.write(line_out)
                output.write(_line_ending(text) or "\n")
                replaced = True
            else:
                output.write(text)

        if not replaced:
            # Append a new record; make sure it starts on its own line.
            if content and not content.endswith(("\n", "\r")):
                output.write("\n")
            output.write(line_out)
            output.write("\n")

        return output.getvalue(), True

    return transform


def _unset_transform(key_to_unset: str) -> EditTransform:
    def transform(content: str) -> Tuple[str, bool]:
        output = io.StringIO()
        removed = False

        for is_record, text, key in _record_chunks(content):
            if is_record and key == key_to_unset:
                # The record is dropped together with its own line ending.
                removed = True
            else:
                output.write(text)

        return output.getvalue(), removed

    return transform


def set_key(
    dotenv_path: StrPath,
    key_to_set: str,
    value_to_set: str,
    quote_mode: str = "always",
    export: bool = False,
    encoding: Optional[str] = "utf-8",
) -> Tuple[Optional[bool], str, str]:
    """
    Add or update a key/value in the given .env file.

    Every existing record named ``key_to_set`` is replaced in place; each
    replacement keeps that record's own line ending (LF, CRLF or CR), and a
    missing ending gets an LF. If the key is absent, a new record is
    appended, preceded by an LF when the file does not end with a line
    ending. Standalone blank lines, standalone comments and untouched
    records are left byte for byte unchanged, including their line endings.

    The file is edited atomically: readers only ever see the old or the new
    version. Existing files keep their read, write and execute permission
    bits; a newly created file uses mode 0600. If the file changed between
    the read and the publication, ``BlockingIOError`` is raised and the file
    is left untouched.
    """
    if quote_mode not in ("always", "auto", "never"):
        raise ValueError(f"Unknown quote_mode: {quote_mode}")

    quote = quote_mode == "always" or (
        quote_mode == "auto" and not value_to_set.isalnum()
    )

    if quote:
        value_out = "'{}'".format(value_to_set.replace("'", "\\'"))
    else:
        value_out = value_to_set
    if export:
        line_out = f"export {key_to_set}={value_out}"
    else:
        line_out = f"{key_to_set}={value_out}"

    _edit_dotenv(dotenv_path, encoding=encoding,
                 transform=_set_transform(key_to_set, line_out))

    return True, key_to_set, value_to_set


def unset_key(
    dotenv_path: StrPath,
    key_to_unset: str,
    quote_mode: str = "always",
    encoding: Optional[str] = "utf-8",
) -> Tuple[Optional[bool], str]:
    """
    Remove every record named ``key_to_unset`` from the given .env file.

    Each removed record is dropped together with its own line ending; the
    standalone blank lines preceding it are preserved. Standalone comments,
    standalone blank lines and untouched records stay byte for byte
    unchanged.

    Returns ``(None, key)`` without creating or modifying the file when the
    path does not exist or holds no record with that name. Successful edits
    are atomic and preserve the file's permission bits; a conflicting edit
    raises ``BlockingIOError`` and leaves the file untouched.
    """
    if not os.path.exists(dotenv_path):
        logger.warning("Can't delete from %s - it doesn't exist.", dotenv_path)
        return None, key_to_unset

    result = _edit_dotenv(dotenv_path, encoding=encoding,
                          transform=_unset_transform(key_to_unset))

    if result is None:
        logger.warning(
            "Key %s not removed from %s - key doesn't exist.",
            key_to_unset, dotenv_path,
        )
        return None, key_to_unset

    return True, key_to_unset


def resolve_variables(
    values: Iterable[Tuple[str, Optional[str]]],
    override: bool,
) -> Mapping[str, Optional[str]]:
    new_values: Dict[str, Optional[str]] = {}

    for name, value in values:
        if value is None:
            result = None
        else:
            atoms = parse_variables(value)
            env: Dict[str, Optional[str]] = {}
            if override:
                env.update(os.environ)  # type: ignore
                env.update(new_values)
            else:
                env.update(new_values)
                env.update(os.environ)  # type: ignore
            result = "".join(atom.resolve(env) for atom in atoms)

        new_values[name] = result

    return new_values


def resolve_variables_with_secrets(
    values: Iterable[Tuple[str, Optional[str]]],
    secret_keys: Tuple[str, ...],
    env_snapshot: Mapping[str, str],
) -> Tuple["OrderedDict[str, Optional[str]]", FrozenSet[str]]:
    """Resolve variables while tracking which values are derived from secrets.

    A reference first looks up the last assignment seen so far in the file and
    then the process environment snapshot. A value is protected when it reads
    the string associated with a secret name (an empty string counts) or the
    already protected expansion of another entry. Reassigning a name only
    affects references that come afterwards.
    """
    secret_set = frozenset(secret_keys)
    new_values: "OrderedDict[str, Optional[str]]" = OrderedDict()
    protected: Set[str] = set()

    for name, value in values:
        if value is None:
            # An assignment without an equals sign still occupies the name;
            # referencing it yields an empty string.
            result: Optional[str] = None
            is_protected = name in secret_set
        else:
            parts: List[str] = []
            is_protected = name in secret_set
            for atom in parse_variables(value):
                if isinstance(atom, Literal):
                    parts.append(atom.value)
                    continue

                assert isinstance(atom, Variable)
                if atom.name in new_values:
                    # The last assignment in the file wins over the snapshot.
                    resolved = new_values[atom.name]
                    parts.append(resolved if resolved is not None else "")
                    if atom.name in secret_set or atom.name in protected:
                        is_protected = True
                elif atom.name in env_snapshot:
                    parts.append(env_snapshot[atom.name])
                    if atom.name in secret_set:
                        is_protected = True
                else:
                    # Neither the file nor the snapshot defines the name:
                    # use the literal default, or an empty string.
                    parts.append(
                        atom.default if atom.default is not None else ""
                    )
            result = "".join(parts)

        new_values[name] = result
        if is_protected:
            protected.add(name)
        else:
            protected.discard(name)

    return new_values, frozenset(protected)


def _walk_to_root(path: str) -> Iterator[str]:
    """
    Yield directories starting from the given directory up to the root
    """
    if not os.path.exists(path):
        raise IOError("Starting path not found")

    if os.path.isfile(path):
        path = os.path.dirname(path)

    last_dir = None
    current_dir = os.path.abspath(path)
    while last_dir != current_dir:
        yield current_dir
        parent_dir = os.path.abspath(os.path.join(current_dir, os.path.pardir))
        last_dir, current_dir = current_dir, parent_dir


def find_dotenv(
    filename: str = ".env",
    raise_error_if_not_found: bool = False,
    usecwd: bool = False,
) -> str:
    """
    Search in increasingly higher folders for the given file

    Returns path to the file if found, or an empty string otherwise
    """

    def _is_interactive():
        """Decide whether this is running in a REPL or IPython notebook"""
        if hasattr(sys, "ps1") or hasattr(sys, "ps2"):
            return True
        try:
            main = __import__("__main__", None, None, fromlist=["__file__"])
        except ModuleNotFoundError:
            return False
        return not hasattr(main, "__file__")

    def _is_debugger():
        return sys.gettrace() is not None

    if usecwd or _is_interactive() or _is_debugger() or getattr(sys, "frozen", False):
        # Should work without __file__, e.g. in REPL or IPython notebook.
        path = os.getcwd()
    else:
        # will work for .py files
        frame = sys._getframe()
        current_file = __file__

        while frame.f_code.co_filename == current_file or not os.path.exists(
            frame.f_code.co_filename
        ):
            assert frame.f_back is not None
            frame = frame.f_back
        frame_filename = frame.f_code.co_filename
        path = os.path.dirname(os.path.abspath(frame_filename))

    for dirname in _walk_to_root(path):
        check_path = os.path.join(dirname, filename)
        if os.path.isfile(check_path):
            return check_path

    if raise_error_if_not_found:
        raise IOError("File not found")

    return ""


def load_dotenv(
    dotenv_path: Optional[StrPath] = None,
    stream: Optional[IO[str]] = None,
    verbose: bool = False,
    override: bool = False,
    interpolate: bool = True,
    encoding: Optional[str] = "utf-8",
) -> bool:
    """Parse a .env file and then load all the variables found as environment variables.

    Parameters:
        dotenv_path: Absolute or relative path to .env file.
        stream: Text stream (such as `io.StringIO`) with .env content, used if
            `dotenv_path` is `None`.
        verbose: Whether to output a warning the .env file is missing.
        override: Whether to override the system environment variables with the variables
            from the `.env` file.
        encoding: Encoding to be used to read the file.
    Returns:
        Bool: True if at least one environment variable is set else False

    If both `dotenv_path` and `stream` are `None`, `find_dotenv()` is used to find the
    .env file with it's default parameters. If you need to change the default parameters
    of `find_dotenv()`, you can explicitly call `find_dotenv()` and pass the result
    to this function as `dotenv_path`.
    """
    if dotenv_path is None and stream is None:
        dotenv_path = find_dotenv()

    dotenv = DotEnv(
        dotenv_path=dotenv_path,
        stream=stream,
        verbose=verbose,
        interpolate=interpolate,
        override=override,
        encoding=encoding,
    )
    return dotenv.set_as_environment_variables()


def dotenv_values(
    dotenv_path: Optional[StrPath] = None,
    stream: Optional[IO[str]] = None,
    verbose: bool = False,
    interpolate: bool = True,
    encoding: Optional[str] = "utf-8",
    secret_keys: Iterable[str] = (),
) -> Dict[str, Optional[str]]:
    """
    Parse a .env file and return its content as a dict.

    The returned dict will have `None` values for keys without values in the .env file.
    For example, `foo=bar` results in `{"foo": "bar"}` whereas `foo` alone results in
    `{"foo": None}`

    Parameters:
        dotenv_path: Absolute or relative path to the .env file.
        stream: `StringIO` object with .env content, used if `dotenv_path` is `None`.
        verbose: Whether to output a warning if the .env file is missing.
        encoding: Encoding to be used to read the file.
        secret_keys: Names of the keys to filter out, case-sensitive. Any other
            entry whose expanded value is derived from one of those keys is
            filtered out as well. Empty names raise `ValueError`.

    If both `dotenv_path` and `stream` are `None`, `find_dotenv()` is used to find the
    .env file.
    """
    if dotenv_path is None and stream is None:
        dotenv_path = find_dotenv()

    return DotEnv(
        dotenv_path=dotenv_path,
        stream=stream,
        verbose=verbose,
        interpolate=interpolate,
        override=True,
        encoding=encoding,
        secret_keys=secret_keys,
    ).dict()
