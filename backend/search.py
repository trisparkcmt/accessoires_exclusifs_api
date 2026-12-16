"""Accent and whitespace tolerant database search helpers."""
import re
import unicodedata
from itertools import count

from django.db.models import CharField, F, Func, Q
from django.db.models.functions import Lower
from django.db.backends.signals import connection_created
from rest_framework.filters import SearchFilter


def normalize_search_text(value):
    value = unicodedata.normalize('NFKD', str(value or '').casefold())
    value = ''.join(char for char in value if not unicodedata.combining(char))
    return re.sub(r'\s+', ' ', value).strip()


class Unaccent(Func):
    function = 'unaccent'
    output_field = CharField()


def _register_sqlite_unaccent(sender, connection, **kwargs):
    if connection.vendor == 'sqlite' and connection.connection is not None:
        connection.connection.create_function('unaccent', 1, normalize_search_text, deterministic=True)


connection_created.connect(_register_sqlite_unaccent, dispatch_uid='backend.sqlite_unaccent')
_SEARCH_ALIAS_IDS = count()


class AccentInsensitiveSearchFilter(SearchFilter):
    """DRF search over unaccented, lowercase fields; every term must match."""

    def filter_queryset(self, request, queryset, view):
        search_fields = self.get_search_fields(view, request)
        search_terms = self.get_search_terms(request)
        if not search_fields or not search_terms:
            return queryset

        aliases = {}
        alias_specs = []
        for index, raw_field in enumerate(search_fields):
            field = raw_field
            prefix = field[0] if field and field[0] in self.lookup_prefixes else ''
            if prefix:
                field = field[1:]
            lookup = {'^': 'startswith', '=': 'exact'}.get(prefix, 'contains')
            alias = f'_accent_search_{index}'
            aliases[alias] = Unaccent(Lower(F(field)))
            alias_specs.append((alias, lookup))

        queryset = queryset.alias(**aliases)
        for raw_term in search_terms:
            term = normalize_search_text(raw_term)
            if not term:
                continue
            term_query = Q()
            for alias, lookup in alias_specs:
                term_query |= Q(**{f'{alias}__{lookup}': term})
            queryset = queryset.filter(term_query)
        return queryset.distinct()


def filter_accent_search(queryset, query, fields):
    """Filter a queryset by all query words across any of the given text fields."""
    terms = normalize_search_text(query).split()
    if not terms:
        return queryset
    alias_prefix = f'_manual_accent_search_{next(_SEARCH_ALIAS_IDS)}'
    aliases = {f'{alias_prefix}_{i}': Unaccent(Lower(F(field))) for i, field in enumerate(fields)}
    queryset = queryset.alias(**aliases)
    for term in terms:
        condition = Q()
        for alias in aliases:
            condition |= Q(**{f'{alias}__contains': term})
        queryset = queryset.filter(condition)
    return queryset.distinct()
