"""Adapter registry. Site-specific adapters first; the generic adapter catches everything else.

To support a new site, subclass :class:`WebsiteAdapter` and add it to ``ADAPTERS``.
Nothing else in the application needs to change.
"""

from __future__ import annotations

from .archive_org import ArchiveOrgAdapter
from .base import BookPlan, WebContext, WebsiteAdapter
from .generic import GenericAdapter
from .gutenberg import GutenbergAdapter

ADAPTERS: list[WebsiteAdapter] = [GutenbergAdapter(), ArchiveOrgAdapter(), GenericAdapter()]


def adapter_for(url: str, name: str | None = None) -> WebsiteAdapter:
    if name:
        for a in ADAPTERS:
            if a.name == name:
                return a
    for a in ADAPTERS:
        if a.detect(url):
            return a
    return ADAPTERS[-1]


__all__ = ["ADAPTERS", "BookPlan", "WebContext", "WebsiteAdapter", "adapter_for"]
