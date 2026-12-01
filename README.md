# python-dotenv

[![Build Status][build_status_badge]][build_status_link]
[![PyPI version][pypi_badge]][pypi_link]

python-dotenv reads key-value pairs from a `.env` file and can set them as environment
variables. It helps in the development of applications following the
[12-factor](https://12factor.net/) principles.

- [Getting Started](#getting-started)
- [Other Use Cases](#other-use-cases)
  * [Load configuration without altering the environment](#load-configuration-without-altering-the-environment)
  * [Parse configuration as a stream](#parse-configuration-as-a-stream)
  * [Load .env files in IPython](#load-env-files-in-ipython)
- [Command-line Interface](#command-line-interface)
- [File format](#file-format)
  * [Multiline values](#multiline-values)
  * [Variable expansion](#variable-expansion)
- [Related Projects](#related-projects)
- [Acknowledgements](#acknowledgements)

## Getting Started

```shell
pip install python-dotenv
```

If your application takes its configuration from environment variables, like a 12-factor
application, launching it in development is not very practical because you have to set
those environment variables yourself.

To help you with that, you can add python-dotenv to your application to make it load the
configuration from a `.env` file when it is present (e.g. in development) while remaining
configurable via the environment:

```python
from dotenv import load_dotenv

load_dotenv()  # take environment variables

# Code of your application, which uses environment variables (e.g. from `os.environ` or
# `os.getenv`) as if they came from the actual environment.
```

By default, `load_dotenv` doesn't override existing environment variables and looks for a `.env` file in same directory as python script or searches for it incrementally higher up.

To configure the development environment, add a `.env` in the root directory of your
project:

```
.
├── .env
└── foo.py
```

The syntax of `.env` files supported by python-dotenv is similar to that of Bash:

```bash
# Development settings
DOMAIN=example.org
ADMIN_EMAIL=admin@${DOMAIN}
ROOT_URL=${DOMAIN}/app
```

If you use variables in values, ensure they are surrounded with `{` and `}`, like
`${DOMAIN}`, as bare variables such as `$DOMAIN` are not expanded.

You will probably want to add `.env` to your `.gitignore`, especially if it contains
secrets like a password.

See the section "File format" below for more information about what you can write in a
`.env` file.

## Other Use Cases

### Load configuration without altering the environment

The function `dotenv_values` works more or less the same way as `load_dotenv`, except it
doesn't touch the environment, it just returns a `dict` with the values parsed from the
`.env` file.

```python
from dotenv import dotenv_values

config = dotenv_values(".env")  # config = {"USER": "foo", "EMAIL": "foo@example.org"}
```

This notably enables advanced configuration management:

```python
import os
from dotenv import dotenv_values

config = {
    **dotenv_values(".env.shared"),  # load shared development variables
    **dotenv_values(".env.secret"),  # load sensitive variables
    **os.environ,  # override loaded values with environment variables
}
```

### Edit a .env file

`set_key` and `unset_key` edit a `.env` file in place without disturbing anything
else in it. Existing line endings are preserved: a file may mix LF, CRLF and CR and
each record keeps its own ending; a replaced record that had no ending gets an LF.
Standalone blank lines, standalone comments and records that are not touched stay
byte for byte unchanged, including quoted multiline values, empty values and keys
written without an equals sign. Blank lines before a record do not belong to it.

```python
from dotenv import set_key, unset_key

# Replaces every record named "KEY"; appends the key if it is absent.
set_key(".env", "KEY", "value")           # -> (True, "KEY", "value")

# Removes every record named "KEY" together with its own line ending.
unset_key(".env", "KEY")                  # -> (True, "KEY")
```

A `set_key` call replaces every occurrence of the key, each in place. When the key
does not exist yet it is appended, preceded by an LF if the file does not already end
with a line ending. `unset_key` returns `(None, key)` without creating or modifying
the file when the path is missing or holds no record with that name.

Edits are atomic: readers only ever see the complete old or the complete file. The
staging content is written with owner-only permissions (`0600`); a successfully edited
existing file keeps its original read, write and execute bits, while a newly created
file is `0600`. If the file changed between the read and the publication of an edit,
the stale edit is rejected with `BlockingIOError` instead of overwriting the newer
version, and the file on disk is left untouched:

```python
try:
    set_key(".env", "KEY", "value")
except BlockingIOError:
    ...  # another writer committed first; re-read and retry if appropriate
```

On the command line, `dotenv -f PATH set KEY VALUE` and
`dotenv -f PATH unset KEY` print their usual success message only after the edit is
committed. A missing key makes `unset` exit `1` with no output and leaves the file
alone; a conflicting edit makes either command exit `2`, write nothing to standard
output and print the single line `dotenv edit conflict` to standard error.

### Parse configuration as a stream

`load_dotenv` and `dotenv_values` accept [streams][python_streams] via their `stream`
argument.  It is thus possible to load the variables from sources other than the
filesystem (e.g. the network).

```python
from io import StringIO

from dotenv import load_dotenv

config = StringIO("USER=foo\nEMAIL=foo@example.org")
load_dotenv(stream=config)
```

### Hide secret configuration

When sharing a configuration with a colleague or running a command that only needs the
non-sensitive settings, simply deleting the token entries is not enough: another entry
may embed the token in its own value through variable expansion. Pass the names of the
secret keys to `dotenv_values` to filter them out, together with every entry whose
expanded value is derived from them:

```python
from dotenv import dotenv_values

# .env:
# TOKEN=abc123
# API_URL=https://example.com/?token=${TOKEN}
# PUBLIC=ok
config = dotenv_values(".env", secret_keys=("TOKEN",))
# config == {"PUBLIC": "ok"}
```

Secret key names are case-sensitive, and an empty name raises a `ValueError`. The same
argument works with streams and with `interpolate=False`: literal values are kept
unchanged in that case, but the entries named after a secret key are still removed.

When filtering is enabled, the process environment is snapshotted before the file or
stream is read. A reference first looks up the most recent assignment in the file, then
the snapshot; the literal default of `${NAME:-default}` is only used when neither
defines the name, and an unset reference expands to an empty string. An assignment
without an equals sign still occupies the name, and referencing it yields an empty
string. A value is filtered whenever it reads the string (including an empty string)
associated with a secret name, or the already protected expansion of another entry.
Reassigning a name only affects the references that come afterwards.

### Load .env files in IPython

You can use dotenv in IPython.  By default, it will use `find_dotenv` to search for a
`.env` file:

```python
%load_ext dotenv
%dotenv
```

You can also specify a path:

```python
%dotenv relative/or/absolute/path/to/.env
```

Optional flags:

- `-o` to override existing variables.
- `-v` for increased verbosity.

## Command-line Interface

A CLI interface `dotenv` is also included, which helps you manipulate the `.env` file
without manually opening it.

```shell
$ pip install "python-dotenv[cli]"
$ dotenv set USER foo
$ dotenv set EMAIL foo@example.org
$ dotenv list
USER=foo
EMAIL=foo@example.org
$ dotenv list --format=json
{
  "USER": "foo",
  "EMAIL": "foo@example.org"
}
$ dotenv run -- python foo.py
```

The repeatable global option `--secret-key NAME` keeps the named keys and everything
derived from them out of the output. It applies to `list` (in every output format),
`get` and `run`, and can be combined with `-f PATH`:

```shell
$ dotenv -f .env --secret-key TOKEN list
PUBLIC=ok
$ dotenv -f .env --secret-key TOKEN get TOKEN   # exits 1 with no output
$ dotenv -f .env --secret-key TOKEN run -- python foo.py
```

With `run`, the command receives the same environment snapshot and the fully expanded
values, merged according to `--override`/`--no-override`. Secret keys and values derived
from them are removed from the environment passed to the command as well, including when
they only existed in the process environment, so a removed key cannot be backfilled with
the value of the same name from the environment. An empty secret key name is reported as
a parameter error and the command exits with code 2.

Run `dotenv --help` for more information about the options and subcommands.

## File format

The format is not formally specified and still improves over time.  That being said,
`.env` files should mostly look like Bash files.

Keys can be unquoted or single-quoted. Values can be unquoted, single- or double-quoted.
Spaces before and after keys, equal signs, and values are ignored. Values can be followed
by a comment.  Lines can start with the `export` directive, which does not affect their
interpretation.

Allowed escape sequences:

- in single-quoted values: `\\`, `\'`
- in double-quoted values: `\\`, `\'`, `\"`, `\a`, `\b`, `\f`, `\n`, `\r`, `\t`, `\v`

### Multiline values

It is possible for single- or double-quoted values to span multiple lines.  The following
examples are equivalent:

```bash
FOO="first line
second line"
```

```bash
FOO="first line\nsecond line"
```

### Variable without a value

A variable can have no value:

```bash
FOO
```

It results in `dotenv_values` associating that variable name with the value `None` (e.g.
`{"FOO": None}`. `load_dotenv`, on the other hand, simply ignores such variables.

This shouldn't be confused with `FOO=`, in which case the variable is associated with the
empty string.

### Variable expansion

python-dotenv can interpolate variables using POSIX variable expansion.

With `load_dotenv(override=True)` or `dotenv_values()`, the value of a variable is the
first of the values defined in the following list:

- Value of that variable in the `.env` file.
- Value of that variable in the environment.
- Default value, if provided.
- Empty string.

With `load_dotenv(override=False)`, the value of a variable is the first of the values
defined in the following list:

- Value of that variable in the environment.
- Value of that variable in the `.env` file.
- Default value, if provided.
- Empty string.

## Related Projects

-   [Honcho](https://github.com/nickstenning/honcho) - For managing
    Procfile-based applications.
-   [django-dotenv](https://github.com/jpadilla/django-dotenv)
-   [django-environ](https://github.com/joke2k/django-environ)
-   [django-environ-2](https://github.com/sergeyklay/django-environ-2)
-   [django-configuration](https://github.com/jezdez/django-configurations)
-   [dump-env](https://github.com/sobolevn/dump-env)
-   [environs](https://github.com/sloria/environs)
-   [dynaconf](https://github.com/rochacbruno/dynaconf)
-   [parse_it](https://github.com/naorlivne/parse_it)
-   [python-decouple](https://github.com/HBNetwork/python-decouple)

## Acknowledgements

This project is currently maintained by [Saurabh Kumar](https://saurabh-kumar.com) and
[Bertrand Bonnefoy-Claudet](https://github.com/bbc2) and would not have been possible
without the support of these [awesome
people](https://github.com/theskumar/python-dotenv/graphs/contributors).

[build_status_badge]: https://github.com/theskumar/python-dotenv/actions/workflows/test.yml/badge.svg
[build_status_link]: https://github.com/theskumar/python-dotenv/actions/workflows/test.yml
[pypi_badge]: https://badge.fury.io/py/python-dotenv.svg
[pypi_link]: https://badge.fury.io/py/python-dotenv
[python_streams]: https://docs.python.org/3/library/io.html
