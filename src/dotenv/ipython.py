from IPython.core.error import UsageError  # type: ignore
from IPython.core.magic import Magics, line_magic, magics_class  # type: ignore
from IPython.core.magic_arguments import (argument, magic_arguments,  # type: ignore
                                          parse_argstring)  # type: ignore

from .main import (_ScopeNameError, _check_scope_name, _close_named_scope,
                   _open_named_scope, find_dotenv, load_dotenv)


def _scope_name(raw):
    """Return a usable scope name, rejecting empty or quoted options.

    Options are parsed with ``nargs=None``, so an explicitly empty shell-like
    value such as ``''`` arrives as those two characters; treat it as empty.
    """
    if raw in ("''", '""'):
        raw = ""
    if not raw or any(ch.isspace() for ch in raw) or raw[0] in "'\"":
        raise _ScopeNameError(
            "Scope name must be a non-empty string without quotes or spaces."
        )
    return raw


@magics_class
class IPythonDotEnv(Magics):

    @magic_arguments()
    @argument(
        '-o', '--override', action='store_true',
        help="Indicate to override existing variables"
    )
    @argument(
        '-v', '--verbose', action='store_true',
        help="Indicate function calls to be verbose"
    )
    @argument(
        '--scope', metavar='NAME', default=None,
        help="Open a temporary scope under NAME; close it with --close-scope"
    )
    @argument(
        '--close-scope', metavar='NAME', default=None,
        help="Close the active scope registered under NAME"
    )
    @argument('dotenv_path', nargs='?', type=str, default=None,
              help='Search in increasingly higher folders for the `dotenv_path`')
    @line_magic
    def dotenv(self, line):
        args = parse_argstring(self.dotenv, line)

        if args.close_scope is not None:
            if (
                args.scope is not None
                or args.override
                or args.verbose
                or args.dotenv_path is not None
            ):
                raise UsageError(
                    "--close-scope cannot be combined with --scope, -o, -v "
                    "or a path."
                )
            try:
                _close_named_scope(_scope_name(args.close_scope))
            except _ScopeNameError as exc:
                raise UsageError(str(exc)) from exc
            return

        if args.scope is not None:
            try:
                name = _scope_name(args.scope)
                # Reject a duplicate name before searching for the file, so a
                # failed attempt never changes the environment.
                _check_scope_name(name)
            except _ScopeNameError as exc:
                raise UsageError(str(exc)) from exc
            try:
                # Locate the .env file exactly like the ordinary magic does.
                dotenv_path = find_dotenv(
                    args.dotenv_path or '.env', True, True
                )
            except IOError:
                print("cannot find .env file")
                return
            try:
                _open_named_scope(
                    name,
                    dotenv_path,
                    None,
                    bool(args.override),
                )
            except (OSError, ValueError) as exc:
                raise UsageError(str(exc)) from exc
            return

        # Locate the .env file
        dotenv_path = args.dotenv_path or '.env'
        try:
            dotenv_path = find_dotenv(dotenv_path, True, True)
        except IOError:
            print("cannot find .env file")
            return

        # Load the .env file
        load_dotenv(dotenv_path, verbose=args.verbose, override=args.override)


def load_ipython_extension(ipython):
    """Register the %dotenv magic."""
    ipython.register_magics(IPythonDotEnv)
