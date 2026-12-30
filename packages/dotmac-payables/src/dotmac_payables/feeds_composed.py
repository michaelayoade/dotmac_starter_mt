"""The payables module composed to take part in the flows between applications.

A file of its own, which imports no other module: each link to the integrator is
named by a text and its flow stays in ``supplier_feed``, ``contractor_feed``,
``invoice_feed`` or ``invoice_files``, so this loads without the integrator.
``base`` is the payables module as the application composes it.
"""

from __future__ import annotations

from dataclasses import replace

from dotmac_kernel.modules import LinkRef, ModuleManifest


def _composed(base: ModuleManifest, link: str, *also: str) -> ModuleManifest:
    joined = LinkRef(f"dotmac_payables.{link}", ("payables", "integration", *also))
    return replace(base, links=(*base.links, joined))


def with_suppliers(base: ModuleManifest) -> ModuleManifest:
    """Receives the suppliers another application keeps."""
    return _composed(base, "supplier_feed:module")


def with_contractor_work(base: ModuleManifest) -> ModuleManifest:
    """This application pays: it receives the lines of the visits."""
    return _composed(base, "contractor_feed:work_link")


def with_contractor_answers(base: ModuleManifest) -> ModuleManifest:
    """This application has the visits: it receives what finance did."""
    return _composed(base, "contractor_feed:answers_link")


def with_contractor_invoices(base: ModuleManifest) -> ModuleManifest:
    """This application pays: it receives the invoices and their files."""
    return _composed(base, "invoice_files:invoices_link", "files")


def with_contractor_invoice_answers(base: ModuleManifest) -> ModuleManifest:
    """This application enters the invoices: it receives what finance did."""
    return _composed(base, "invoice_feed:answers_link")


__all__ = [
    "with_contractor_answers",
    "with_contractor_invoice_answers",
    "with_contractor_invoices",
    "with_contractor_work",
    "with_suppliers",
]
