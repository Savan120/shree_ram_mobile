import frappe
from frappe.model.document import Document


class SRMSettings(Document):
    def validate(self):
        seen = set()
        for row in self.payment_accounts:
            if row.mode in seen:
                frappe.throw(f"Payment mode {row.mode} is listed more than once.")
            seen.add(row.mode)
