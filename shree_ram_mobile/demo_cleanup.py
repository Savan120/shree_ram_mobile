"""Preview or cancel synthetic transactions created by demo_data.seed."""

import frappe

from shree_ram_mobile.demo_data import MODELS, MONTHS, _imei
from shree_ram_mobile.services.stock import _settings

INVOICE_TYPES = {"IN": "Purchase Invoice", "OUT": "Sales Invoice"}


def execute(dry_run=True, confirm_site=None):
    """Remove demo transactions from mobile views while keeping ERPNext audit records."""
    site = frappe.local.site
    if dry_run is not True and (dry_run is not False or confirm_site != site):
        frappe.throw("To cancel demo transactions, pass dry_run=False and confirm the exact site name.")
    with frappe.cache.lock(f"srm-demo-data:{site}", timeout=1800, blocking_timeout=1):
        plan = _build_plan() if dry_run else _cancel_with_retry()
        return {
            "site": site,
            "status": "preview" if dry_run else "cancelled",
            "invoices": [{"doctype": invoice.doctype, "name": invoice.name,
                          "payment_entries": [payment.name for payment in payments]}
                         for invoice, payments in plan],
        }


def _cancel_with_retry():
    for attempt in range(3):
        try:
            plan = _build_plan()
            for invoice, payments in plan:
                _clear_demo_payment_links(invoice, payments)
                for payment in payments:
                    payment.reload().cancel()
                invoice.reload().cancel()
            _verify_hidden()
            return plan
        except frappe.QueryDeadlockError:
            # MariaDB can discard the entire transaction, including its savepoints.
            frappe.db.rollback()
            if attempt == 2:
                frappe.throw("Stock changed during cleanup. Pause stock activity and rerun cleanup.")
        except Exception:
            frappe.db.rollback()
            raise


def _clear_demo_payment_links(invoice, payments):
    names = {payment.name for payment in payments}
    if not names or invoice.doctype != "Sales Invoice":
        return
    # Clear only the backlinks to payments validated by _linked_payments.
    for row in invoice.get("custom_srm_split_payments") or []:
        if row.payment_entry in names:
            frappe.db.set_value("SRM Sale Payment", row.name, "payment_entry", None)


def _build_plan(include_cancelled=False):
    company = _settings().company
    imeis = _demo_imeis()
    movements = frappe.get_all(
        "SRM Phone Movement", filters={"imei": ["in", imeis]},
        fields=["imei", "movement", "item", "party", "voucher_type", "voucher_no"],
        order_by="moved_on desc, creation desc",
    )
    items = {f"SRM Demo {model}" for model in MODELS}
    invoices = set()
    plan = []
    for row in movements:
        kind = INVOICE_TYPES.get(row.movement)
        party_prefix = "SRM Demo Supplier " if row.movement == "IN" else "SRM Demo Customer "
        if not kind or row.voucher_type != kind or row.item not in items or not (row.party or "").startswith(party_prefix):
            frappe.throw(f"IMEI {row.imei} has a movement outside the demo dataset. Review it before cleanup.")
        key = (kind, row.voucher_no)
        if key in invoices:
            continue
        invoice = frappe.get_doc(*key)
        _validate_invoice(invoice, row, company)
        invoices.add(key)
        if invoice.docstatus == 1:
            if include_cancelled:
                frappe.throw(f"Cancel demo invoice {invoice.name} before purging.")
            plan.append((invoice, _linked_payments(invoice)))
        elif include_cancelled:
            if invoice.docstatus != 2:
                frappe.throw(f"Demo invoice {invoice.name} must be cancelled before purging.")
            plan.append((invoice, []))
    _check_other_stock_documents(imeis, invoices)
    return plan


def _validate_invoice(invoice, row, company):
    party = invoice.supplier_name if invoice.doctype == "Purchase Invoice" else invoice.customer_name
    if (
        invoice.company != company or not invoice.get("custom_from_mobile_app")
        or invoice.is_return or party != row.party or len(invoice.items) != 1
        or invoice.items[0].item_code != row.item
        or (invoice.items[0].serial_no or "").strip() != row.imei
    ):
        frappe.throw(f"Invoice {invoice.name} does not match the demo movement. Review it before cleanup.")
    if frappe.db.exists(invoice.doctype, {"return_against": invoice.name, "docstatus": ["<", 2]}):
        frappe.throw(f"Invoice {invoice.name} has a return. Review it before cleanup.")


def _linked_payments(invoice):
    split_payments = invoice.get("custom_srm_split_payments") or []
    registered = {row.payment_entry for row in split_payments if row.payment_entry}
    linked = set(frappe.get_all(
        "Payment Entry Reference",
        filters={"reference_doctype": invoice.doctype, "reference_name": invoice.name, "docstatus": 1},
        pluck="parent",
    ))
    if linked - registered:
        frappe.throw(f"Invoice {invoice.name} has a payment outside the demo dataset. Review it before cleanup.")
    payments = []
    for name in sorted(linked):
        payment = frappe.get_doc("Payment Entry", name)
        if payment.company != invoice.company or any(
            ref.reference_doctype != invoice.doctype or ref.reference_name != invoice.name
            for ref in payment.references
        ):
            frappe.throw(f"Payment {name} covers records outside this demo invoice. Review it before cleanup.")
        payments.append(payment)
    return payments


def _check_other_stock_documents(imeis, invoices):
    entry = frappe.qb.DocType("Serial and Batch Entry")
    bundle = frappe.qb.DocType("Serial and Batch Bundle")
    rows = (
        frappe.qb.from_(entry).join(bundle).on(entry.parent == bundle.name)
        .select(bundle.voucher_type, bundle.voucher_no)
        .where(entry.serial_no.isin(imeis) & (bundle.docstatus == 1) & (bundle.is_cancelled == 0))
        .distinct()
    ).run()
    if any(tuple(row) not in invoices for row in rows):
        frappe.throw("A demo IMEI is referenced by another stock transaction. Review it before cleanup.")


def _verify_hidden():
    remaining = frappe.get_all("Serial No", filters={"name": ["in", _demo_imeis()]},
                               fields=["status", "warehouse"])
    if any(row.status == "Delivered" or (row.status == "Active" and row.warehouse) for row in remaining):
        frappe.throw("A demo phone is still visible in mobile stock. Cleanup was rolled back.")


def _demo_imeis():
    return [_imei(index) for index in range(MONTHS * 2)]
