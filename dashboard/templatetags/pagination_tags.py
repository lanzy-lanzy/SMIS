from django import template

register = template.Library()


@register.filter
def elided_page_range(page_obj):
    """Return a compact elided page range (e.g. 1, 2, '…', 17) for a Django Page."""
    return list(
        page_obj.paginator.get_elided_page_range(
            page_obj.number, on_each_side=1, on_ends=1
        )
    )
