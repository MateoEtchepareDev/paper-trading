"""The person's fee choice (pay fees in BNB or not), saved in the database and applied to the
paper book's symbol fees. Fee tiers stay at the symbols' standard rates."""

from typing import Protocol

from papertrading.application.paper_book import PaperBook

USE_BNB_KEY = "use_bnb"


class PersonSettingStore(Protocol):
    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str) -> None: ...


def load_use_bnb(store: PersonSettingStore) -> bool:
    return store.get(USE_BNB_KEY) == "1"


class FeeSettings:
    def __init__(self, store: PersonSettingStore, book: PaperBook) -> None:
        self._store = store
        self._book = book

    def use_bnb(self) -> bool:
        return load_use_bnb(self._store)

    def set_use_bnb(self, value: bool) -> None:
        self._store.set(USE_BNB_KEY, "1" if value else "0")
        self._book.set_use_bnb(value)
