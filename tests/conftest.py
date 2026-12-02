import pytest
from click.testing import CliRunner

import dotenv.main


@pytest.fixture(autouse=True)
def reset_dotenv_scopes():
    """Ensure no temporary scope leaks from one test into another."""
    yield
    while dotenv.main._scope_stack:
        dotenv.main._scope_stack.pop().handle.close()
    dotenv.main._scope_bases.clear()


@pytest.fixture
def cli():
    runner = CliRunner()
    with runner.isolated_filesystem():
        yield runner


@pytest.fixture
def dotenv_path(tmp_path):
    path = tmp_path / '.env'
    path.write_bytes(b'')
    yield path
