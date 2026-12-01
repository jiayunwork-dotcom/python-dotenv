import json
import os
import shlex
import sys
from contextlib import contextmanager
from typing import Any, Dict, IO, Iterator, List, Optional

if sys.platform == 'win32':
    from subprocess import Popen

try:
    import click
except ImportError:
    sys.stderr.write('It seems python-dotenv is not installed with cli option. \n'
                     'Run pip install "python-dotenv[cli]" to fix this.')
    sys.exit(1)

from .main import DotEnv, dotenv_values, set_key, unset_key
from .version import __version__


def enumerate_env() -> Optional[str]:
    """
    Return a path for the ${pwd}/.env file.

    If pwd does not exist, return None.
    """
    try:
        cwd = os.getcwd()
    except FileNotFoundError:
        return None
    path = os.path.join(cwd, '.env')
    return path


@click.group()
@click.option('-f', '--file', default=enumerate_env(),
              type=click.Path(file_okay=True),
              help="Location of the .env file, defaults to .env file in current working directory.")
@click.option('-q', '--quote', default='always',
              type=click.Choice(['always', 'never', 'auto']),
              help="Whether to quote or not the variable values. Default mode is always. This does not affect parsing.")
@click.option('-e', '--export', default=False,
              type=click.BOOL,
              help="Whether to write the dot file as an executable bash script.")
@click.option('--secret-key', 'secret_keys', multiple=True, metavar='NAME',
              help="Name of a key to keep out of the output. Can be repeated. "
                   "Entries whose expanded value is derived from a secret key "
                   "are hidden as well. Applies to 'list', 'get' and 'run'.")
@click.version_option(version=__version__)
@click.pass_context
def cli(ctx: click.Context, file: Any, quote: Any, export: Any,
        secret_keys: List[str]) -> None:
    """This script is used to set, get or unset values from a .env file."""
    if any(name == '' for name in secret_keys):
        raise click.BadParameter("Secret key names must be non-empty strings.",
                                 param_hint="'--secret-key'")
    ctx.obj = {'QUOTE': quote, 'EXPORT': export, 'FILE': file,
               'SECRET_KEYS': secret_keys}


@contextmanager
def stream_file(path: os.PathLike) -> Iterator[IO[str]]:
    """
    Open a file and yield the corresponding (decoded) stream.

    Exits with error code 2 if the file cannot be opened.
    """

    try:
        with open(path) as stream:
            yield stream
    except OSError as exc:
        print(f"Error opening env file: {exc}", file=sys.stderr)
        exit(2)


@cli.command()
@click.pass_context
@click.option('--format', default='simple',
              type=click.Choice(['simple', 'json', 'shell', 'export']),
              help="The format in which to display the list. Default format is simple, "
                   "which displays name=value without quotes.")
def list(ctx: click.Context, format: bool) -> None:
    """Display all the stored key/value."""
    file = ctx.obj['FILE']
    secret_keys = ctx.obj['SECRET_KEYS']

    with stream_file(file) as stream:
        values = dotenv_values(stream=stream, secret_keys=secret_keys)

    if format == 'json':
        click.echo(json.dumps(values, indent=2, sort_keys=True))
    else:
        prefix = 'export ' if format == 'export' else ''
        for k in sorted(values):
            v = values[k]
            if v is not None:
                if format in ('export', 'shell'):
                    v = shlex.quote(v)
                click.echo(f'{prefix}{k}={v}')


@cli.command()
@click.pass_context
@click.argument('key', required=True)
@click.argument('value', required=True)
def set(ctx: click.Context, key: Any, value: Any) -> None:
    """Store the given key/value.

    Exits 0 after the edit is committed, 1 when it could not be applied, or
    2 on an edit conflict (standard output stays empty and the single line
    "dotenv edit conflict" is written to standard error).
    """
    file = ctx.obj['FILE']
    quote = ctx.obj['QUOTE']
    export = ctx.obj['EXPORT']
    try:
        success, key, value = set_key(file, key, value, quote, export)
    except BlockingIOError:
        click.echo('dotenv edit conflict', err=True)
        ctx.exit(2)
    if success:
        click.echo(f'{key}={value}')
    else:
        exit(1)


@cli.command()
@click.pass_context
@click.argument('key', required=True)
def get(ctx: click.Context, key: Any) -> None:
    """Retrieve the value for the given key."""
    file = ctx.obj['FILE']
    secret_keys = ctx.obj['SECRET_KEYS']

    with stream_file(file) as stream:
        values = dotenv_values(stream=stream, secret_keys=secret_keys)

    stored_value = values.get(key)
    if stored_value:
        click.echo(stored_value)
    else:
        exit(1)


@cli.command()
@click.pass_context
@click.argument('key', required=True)
def unset(ctx: click.Context, key: Any) -> None:
    """Remove the given key.

    Exits 0 after the removal is committed, 1 when the key is absent (the
    file is left untouched and nothing is printed), or 2 on an edit
    conflict (standard output stays empty and the single line
    "dotenv edit conflict" is written to standard error).
    """
    file = ctx.obj['FILE']
    quote = ctx.obj['QUOTE']
    try:
        success, key = unset_key(file, key, quote)
    except BlockingIOError:
        click.echo('dotenv edit conflict', err=True)
        ctx.exit(2)
    if success:
        click.echo(f"Successfully removed {key}")
    else:
        exit(1)


@cli.command(context_settings={'ignore_unknown_options': True})
@click.pass_context
@click.option(
    "--override/--no-override",
    default=True,
    help="Override variables from the environment file with those from the .env file.",
)
@click.argument('commandline', nargs=-1, type=click.UNPROCESSED)
def run(ctx: click.Context, override: bool, commandline: List[str]) -> None:
    """Run command with environment variables present."""
    file = ctx.obj['FILE']
    secret_keys = ctx.obj['SECRET_KEYS']
    if not os.path.isfile(file):
        raise click.BadParameter(
            f'Invalid value for \'-f\' "{file}" does not exist.',
            ctx=ctx
        )

    if not commandline:
        click.echo('No command given.')
        exit(1)

    if secret_keys:
        # The snapshot and the fully expanded values are used to build the
        # command environment once, without reading or mutating os.environ
        # again afterwards.
        dotenv = DotEnv(file, override=override, secret_keys=secret_keys)
        cmd_env = dotenv.command_env()
    else:
        dotenv_as_dict = {
            k: v
            for (k, v) in dotenv_values(file).items()
            if v is not None and (override or k not in os.environ)
        }
        cmd_env = {**os.environ, **dotenv_as_dict}

    run_command(commandline, cmd_env)


def run_command(command: List[str], env: Dict[str, str]) -> None:
    """Replace the current process with the specified command.

    Replaces the current process with the specified command and the variables from `env`
    as its environment variables.

    Parameters
    ----------
    command: List[str]
        The command and it's parameters
    env: Dict
        The complete environment variables to run the command with

    Returns
    -------
    None
        This function does not return any value. It replaces the current process with the new one.

    """
    if sys.platform == 'win32':
        # execvpe on Windows returns control immediately
        # rather than once the command has finished.
        p = Popen(command,
                  universal_newlines=True,
                  bufsize=0,
                  shell=False,
                  env=env)
        _, _ = p.communicate()

        exit(p.returncode)
    else:
        os.execvpe(command[0], args=command, env=env)
