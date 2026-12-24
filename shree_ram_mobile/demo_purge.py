"""Delete cancelled demo records through standard Frappe document deletion."""

import frappe

from shree_ram_mobile.demo_cleanup import _build_plan, _demo_imeis
from shree_ram_mobile.demo_data import MODELS
from shree_ram_mobile.services.stock import _settings


def execute(dry_run=True, confirm_site=None):
    """Preview demo records or delete them with explicit site confirmation."""
    site = frappe.local.site
    if dry_run is not True and (dry_run is not False or confirm_site != site):
        frappe.throw("To delete demo records, pass dry_run=False and confirm the exact site name.")
    with frappe.cache.lock(f"srm-demo-data:{site}", timeout=1800, blocking_timeout=1):
        records, serial_links, payments_to_cancel = _deletion_plan()
        blockers = _ledger_blockers(records)
        retained = {}
        if dry_run is False:
            if blockers:
                frappe.throw(" ".join(blockers))
            try:
                for payment in payments_to_cancel:
                    payment.cancel()
                for name, links in serial_links.items():
                    frappe.db.set_value("Serial No", name, links)
                for doctype, names in records.items():
                    for name in names:
                        if doctype in ("Item", "Customer", "Supplier", "Brand", "Account"):
                            frappe.db.savepoint("srm_demo_master")
                            try:
                                frappe.delete_doc(doctype, name, ignore_missing=False)
                            except frappe.LinkExistsError:
                                frappe.db.rollback(save_point="srm_demo_master")
                                retained.setdefault(doctype, []).append(name)
                        else:
                            frappe.delete_doc(doctype, name, ignore_missing=False)
            except Exception:
                frappe.db.rollback()
                raise
        return {"site": site, "status": "preview" if dry_run else "deleted",
                "records": records, "blockers": blockers, "retained_linked_masters": retained,
                "payments_to_cancel": [payment.name for payment in payments_to_cancel]}


def _deletion_plan():
    invoices = [invoice for invoice, _ in _build_plan(include_cancelled=True)]
    targets = {(invoice.doctype, invoice.name) for invoice in invoices}
    sales = [doc for doc in invoices if doc.doctype == "Sales Invoice"]
    purchases = [doc for doc in invoices if doc.doctype == "Purchase Invoice"]
    company = _settings().company
    items = {f"SRM Demo {model}" for model in MODELS}
    serials = frappe.get_all(
        "Serial No", filters={"name": ["in", _demo_imeis()]},
        fields=["name", "item_code", "warehouse", "status", "reference_doctype", "reference_name",
                "custom_purchase_invoice", "custom_sales_invoice"],
    )
    serial_links = {}
    for serial in serials:
        if serial.item_code not in items or serial.warehouse or serial.status == "Delivered":
            frappe.throw(f"Serial No {serial.name} is not a cancelled demo device.")
        links = _verified_serial_links(serial, targets)
        if links:
            serial_links[serial.name] = links
    payments, payments_to_cancel = _demo_payments(sales)
    records = {
        "SRM Phone Movement": frappe.get_all("SRM Phone Movement",
                                             filters={"imei": ["in", _demo_imeis()]}, pluck="name"),
        "Sales Invoice": [doc.name for doc in sales],
        "Purchase Invoice": [doc.name for doc in purchases],
        "Payment Entry": payments,
        "Serial No": [row.name for row in serials],
        "Item": frappe.get_all("Item", filters={"name": ["in", sorted(items)],
                                                 "brand": "SRM Demo", "custom_is_used_phone": 1}, pluck="name"),
        "Customer": sorted({doc.customer for doc in sales}),
        "Supplier": sorted({doc.supplier for doc in purchases}),
        "Brand": frappe.get_all("Brand", filters={"name": "SRM Demo"}, pluck="name"),
        "Account": frappe.get_all("Account", filters={"company": company, "account_name": "SRM Demo Bank",
                                                      "is_group": 0, "account_type": "Bank"}, pluck="name"),
    }
    return records, serial_links, payments_to_cancel


def _verified_serial_links(serial, targets):
    links = {}
    for field, doctype in (("custom_purchase_invoice", "Purchase Invoice"),
                           ("custom_sales_invoice", "Sales Invoice"),
                           ("reference_name", serial.reference_doctype)):
        name = serial.get(field)
        if name:
            if (doctype, name) not in targets:
                frappe.throw(f"Serial No {serial.name} links to a document outside the purge.")
            links[field] = None
            if field == "reference_name":
                links["reference_doctype"] = None
    return links


def _demo_payments(sales):
    invoices = {invoice.name: invoice for invoice in sales}
    expected = {}
    for invoice in sales:
        expected[f"SRM-{invoice.name}"] = invoice
        for row in invoice.get("custom_srm_split_payments") or []:
            if row.mode in ("Cash", "UPI", "Card", "Bank"):
                expected[f"SRM-{invoice.name}-{row.idx}"] = invoice
    if not sales:
        return [], []
    references = frappe.get_all("Payment Entry Reference", filters={
        "reference_doctype": "Sales Invoice", "reference_name": ["in", [doc.name for doc in sales]],
    }, pluck="parent")
    numbers = frappe.get_all("Payment Entry", filters={"reference_no": ["in", list(expected)]},
                              pluck="name") if expected else []
    names = sorted(set(references) | set(numbers))
    submitted = []
    for name in names:
        payment = frappe.get_doc("Payment Entry", name)
        invoice = expected.get(payment.reference_no)
        if not invoice and payment.references:
            invoice = invoices.get(payment.references[0].reference_name)
        if (not invoice or payment.company != invoice.company
                or payment.party_type != "Customer" or payment.party != invoice.customer
                or any(ref.reference_doctype != "Sales Invoice" or ref.reference_name != invoice.name
                       for ref in payment.references)):
            frappe.throw(f"Payment Entry {name} cannot be matched exclusively to a demo sale.")
        if payment.docstatus == 1:
            submitted.append(payment)
    return names, submitted


def _ledger_blockers(records):
    if not any(records[kind] for kind in ("Sales Invoice", "Purchase Invoice", "Payment Entry")):
        return []
    if frappe.db.get_single_value("Accounts Settings", "enable_immutable_ledger"):
        return ["ERPNext blocks deletion of cancelled transactions with Immutable Ledger enabled."]
    if not frappe.db.get_single_value("Accounts Settings", "delete_linked_ledger_entries"):
        return ["ERPNext is configured to retain linked ledger entries. Review this setting with your accountant before purging."]
    return []
