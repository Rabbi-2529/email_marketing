"""Server-side DataTables: paging, search and sorting happen in the database."""

from dataclasses import dataclass, field

from django.db.models import Q
from django.http import JsonResponse
from django.template.response import TemplateResponse
from django.utils.html import conditional_escape
from django.views import View

MAX_ROWS = 100


@dataclass(frozen=True)
class Column:
    label: str
    order_by: tuple = ()
    search: tuple = field(default=())
    select_all: bool = False


class TableView(View):
    """GET shows the page. The table on it calls the same address with `draw`."""

    template_name = None
    columns = ()
    default_order = ("-pk",)

    def get_queryset(self):
        raise NotImplementedError

    def row(self, obj):
        """One cell per column. Plain text is escaped; use format_html for markup."""
        raise NotImplementedError

    def get_page(self, queryset):
        """Extra details for the rows shown, added after counting so the count stays fast."""
        return queryset

    def get_context(self):
        return {}

    def filter(self, name):
        """A choice made in the filters above the table."""
        return self.request.GET.get(name, "").strip()

    def get(self, request):
        if "draw" in request.GET:
            return self.table_data(request.GET)
        return TemplateResponse(
            request, self.template_name, {"columns": self.columns, **self.get_context()}
        )

    def table_data(self, params):
        queryset = self.get_queryset()
        total = queryset.count()
        term = params.get("search[value]", "").strip()
        lookups = [lookup for column in self.columns for lookup in column.search]
        if term and lookups:
            match = Q()
            for lookup in lookups:
                match |= Q(**{f"{lookup}__icontains": term})
            queryset = queryset.filter(match)
        found = queryset.count() if term else total
        start = max(_int(params.get("start"), 0), 0)
        length = min(max(_int(params.get("length"), 25), 1), MAX_ROWS)
        rows = self.get_page(queryset).order_by(*self.ordering(params))[start : start + length]
        return JsonResponse(
            {
                "draw": _int(params.get("draw"), 0),
                "recordsTotal": total,
                "recordsFiltered": found,
                "data": [[conditional_escape(cell) for cell in self.row(obj)] for obj in rows],
            }
        )

    def ordering(self, params):
        index = _int(params.get("order[0][column]"), -1)
        if not 0 <= index < len(self.columns) or not self.columns[index].order_by:
            return self.default_order
        prefix = "-" if params.get("order[0][dir]") == "desc" else ""
        return [*(prefix + name for name in self.columns[index].order_by), *self.default_order]


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
