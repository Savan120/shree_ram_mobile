import frappe
from frappe.utils import fmt_money, nowdate


def send_credit_follow_up_emails():
    recipients = _owner_recipients()
    if not recipients:
        frappe.log_error(
            "Set Credit Follow-up Email in SRM Settings or enable a Phone Shop Owner user.",
            "SRM credit follow-up email not sent",
        )
        return {"sent": 0, "reason": "owner email missing"}

    invoices = frappe.get_all(
        "Sales Invoice",
        filters={
            "docstatus": 1,
            "custom_from_mobile_app": 1,
            "custom_srm_credit_follow_up_date": ["<=", nowdate()],
            "custom_srm_credit_follow_up_sent": 0,
            "outstanding_amount": [">", 0],
        },
        fields=[
            "name",
            "customer",
            "contact_mobile",
            "outstanding_amount",
            "currency",
            "due_date",
        ],
    )
    for invoice in invoices:
        frappe.sendmail(
            recipients=recipients,
            subject=f"Payment follow-up due for {invoice.name}",
            message=_follow_up_message(invoice),
            reference_doctype="Sales Invoice",
            reference_name=invoice.name,
        )
        frappe.db.set_value(
            "Sales Invoice",
            invoice.name,
            "custom_srm_credit_follow_up_sent",
            1,
            update_modified=False,
        )
    return {"sent": len(invoices)}


def _owner_recipients():
    configured = frappe.db.get_single_value("SRM Settings", "credit_follow_up_email")
    if configured:
        return [configured]
    owner_users = frappe.get_all(
        "Has Role",
        filters={"role": "Phone Shop Owner", "parenttype": "User"},
        pluck="parent",
    )
    if not owner_users:
        return []
    return frappe.get_all(
        "User",
        filters={"name": ["in", owner_users], "enabled": 1, "user_type": "System User"},
        pluck="email",
    )


def _follow_up_message(invoice):
    amount = fmt_money(invoice.outstanding_amount, currency=invoice.currency)
    mobile = f"<br>Customer mobile: {frappe.utils.escape_html(invoice.contact_mobile)}" if invoice.contact_mobile else ""
    return (
        f"Payment follow-up is due for Sales Invoice <b>{invoice.name}</b>.<br>"
        f"Customer: {frappe.utils.escape_html(invoice.customer)}{mobile}<br>"
        f"Outstanding amount: <b>{amount}</b><br>Due date: {invoice.due_date}"
    )
