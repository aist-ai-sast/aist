"""What text the database can hold."""

#: PostgreSQL stores no NUL in a text or JSON column of any width.
NUL = "\x00"


def is_storable(text: str) -> bool:
    return NUL not in text
