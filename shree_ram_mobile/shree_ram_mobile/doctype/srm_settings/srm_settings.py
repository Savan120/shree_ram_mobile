import frappe
from frappe.model.document import Document
from frappe.utils import cint


class SRMSettings(Document):
    def validate(self):
        if cint(self.credit_follow_up_days) < 1:
            frappe.throw("Credit Follow-up Days must be at least 1.")
        seen = set()
        for row in self.payment_accounts:
            if row.mode in seen:
                frappe.throw(f"Payment mode {row.mode} is listed more than once.")
            seen.add(row.mode)
