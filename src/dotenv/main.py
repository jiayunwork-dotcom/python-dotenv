import io
import logging
import os
import pathlib
import shutil
import sys
import tempfile
import threading
from collections import OrderedDict
from contextlib import contextmanager
from typing import (IO, Any, Dict, FrozenSet, Iterable, Iterator, List,
                    Mapping, Optional, Set, Tuple, Union)

from .parser import Binding, parse_stream
from .variables import Literal, Variable, parse_variables

# A type alias for a string path to be used for the paths in this file.
# These paths may flow to `open()` and `shutil.move()`; `shutil.move()`
# only accepts string paths, not byte paths or file descriptors. See
# https://github.com/python/typeshed/pull/6832.
StrPath = Union[str, "os.PathLike[str]"]

logger = logging.getLogger(__name__)

# Library operations that touch the process environment from within a scope do
# so under this re-entrant lock, so their effects can always be ordered as if
# they had run one at a time. The lock is never held while a caller-supplied
# stream is being read, so a slow stream in one thread does not block another
# thread from closing an unrelated scope.
_ENV_LOCK = threading.RLock()

_MISSING = object()


class DotEnvScope:
    """Handle for a temporary environment overlay created by ``dotenv_scope``.

    Calling :meth:`close` more than once is allowed; only the first call has an
    effect.
    """

    def __init__(self, name: Optional[str] = None) -> None:
        self.name = name
        self._closed = False
        self._record: Optional["_ScopeRecord"] = None

    @property
    def closed(self) -> bool:
        """Whether the scope has been closed."""
        return self._closed

    def close(self) -> None:
        """Remove the values injected by this scope.

        Repeated calls do nothing. Keys whose visible value was changed or
        deleted by other code since the scope was opened are left alone: the
        change becomes the new underlying state and this scope no longer
        restores anything. Keys hidden by this scope become visible again,
        showing the next active layer beneath or the underlying value.
        """
        with _ENV_LOCK:
            if self._closed:
                return
            if self._record is not None:
                _reconcile_external_changes()
                _remove_scope(self._record)
            self._closed = True

    def __enter__(self) -> "DotEnvScope":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()


class _ScopeRecord:
    """One active scope and the writes for which it is responsible."""

    def __init__(self, handle: DotEnvScope, writes: Mapping[str, str]) -> None:
        self.handle = handle
        self.writes: Dict[str, str] = dict(writes)
        self.active = True


# Active scopes from the oldest (bottom) to the newest (top).
_scope_stack: List[_ScopeRecord] = []

# Underlying value of every key currently supplied by at least one active
# scope. A missing entry means the key was absent from the underlying
# environment when temporary writes started.
_scope_bases: Dict[str, str] = {}


def _provided_value(key: str) -> Any:
    """Value the top-most active scope supplies for ``key``, or ``_MISSING``."""
    for record in reversed(_scope_stack):
        if record.active and key in record.writes:
            return record.writes[key]
    return _MISSING


def _reconcile_external_changes() -> None:
    """Treat direct environment changes as a new underlying state.

    Must be called with ``_ENV_LOCK`` held. If another piece of code changed or
    deleted the visible value of a key supplied by a scope between two library
    operations, that change wins: every temporary write for the key is
    discarded and the new value (or absence) becomes the underlying state.
    """
    written: Set[str] = set()
    for record in _scope_stack:
        if record.active:
            written.update(record.writes)

    for key in written:
        provided = _provided_value(key)
        current = os.environ.get(key, _MISSING)
        if provided is not _MISSING and current == provided:
            continue
        for record in _scope_stack:
            record.writes.pop(key, None)
        if current is _MISSING:
            _scope_bases.pop(key, None)
        else:
            _scope_bases[key] = current  # type: ignore[assignment]


def _scope_snapshot() -> Dict[str, str]:
    """Visible environment with all temporary writes removed.

    Variable expansion and the ``override=False`` decision use this view, so
    only the underlying environment and the file being loaded contribute.
    """
    snapshot: Dict[str, str] = {}
    for key, value in os.environ.items():
        if _provided_value(key) is not _MISSING:
            base = _scope_bases.get(key)
            if base is not None:
                snapshot[key] = base
            continue
        snapshot[key] = value
    return snapshot


def _validate_scope_entry(key: str, value: str) -> None:
    """Reject an entry that ``os.environ`` cannot accept, as ``ValueError``."""
    if not isinstance(key, str) or not isinstance(value, str):
        raise ValueError("Environment keys and values must be strings.")
    if key == "" or "=" in key:
        raise ValueError(f"Illegal environment variable name {key!r}.")
    if "\x00" in key or "\x00" in value:
        raise ValueError("Environment keys and values must not contain null bytes.")


def _resolve_values(
    values: Iterable[Tuple[str, Optional[str]]],
    env: Mapping[str, Optional[str]],
    override: bool,
) -> "OrderedDict[str, Optional[str]]":
    """Expand references against ``env`` plus the values seen in the file."""
    resolved: "OrderedDict[str, Optional[str]]" = OrderedDict()
    for name, value in values:
        if value is None:
            result: Optional[str] = None
        else:
            lookup: Dict[str, Optional[str]] = {}
            if override:
                lookup.update(env)
                lookup.update(resolved)
            else:
                lookup.update(resolved)
                lookup.update(env)
            result = "".join(
                atom.resolve(lookup) for atom in parse_variables(value)
            )
        resolved[name] = result
    return resolved


def _open_scope(
    name: Optional[str],
    values: Mapping[str, Optional[str]],
    override: bool,
) -> DotEnvScope:
    """Install resolved values as a new top-most scope layer.

    Must be called with ``_ENV_LOCK`` held. Everything is validated before the
    first write, so a failure leaves no temporary value behind.
    """
    visible = dict(os.environ)
    writes: Dict[str, str] = {}
    for key, value in values.items():
        if value is None:
            continue
        if not override and key in visible:
            # Present in the visible environment: never injected, not even if
            # the value disappears later.
            continue
        _validate_scope_entry(key, value)
        writes[key] = value

    # Remember the underlying value before the writes become visible.
    for key in writes:
        if _provided_value(key) is not _MISSING:
            continue
        base = visible.get(key, _MISSING)
        if base is _MISSING:
            _scope_bases.pop(key, None)
        else:
            _scope_bases[key] = base

    handle = DotEnvScope(name)
    record = _ScopeRecord(handle, writes)
    handle._record = record
    _scope_stack.append(record)

    try:
        for key, value in writes.items():
            os.environ[key] = value
    except (ValueError, OSError) as exc:  # pragma: no cover - validated above
        _remove_scope(record)
        raise ValueError(str(exc)) from exc

    return handle


def _remove_scope(record: _ScopeRecord) -> None:
    """Drop one layer, restoring whatever should now be visible.

    Must be called with ``_ENV_LOCK`` held.
    """
    if not record.active:
        return
    record.active = False
    try:
        _scope_stack.remove(record)
    except ValueError:  # pragma: no cover - defensive
        pass

    for key, expected in record.writes.items():
        current = os.environ.get(key, _MISSING)
        below = _provided_value(key)
        if below is not _MISSING:
            # A layer underneath still supplies this key: reveal its value.
            if current == expected:
                os.environ[key] = below
            continue
        if current != expected:
            # Changed by unrelated code: that is the new underlying state.
            if current is _MISSING:
                _scope_bases.pop(key, None)
            else:
                _scope_bases[key] = current  # type: ignore[assignment]
            continue
        base = _scope_bases.get(key, _MISSING)
        if base is _MISSING:
            os.environ.pop(key, None)
        else:
            os.environ[key] = base  # type: ignore[assignment]

    # Forget book-keeping for keys no scope supplies any more.
    live: Set[str] = set()
    for other in _scope_stack:
        if other.active:
            live.update(other.writes)
    for key in list(_scope_bases):
        if key not in live:
            _scope_bases.pop(key, None)


def _parse_scope_source(
    dotenv_path: Optional[StrPath],
    stream: Optional[IO[str]],
    override: bool,
) -> List[Tuple[str, Optional[str]]]:
    """Read and parse a scope source without touching the environment.

    Source selection follows ``load_dotenv``. A missing or unreadable file
    raises ``OSError``; parsing happens outside the lock so a slow stream does
    not block other operations.
    """
    if dotenv_path is None and stream is None:
        dotenv_path = find_dotenv()

    if stream is not None and not (
        dotenv_path and os.path.isfile(dotenv_path)
    ):
        dotenv = DotEnv(
            dotenv_path=None,
            stream=stream,
            interpolate=True,
            override=override,
            encoding="utf-8",
        )
    elif dotenv_path and os.path.isfile(dotenv_path):
        dotenv = DotEnv(
            dotenv_path=dotenv_path,
            stream=None,
            interpolate=True,
            override=override,
            encoding="utf-8",
        )
    else:
        # An explicitly named source must exist. ``find_dotenv`` returning an
        # empty string or a path to something unreadable is an OSError too.
        raise OSError(f"Could not find or read dotenv file {dotenv_path!r}")

    # Reading happens outside the lock, so a slow stream cannot block other
    # operations (such as closing an unrelated scope).
    return dotenv.raw_values()


def dotenv_scope(
    dotenv_path: Optional[StrPath] = None,
    *,
    stream: Optional[IO[str]] = None,
    override: bool = False,
) -> DotEnvScope:
    """Load a dotenv source temporarily, without making the change permanent.

    The source is selected exactly like :func:`load_dotenv`: ``dotenv_path`` if
    given, otherwise ``stream``, otherwise :func:`find_dotenv`. Variable
    expansion uses the same syntax. Only the underlying environment and the
    source being loaded contribute values.

    With ``override=False`` (the default), keys already visible in the
    environment are skipped and are never injected by this scope. With
    ``override=True``, values from the source take precedence.

    The returned handle may be closed any number of times; the first
    :meth:`~DotEnvScope.close` removes the values injected by this scope.
    A missing or unreadable source raises ``OSError`` and an entry that cannot
    be put into the environment raises ``ValueError``; neither leaves a
    temporary write behind.
    """
    raw = _parse_scope_source(dotenv_path, stream, override)
    with _ENV_LOCK:
        _reconcile_external_changes()
        resolved = _resolve_values(raw, _scope_snapshot(), override)
        return _open_scope(None, resolved, override)


class _ScopeNameError(ValueError):
    """Raised when a named scope is empty, duplicated or unknown."""


def _scope_named(name: str) -> Optional[_ScopeRecord]:
    for record in reversed(_scope_stack):
        if record.active and record.handle.name == name:
            return record
    return None


def _check_scope_name(name: str) -> None:
    """Raise ``_ScopeNameError`` if ``name`` cannot open a new scope."""
    if not isinstance(name, str) or name == "":
        raise _ScopeNameError("Scope name must be a non-empty string.")
    with _ENV_LOCK:
        if _scope_named(name) is not None:
            raise _ScopeNameError(f"Scope {name!r} is already active.")


def _open_named_scope(
    name: str,
    dotenv_path: Optional[StrPath],
    stream: Optional[IO[str]],
    override: bool,
) -> DotEnvScope:
    """Open a scope registered under ``name`` (used by the IPython magic).

    Raises :class:`_ScopeNameError` if the name is empty or already used by an
    active scope. The name is checked before the source is read, and again
    before installing, so concurrent attempts cannot both succeed.
    """
    _check_scope_name(name)
    with _ENV_LOCK:
        _reconcile_external_changes()

    raw = _parse_scope_source(dotenv_path, stream, override)
    with _ENV_LOCK:
        if _scope_named(name) is not None:
            raise _ScopeNameError(f"Scope {name!r} is already active.")
        _reconcile_external_changes()
        resolved = _resolve_values(raw, _scope_snapshot(), override)
        return _open_scope(name, resolved, override)


def _close_named_scope(name: str) -> None:
    """Close the active scope registered under ``name`` (IPython magic).

    Raises :class:`_ScopeNameError` when no scope with that name is active.
    """
    if not isinstance(name, str) or name == "":
        raise _ScopeNameError("Scope name must be a non-empty string.")
    with _ENV_LOCK:
        record = _scope_named(name)
        if record is None:
            raise _ScopeNameError(f"No active scope named {name!r}.")
        record.handle.close()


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
        self._raw: Optional[List[Tuple[str, Optional[str]]]] = None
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

    def raw_values(self) -> List[Tuple[str, Optional[str]]]:
        """Return the parsed entries, in file order, without resolving them.

        Duplicate keys are preserved: resolution needs to see each assignment
        in the order it appears.
        """
        if self._raw is None:
            self._raw = list(self.parse())
        return self._raw

    def resolved_dict(self) -> "OrderedDict[str, Optional[str]]":
        """Return the fully resolved dotenv values without any filtering."""
        if self._resolved is not None:
            return self._resolved

        return self.resolved_with_snapshot(dict(os.environ))

    def resolved_with_snapshot(
        self,
        env_snapshot: Mapping[str, str],
    ) -> "OrderedDict[str, Optional[str]]":
        """Resolve values against an explicit environment snapshot."""
        if self._resolved is not None:
            return self._resolved

        # Snapshot the process environment before reading the file or stream,
        # unless the caller has supplied the values to expand against.
        self._env_snapshot = dict(env_snapshot)
        raw_values = list(self.raw_values())

        if self.interpolate:
            if self.secret_keys:
                resolved, protected = resolve_variables_with_secrets(
                    raw_values,
                    secret_keys=self.secret_keys,
                    env_snapshot=self._env_snapshot,
                )
            else:
                resolved = OrderedDict(
                    resolve_variables(
                        raw_values,
                        override=self.override,
                        env=self._env_snapshot,
                    )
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
        if not self.raw_values():
            return False

        with _ENV_LOCK:
            _reconcile_external_changes()
            snapshot = _scope_snapshot()
            resolved = self.resolved_with_snapshot(snapshot)
            hidden = self.protected_names if self.secret_keys else frozenset()

            for k, v in resolved.items():
                if k in hidden:
                    continue
                if not self.override and k in snapshot:
                    continue
                if v is not None:
                    if _provided_value(k) is not _MISSING:
                        _scope_bases[k] = v
                    else:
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
def rewrite(
    path: StrPath,
    encoding: Optional[str],
) -> Iterator[Tuple[IO[str], IO[str]]]:
    pathlib.Path(path).touch()

    with tempfile.NamedTemporaryFile(mode="w", encoding=encoding, delete=False) as dest:
        error = None
        try:
            with open(path, encoding=encoding) as source:
                yield (source, dest)
        except BaseException as err:
            error = err

    if error is None:
        shutil.move(dest.name, path)
    else:
        os.unlink(dest.name)
        raise error from None


def set_key(
    dotenv_path: StrPath,
    key_to_set: str,
    value_to_set: str,
    quote_mode: str = "always",
    export: bool = False,
    encoding: Optional[str] = "utf-8",
) -> Tuple[Optional[bool], str, str]:
    """
    Adds or Updates a key/value to the given .env

    If the .env path given doesn't exist, fails instead of risking creating
    an orphan .env somewhere in the filesystem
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
        line_out = f"export {key_to_set}={value_out}\n"
    else:
        line_out = f"{key_to_set}={value_out}\n"

    with rewrite(dotenv_path, encoding=encoding) as (source, dest):
        replaced = False
        missing_newline = False
        for mapping in with_warn_for_invalid_lines(parse_stream(source)):
            if mapping.key == key_to_set:
                dest.write(line_out)
                replaced = True
            else:
                dest.write(mapping.original.string)
                missing_newline = not mapping.original.string.endswith("\n")
        if not replaced:
            if missing_newline:
                dest.write("\n")
            dest.write(line_out)

    return True, key_to_set, value_to_set


def unset_key(
    dotenv_path: StrPath,
    key_to_unset: str,
    quote_mode: str = "always",
    encoding: Optional[str] = "utf-8",
) -> Tuple[Optional[bool], str]:
    """
    Removes a given key from the given `.env` file.

    If the .env path given doesn't exist, fails.
    If the given key doesn't exist in the .env, fails.
    """
    if not os.path.exists(dotenv_path):
        logger.warning("Can't delete from %s - it doesn't exist.", dotenv_path)
        return None, key_to_unset

    removed = False
    with rewrite(dotenv_path, encoding=encoding) as (source, dest):
        for mapping in with_warn_for_invalid_lines(parse_stream(source)):
            if mapping.key == key_to_unset:
                removed = True
            else:
                dest.write(mapping.original.string)

    if not removed:
        logger.warning(
            "Key %s not removed from %s - key doesn't exist.", key_to_unset, dotenv_path
        )
        return None, key_to_unset

    return removed, key_to_unset


def resolve_variables(
    values: Iterable[Tuple[str, Optional[str]]],
    override: bool,
    env: Optional[Mapping[str, str]] = None,
) -> Mapping[str, Optional[str]]:
    """Expand references in ``values`` against ``env`` and earlier entries.

    ``env`` defaults to the process environment. It may be an explicit
    snapshot, which is how scope-aware loading keeps temporary values out of
    the expansion.
    """
    new_values: Dict[str, Optional[str]] = {}

    for name, value in values:
        if value is None:
            result = None
        else:
            atoms = parse_variables(value)
            lookup: Dict[str, Optional[str]] = {}
            if override:
                lookup.update(env if env is not None else os.environ)  # type: ignore
                lookup.update(new_values)
            else:
                lookup.update(new_values)
                lookup.update(env if env is not None else os.environ)  # type: ignore
            result = "".join(atom.resolve(lookup) for atom in atoms)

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
