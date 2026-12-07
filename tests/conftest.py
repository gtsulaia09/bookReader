from pathlib import Path

import pytest

from bookreader.config import AppPaths
from bookreader.ingest import import_file
from bookreader.storage import Store
from tests.fixtures.make_books import make_txt


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(AppPaths(tmp_path / "data"))


@pytest.fixture
def book(store, tmp_path) -> int:
    """The 4-chapter test book imported into a fresh library; returns its id."""
    src = tmp_path / "book.txt"
    make_txt(src)
    return store.create_book(import_file(src))
