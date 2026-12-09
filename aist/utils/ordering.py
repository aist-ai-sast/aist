"""
Server-side column ordering and paging for the admin tables that declare a ``TableOrderingFilter``.

A table asks for one column in the ``ordering`` query parameter: its key for ascending, ``-key`` for
descending, from the keys the table declares. Django pages draw the column headers with DefectDojo's
``dojo_sort`` tag, which writes that same parameter, and JSON table endpoints read it the same way
and return one ``TablePagination`` page, so a header behaves alike whichever front end draws it.
Rows without a value for the column come after every row that has one, in either direction.
"""

from __future__ import annotations

from dataclasses import dataclass
from operator import itemgetter
from typing import TYPE_CHECKING, Any

import django_filters
from django.db.models import Case, CharField, F, Value, When
from django_filters.constants import EMPTY_VALUES
from rest_framework import serializers
from rest_framework.pagination import LimitOffsetPagination

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from django.db.models import Choices, OrderBy

ORDERING_PARAM = "ordering"


@dataclass(frozen=True, slots=True)
class RequestedOrdering:

    """One column a table asked to be ordered by, and in which direction."""

    key: str
    descending: bool

    @classmethod
    def parse(cls, value: str) -> RequestedOrdering | None:
        """``key`` or ``-key``; ``None`` for an empty value, which asks for the table's default order."""
        if not value:
            return None
        return cls(key=value.removeprefix("-"), descending=value.startswith("-"))


def ordering_choices(keys: Iterable[str]) -> tuple[str, ...]:
    """Every value a table with these column keys accepts: each key ascending, then descending."""
    return tuple(f"{direction}{key}" for key in keys for direction in ("", "-"))


def sorted_missing_last[T](rows: Iterable[T], key: Callable[[T], Any], *, descending: bool) -> list[T]:
    """
    ``rows`` by ``key``, with the rows whose key is ``None`` after the rest in either direction.

    The sort is stable both ways, so rows that tie keep the order they came in.
    """
    keyed = [(key(row), row) for row in rows]
    valued = sorted((pair for pair in keyed if pair[0] is not None), key=itemgetter(0), reverse=descending)
    return [row for _value, row in valued] + [row for value, row in keyed if value is None]


class TablePagination(LimitOffsetPagination):

    """
    The page a table endpoint returns: ``limit`` rows from ``offset``, with the count of every row.

    A ``limit`` or ``offset`` that is not a count in range is refused rather than replaced, so a
    caller never receives a page other than the one it asked for.
    """

    default_limit = 50
    max_limit = 2000

    def get_limit(self, request) -> int:
        return self._count(request, self.limit_query_param, self.default_limit, min_value=1, max_value=self.max_limit)

    def get_offset(self, request) -> int:
        return self._count(request, self.offset_query_param, 0, min_value=0)

    @staticmethod
    def _count(request, name: str, default: int, **bounds: int) -> int:
        raw = request.query_params.get(name)
        if raw in EMPTY_VALUES:
            return default
        try:
            return serializers.IntegerField(**bounds).run_validation(raw)
        except serializers.ValidationError as error:
            raise serializers.ValidationError({name: error.detail}) from error


def choice_label(field: str, choices: type[Choices]) -> Case:
    """A choice field's displayed label as a database expression, so a table can search the text it shows."""
    return Case(
        *(When(**{field: value}, then=Value(str(label))) for value, label in choices.choices),
        default=Value(""),
        output_field=CharField(),
    )


def requested_ordering(filterset: django_filters.FilterSet, param: str) -> str:
    """The ordering the request asked for when the table accepted it, else empty: what a form carries forward."""
    if filterset.is_valid() and filterset.form.cleaned_data.get(param):
        return filterset.data.get(param, "")
    return ""


class TableOrderingFilter(django_filters.OrderingFilter):

    """
    One requested column, from the declared keys; ties keep the table's default order, then primary key.

    ``fields`` pairs each model field with the key a table asks for it by, and several keys may name
    one field. Rows that share a value keep one order, so a page never repeats or skips a row its
    neighbour showed, and rows with no value come last in either direction. A key the table does not
    declare fails validation: ``.qs`` then keeps the default order, and a view that checks
    ``is_valid()`` refuses the request. A key in ``reversed_keys`` orders its field the other way
    round: a stored rank where the smaller value means more, such as a severity, still sorts
    "descending" from most to least. A key in ``computed_keys`` is accepted but not ordered here:
    its value is computed per row when read, and the view orders the rows by it.
    """

    def __init__(
        self,
        *args,
        fields: tuple[tuple[str, str], ...],
        reversed_keys: tuple[str, ...] = (),
        computed_keys: tuple[str, ...] = (),
        **kwargs,
    ):
        self.keys = (*(key for _field, key in fields), *computed_keys)
        self.reversed_keys = frozenset(reversed_keys)
        self.computed_keys = frozenset(computed_keys)
        # django-filter keys its map by model field, which would keep one key per field.
        super().__init__(*args, fields={key: key for key in self.keys}, **kwargs)
        self.param_map = {key: field for field, key in fields}

    def get_ordering_value(self, param: str) -> OrderBy:
        requested = RequestedOrdering.parse(param)
        descending = requested.descending != (requested.key in self.reversed_keys)
        column = F(self.param_map[requested.key])
        return column.desc(nulls_last=True) if descending else column.asc(nulls_last=True)

    def filter(self, qs, value):
        if value in EMPTY_VALUES:
            return qs
        ordering = [
            self.get_ordering_value(param)
            for param in value
            if param and RequestedOrdering.parse(param).key not in self.computed_keys
        ]
        return qs.order_by(*ordering, *qs.query.order_by, "-pk")
