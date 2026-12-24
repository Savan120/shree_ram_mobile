import re
from contextlib import contextmanager
from urllib.parse import urlparse

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.controllers.accounts_controller import get_taxes_and_charges
from frappe.utils import add_days, flt, now, nowdate
from frappe.utils.file_manager import save_file

from shree_ram_mobile.services.images import IMAGE_HOSTS, prepare_customer_photo, save_model_image, save_phone_photo
from shree_ram_mobile.utils import bounded_int, clean_imei, clean_text, positive_amount

IN_FIELDS = {
    "custom_purchase_price": 0,
    "custom_seller_name": "",
    "custom_seller_phone": "",
    "custom_purchase_invoice": "",
}
OUT_FIELDS = {
    "custom_customer_photo": "",
    "custom_sold_price": 0,
    "custom_customer_name": "",
    "custom_customer_phone": "",
    "custom_payment_mode": "",
    "custom_out_date": None,
    "custom_sales_invoice": "",
}
PAID_PAYMENT_MODES = {"Cash", "UPI", "Card", "Bank"}
OUTSTANDING_PAYMENT_MODES = {"Finance", "Credit"}
SALE_PAYMENT_MODES = PAID_PAYMENT_MODES | OUTSTANDING_PAYMENT_MODES


@contextmanager
def erpnext_access():
    user = frappe.session.user

    def switch(name):
        frappe.session.user = name
        frappe.local.role_permissions = {}
        frappe.local.user_perms = None

    switch("Administrator")
    try:
        yield user
    finally:
        switch(user)


def stock_in_phone(data):
    with erpnext_access() as user:
        return _stock_in(data, user)


def _stock_in(data, user, *, posting=None, settings=None):
    values = _validate_stock_in(data)
    settings = settings if settings is not None else _settings()
    _validate_imei_availability(values.imei, values.imei2, values.model)
    item = _get_or_create_item(values, settings)
    photo = save_phone_photo(values.photo, values.imei) if values.photo else None
    invoice = _make_purchase_invoice(values, settings, item.name, posting=posting)
    _set_invoice_owner("Purchase Invoice", invoice.name, user)
    serial = frappe.get_doc("Serial No", values.imei)
    serial_values = {
        "custom_imei_2": values.imei2,
        "custom_ram": values.ram,
        "custom_storage": values.storage,
        "custom_colour": values.colour,
        "custom_phone_condition": values.phone_condition,
        "custom_battery_health": values.battery_health,
        "custom_selling_price": values.selling_price,
        "custom_photo": photo or "",
        "custom_phone_notes": values.notes,
        "custom_purchase_price": values.purchase_price,
        "custom_seller_name": values.seller_name,
        "custom_seller_phone": values.seller_phone,
        "custom_in_date": invoice.posting_date,
        "custom_purchase_invoice": invoice.name,
        **OUT_FIELDS,
    }
    frappe.db.set_value("Serial No", serial.name, serial_values, update_modified=True)
    _add_movement(
        serial.name,
        "IN",
        item.name,
        values.seller_name,
        values.seller_phone,
        values.purchase_price,
        values.purchase_price,
        "Purchase Invoice",
        invoice.name,
        posting=posting,
    )
    return serial.name


def stock_out_phone(data):
    with erpnext_access() as user:
        return _stock_out(data, user)


def _stock_out(data, user, *, posting=None, settings=None):
    values = _validate_stock_out(data)
    photo_content = prepare_customer_photo(values.customer_photo)
    settings = settings if settings is not None else _settings()
    serial_name = _find_serial(values.imei)
    if not serial_name:
        frappe.throw("This phone is not in the stock list.")
    locked = frappe.qb.get_query(
        "Serial No",
        fields=["name", "item_code", "status", "warehouse", "custom_purchase_price"],
        filters={"name": serial_name},
        for_update=True,
    ).run(as_dict=True)
    if not locked or locked[0].status != "Active" or not locked[0].warehouse:
        frappe.throw("This phone is already sold.")
    serial = locked[0]
    invoice = _make_sales_invoice(values, settings, serial.item_code, serial.name, posting=posting)
    photo_url = ""
    if photo_content:
        photo_url = save_file(
            f"customer-{frappe.generate_hash(length=24)}.jpg",
            photo_content, "Sales Invoice", invoice.name, is_private=1,
            df="custom_srm_customer_photo",
        ).file_url
        frappe.db.set_value("Sales Invoice", invoice.name, "custom_srm_customer_photo", photo_url)
    _set_invoice_owner("Sales Invoice", invoice.name, user)
    frappe.db.set_value(
        "Serial No",
        serial.name,
        {
            "custom_sold_price": values.sold_price,
            "custom_customer_name": values.customer_name,
            "custom_customer_phone": values.customer_phone,
            "custom_customer_photo": photo_url,
            "custom_payment_mode": values.payment_mode,
            "custom_out_date": invoice.posting_date,
            "custom_sales_invoice": invoice.name,
        },
        update_modified=True,
    )
    _add_movement(
        serial.name,
        "OUT",
        serial.item_code,
        values.customer_name,
        values.customer_phone,
        values.sold_price,
        serial.custom_purchase_price,
        "Sales Invoice",
        invoice.name,
        posting=posting,
    )
    return serial.name


def on_purchase_cancel(doc, method=None):
    frappe.db.set_value(
        "SRM Phone Movement",
        {"voucher_type": "Purchase Invoice", "voucher_no": doc.name},
        "cancelled",
        1,
    )


def on_sales_cancel(doc, method=None):
    frappe.db.set_value(
        "SRM Phone Movement",
        {"voucher_type": "Sales Invoice", "voucher_no": doc.name},
        "cancelled",
        1,
    )
    for row in doc.items:
        for imei in (row.serial_no or "").splitlines():
            if frappe.db.exists("Serial No", imei):
                frappe.db.set_value("Serial No", imei, OUT_FIELDS, update_modified=True)


def _settings():
    settings = frappe.get_single("SRM Settings")
    if not settings.company or not settings.warehouse:
        frappe.throw("Please complete SRM Settings first.")
    return settings


def _validate_stock_in(data):
    values = frappe._dict(data)
    values.imei = clean_imei(values.imei)
    values.imei2 = clean_imei(values.imei2, required=False)
    if values.imei2 and values.imei == values.imei2:
        frappe.throw("IMEI 1 and IMEI 2 cannot be the same.")
    values.model = clean_text(values.model, "Model")
    if not values.model:
        frappe.throw("Model is required.")
    values.brand = clean_text(values.brand or values.model.split()[0], "Brand")
    for fieldname, label in (
        ("ram", "RAM"),
        ("storage", "Storage"),
        ("colour", "Colour"),
        ("seller_name", "Seller name"),
        ("seller_phone", "Seller mobile"),
    ):
        values[fieldname] = clean_text(values.get(fieldname), label)
    values.notes = clean_text(values.notes, "Notes", 1000)
    if not values.seller_name:
        frappe.throw("Seller name is required.")
    values.phone_condition = clean_text(values.phone_condition or "Good", "Condition")
    if values.phone_condition not in ("Like New", "Good", "Fair"):
        frappe.throw("Phone condition is not correct.")
    values.battery_health = bounded_int(values.battery_health, "Battery health", 0, 100)
    values.purchase_price = positive_amount(values.purchase_price, "Purchase price")
    values.selling_price = positive_amount(values.selling_price, "Selling price")
    values.payment_mode = clean_text(values.payment_mode, "Payment mode")
    if values.payment_mode not in ("Cash", "UPI", "Bank"):
        frappe.throw("Payment mode is not correct.")
    values.image_credit = clean_text(values.image_credit, "Image credit", 500)
    values.image_url = clean_text(values.image_url, "Image URL", 1000)
    if values.image_url:
        parsed = urlparse(values.image_url)
        if parsed.scheme != "https" or parsed.hostname not in IMAGE_HOSTS:
            frappe.throw("The model photo website is not allowed.")
    return values


def _validate_stock_out(data):
    values = frappe._dict(data)
    values.imei = clean_imei(values.imei)
    values.sold_price = positive_amount(values.sold_price, "Sold price")
    values.proof_type = clean_text(values.proof_type, "Government proof")
    values.proof_type, values.proof_number = _validate_government_proof(
        values.proof_type, values.proof_number
    )
    values.payments = _validate_sale_payments(values, values.sold_price)
    values.payment_mode = _payment_summary(values.payments)
    values.customer_name = clean_text(values.customer_name, "Customer name")
    values.customer_phone = clean_text(values.customer_phone, "Customer mobile")
    if not values.customer_name:
        frappe.throw("Customer name is required.")
    return values


def _validate_government_proof(proof_type, proof_number):
    proof_type = proof_type.title()
    if proof_type not in ("Pan", "Aadhaar"):
        frappe.throw("Select PAN or Aadhaar as the government proof.")
    proof_type = "PAN" if proof_type == "Pan" else proof_type
    number = re.sub(r"\s", "", str(proof_number or "")).upper()
    if proof_type == "PAN" and not re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", number):
        frappe.throw("PAN number is not correct.")
    if proof_type == "Aadhaar" and not re.fullmatch(r"[0-9]{12}", number):
        frappe.throw("Aadhaar number must contain 12 digits.")
    return proof_type, number


def _validate_sale_payments(values, sold_price):
    payments = values.get("payments") or values.get("payment_splits")
    if not payments:
        mode = clean_text(values.get("payment_mode"), "Payment mode")
        payments = [{"mode": mode, "amount": sold_price}]
    if not isinstance(payments, list) or not payments:
        frappe.throw("Add at least one payment.")
    validated = []
    for index, payment in enumerate(payments, start=1):
        payment = frappe._dict(payment)
        mode = clean_text(payment.mode, f"Payment mode on row {index}")
        if mode not in SALE_PAYMENT_MODES:
            frappe.throw(f"Payment mode on row {index} is not correct.")
        amount = positive_amount(payment.amount, f"Payment amount on row {index}")
        validated.append(
            frappe._dict(
                mode=mode,
                amount=amount,
                reference_no=clean_text(payment.get("reference_no"), "Payment reference"),
            )
        )
    if abs(sum(payment.amount for payment in validated) - sold_price) > 0.005:
        frappe.throw("Split payment total must be equal to the sold price.")
    return validated


def _payment_summary(payments):
    return ", ".join(f"{payment.mode}: {payment.amount:.2f}" for payment in payments)


def _validate_imei_availability(imei, imei2, model):
    serial = frappe.qb.DocType("Serial No")
    values = [value for value in (imei, imei2) if value]
    conflicts = (
        frappe.qb.from_(serial)
        .select(serial.name, serial.item_code, serial.status, serial.warehouse)
        .where(serial.name.isin(values) | serial.custom_imei_2.isin(values))
    ).run(as_dict=True)
    for serial in conflicts:
        if serial.name == imei:
            if serial.item_code.casefold() != model.casefold():
                frappe.throw(
                    f"This IMEI was saved earlier as {serial.item_code}. Use the same model name."
                )
            if serial.status == "Active" and serial.warehouse:
                frappe.throw("This IMEI is already in stock.")
        else:
            frappe.throw("This IMEI belongs to another phone.")


def _find_serial(imei):
    return frappe.db.get_value("Serial No", imei, "name") or frappe.db.get_value(
        "Serial No", {"custom_imei_2": imei}, "name"
    )


def _get_or_create_item(values, settings):
    if frappe.db.exists("Item", values.model):
        item = frappe.get_doc("Item", values.model)
        if not item.custom_is_used_phone:
            frappe.throw("This model name is already used by another Item.")
        return item
    if not frappe.db.exists("Brand", values.brand):
        frappe.get_doc({"doctype": "Brand", "brand": values.brand}).insert(
            ignore_permissions=True
        )
    item_values = {
        "doctype": "Item",
        "item_code": values.model,
        "item_name": values.model,
        "item_group": settings.item_group,
        "brand": values.brand,
        "stock_uom": "Nos",
        "is_stock_item": 1,
        "has_serial_no": 1,
        "custom_is_used_phone": 1,
        "custom_image_credit": values.image_credit,
    }
    if frappe.get_meta("Item").has_field("gst_hsn_code"):
        item_values["gst_hsn_code"] = "85171300"
    item = frappe.get_doc(item_values)
    if values.image_url:
        try:
            item.image = save_model_image(values.image_url, values.model)
        except frappe.ValidationError:
            raise
        except Exception:
            frappe.log_error(title=f"SRM model image failed for {values.model}")
    item.insert(ignore_permissions=True)
    return item


def _payment_row(settings, mode):
    row = next((row for row in settings.payment_accounts if row.mode == mode), None)
    if not row or not row.account:
        frappe.throw(f"Please set the {mode} account in SRM Settings.")
    return row


def _apply_taxes(doc, template_doctype, template):
    """Add the tax rows of the template, as part of the price typed in the app.

    ERPNext does not copy the rows by itself for invoices made in code. The price in the
    app is what the customer pays, so the tax is taken out of it and not added on top.
    """
    if not template:
        return
    doc.taxes_and_charges = template
    for row in get_taxes_and_charges(template_doctype, template):
        if row.get("charge_type") == "Actual":
            frappe.throw("The tax template in SRM Settings cannot have a fixed amount row.")
        doc.append("taxes", {**row, "included_in_print_rate": 1})


def _make_purchase_invoice(values, settings, item_code, *, posting=None):
    payment = _payment_row(settings, values.payment_mode)
    supplier = _get_or_create_party("Supplier", values.seller_name, values.seller_phone)
    posting_date = posting.date() if posting else nowdate()
    doc = frappe.get_doc(
        {
            "doctype": "Purchase Invoice",
            "company": settings.company,
            "supplier": supplier,
            "posting_date": posting_date,
            "due_date": posting_date,
            "update_stock": 1,
            "disable_rounded_total": 1,
            "is_paid": 1,
            "mode_of_payment": payment.mode_of_payment,
            "cash_bank_account": payment.account,
            "bill_no": f"SRM-{values.imei}-{frappe.generate_hash(length=6)}",
            "bill_date": posting_date,
            "set_warehouse": settings.warehouse,
            "custom_from_mobile_app": 1,
            "items": [
                {
                    "item_code": item_code,
                    "qty": 1,
                    "rate": values.purchase_price,
                    "warehouse": settings.warehouse,
                    "use_serial_batch_fields": 1,
                    "serial_no": values.imei,
                }
            ],
        }
    )
    if posting:
        doc.set_posting_time = 1
        doc.posting_time = posting.time()
    _apply_taxes(doc, "Purchase Taxes and Charges Template", settings.purchase_tax_template)
    doc.insert(ignore_permissions=True)
    doc.paid_amount = doc.rounded_total or doc.grand_total
    doc.save(ignore_permissions=True)
    doc.flags.ignore_permissions = True
    doc.submit()
    return doc


def _make_sales_invoice(values, settings, item_code, imei, *, posting=None):
    customer = _get_or_create_party("Customer", values.customer_name, values.customer_phone)
    posting_date = posting.date() if posting else nowdate()
    has_credit = any(payment.mode == "Credit" for payment in values.payments)
    follow_up_date = (
        add_days(posting_date, settings.credit_follow_up_days or 30) if has_credit else None
    )
    doc = frappe.get_doc(
        {
            "doctype": "Sales Invoice",
            "company": settings.company,
            "customer": customer,
            "posting_date": posting_date,
            "due_date": follow_up_date or posting_date,
            "update_stock": 1,
            "disable_rounded_total": 1,
            "set_warehouse": settings.warehouse,
            "custom_from_mobile_app": 1,
            "custom_srm_proof_type": values.proof_type,
            "custom_srm_proof_number": values.proof_number,
            "custom_srm_payment_summary": values.payment_mode,
            "custom_srm_credit_follow_up_date": follow_up_date,
            "custom_srm_split_payments": [
                {
                    "mode": payment.mode,
                    "amount": payment.amount,
                    "reference_no": payment.reference_no,
                }
                for payment in values.payments
            ],
            "items": [
                {
                    "item_code": item_code,
                    "qty": 1,
                    "rate": values.sold_price,
                    "warehouse": settings.warehouse,
                    "use_serial_batch_fields": 1,
                    "serial_no": imei,
                }
            ],
        }
    )
    if posting:
        doc.set_posting_time = 1
        doc.posting_time = posting.time()
    _apply_taxes(doc, "Sales Taxes and Charges Template", settings.sales_tax_template)
    doc.insert(ignore_permissions=True)
    doc.flags.ignore_permissions = True
    doc.submit()
    for row in doc.custom_srm_split_payments:
        if row.mode not in PAID_PAYMENT_MODES:
            continue
        payment = _payment_row(settings, row.mode)
        old_ignore = getattr(frappe.flags, "ignore_permissions", False)
        frappe.flags.ignore_permissions = True
        try:
            entry = get_payment_entry(
                "Sales Invoice",
                doc.name,
                party_amount=row.amount,
                bank_account=payment.account,
                bank_amount=row.amount,
            )
            entry.mode_of_payment = payment.mode_of_payment
            entry.reference_no = row.reference_no or f"SRM-{doc.name}-{row.idx}"
            entry.reference_date = posting_date
            if posting:
                entry.posting_date = posting_date
            entry.insert(ignore_permissions=True)
            entry.flags.ignore_permissions = True
            entry.submit()
            frappe.db.set_value(
                "SRM Sale Payment", row.name, "payment_entry", entry.name, update_modified=False
            )
        finally:
            frappe.flags.ignore_permissions = old_ignore
    return doc


def _get_or_create_party(doctype, party_name, mobile_no):
    name_field = "supplier_name" if doctype == "Supplier" else "customer_name"
    mobile = _last_mobile_digits(mobile_no)
    if not mobile:
        party = frappe.db.get_value(doctype, {name_field: party_name}, "name")
        if party:
            return party
        return _create_party(doctype, name_field, party_name, mobile_no)

    if party := _find_party_by_mobile(doctype, name_field, party_name, mobile):
        return party
    existing_name = frappe.db.exists(doctype, {name_field: party_name})
    resolved_name = f"{party_name} {mobile[-4:]}" if existing_name else party_name
    if party := _find_party_by_mobile(doctype, name_field, resolved_name, mobile):
        return party
    return _create_party(doctype, name_field, resolved_name, mobile_no)


def _find_party_by_mobile(doctype, name_field, party_name, mobile):
    parties = frappe.get_all(
        doctype,
        filters={name_field: party_name},
        fields=["name", "mobile_no"],
    )
    return next(
        (party.name for party in parties if _last_mobile_digits(party.mobile_no) == mobile),
        None,
    )


def _last_mobile_digits(mobile_no):
    return re.sub(r"\D", "", str(mobile_no or ""))[-10:]


def _create_party(doctype, name_field, party_name, mobile_no):
    doc = frappe.get_doc(
        {
            "doctype": doctype,
            name_field: party_name,
            "mobile_no": mobile_no,
            f"{doctype.lower()}_type": "Individual",
        }
    )
    doc.insert(ignore_permissions=True)
    return doc.name


def _set_invoice_owner(doctype, name, user):
    frappe.db.set_value(
        doctype,
        name,
        {"owner": user, "modified_by": user},
        update_modified=False,
    )


def _add_movement(
    imei, movement, item, party, party_phone, amount, cost, voucher_type, voucher_no, *, posting=None
):
    frappe.flags.srm_api_write = True
    try:
        frappe.get_doc(
            {
                "doctype": "SRM Phone Movement",
                "imei": imei,
                "movement": movement,
                "item": item,
                "party": party,
                "party_phone": party_phone,
                "amount": amount,
                "cost": cost,
                "moved_on": posting or now(),
                "voucher_type": voucher_type,
                "voucher_no": voucher_no,
            }
        ).insert(ignore_permissions=True)
    finally:
        frappe.flags.srm_api_write = False
