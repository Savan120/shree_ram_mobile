import frappe
from frappe.model.document import Document


class SRMPhoneMovement(Document):
    def validate(self):
        if not getattr(frappe.flags, "srm_api_write", False):
            frappe.throw("Phone movements can only be created by the mobile stock API.")
