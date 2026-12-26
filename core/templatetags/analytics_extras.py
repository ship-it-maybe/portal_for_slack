"""Presentation helpers for the workload reports."""

from django import template
from django.utils.translation import gettext as _

register = template.Library()


@register.filter
def duration(value):
    if value is None:
        return "—"
    try:
        seconds = int(round(float(value)))
    except (TypeError, ValueError):
        return "—"
    if seconds < 60:
        return _("%(n)s s") % {"n": seconds}
    minutes = seconds // 60
    if minutes < 60:
        return _("%(n)s min") % {"n": minutes}
    return _("%(n)s h") % {"n": f"{minutes / 60:.1f}"}


@register.filter
def pct(value):
    if value is None:
        return "—"
    try:
        return f"{float(value):.1f}%"
    except (TypeError, ValueError):
        return "—"


@register.filter
def get_item(mapping, key):
    if mapping is None:
        return None
    try:
        return mapping.get(key)
    except AttributeError:
        return None
