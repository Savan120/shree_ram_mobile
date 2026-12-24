import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.utils import cint

ROLES = ("Phone Shop Owner", "Phone Shop Staff")


def before_install():
	validate_erpnext_setup()
	create_roles()


def after_install():
	create_custom_fields_for_app()
	remove_obsolete_custom_fields()
	configure_stock_settings()
	create_master_data()
	create_default_settings()


def after_migrate():
	create_custom_fields_for_app()
	remove_obsolete_custom_fields()


def before_tests():
	create_roles()
	create_custom_fields_for_app()
	remove_obsolete_custom_fields()
	configure_stock_settings()
	create_master_data()
	create_default_settings()


def validate_erpnext_setup():
	if not cint(frappe.db.get_single_value("System Settings", "setup_complete")) or not frappe.db.count("Company"):
		frappe.throw("Finish the ERPNext setup wizard and create a Company before installing Shree Ram Mobile.")


def create_roles():
	for role_name in ROLES:
		if not frappe.db.exists("Role", role_name):
			frappe.get_doc({"doctype": "Role", "role_name": role_name, "desk_access": 1}).insert()


def create_custom_fields_for_app():
	create_custom_fields(_custom_fields(), update=True)


def remove_obsolete_custom_fields():
	for doctype, fieldnames in {
		"Purchase Invoice": ("custom_seller_name", "custom_seller_phone"),
		"Sales Invoice": ("custom_walkin_name", "custom_walkin_phone"),
	}.items():
		for fieldname in fieldnames:
			custom_field = frappe.db.get_value(
				"Custom Field", {"dt": doctype, "fieldname": fieldname}, "name"
			)
			if custom_field:
				frappe.delete_doc("Custom Field", custom_field, ignore_permissions=True)


def configure_stock_settings():
	settings = frappe.get_single("Stock Settings")
	changed = False
	for fieldname in ("enable_serial_and_batch_no_for_item", "use_serial_batch_fields"):
		if not cint(settings.get(fieldname)):
			settings.set(fieldname, 1)
			changed = True
	if changed:
		settings.save(ignore_permissions=True)


def create_master_data():
	if not frappe.db.exists("Item Group", "Used Mobile Phones"):
		frappe.get_doc({"doctype": "Item Group", "item_group_name": "Used Mobile Phones", "parent_item_group": "All Item Groups"}).insert(ignore_permissions=True)
	if not frappe.db.exists("Mode of Payment", "UPI"):
		frappe.get_doc({"doctype": "Mode of Payment", "mode_of_payment": "UPI", "type": "Bank"}).insert()
	for mode, payment_type in (("Cash", "Cash"), ("Bank", "Bank"), ("Card", "Bank")):
		if not frappe.db.exists("Mode of Payment", mode):
			frappe.get_doc({"doctype": "Mode of Payment", "mode_of_payment": mode, "type": payment_type}).insert()


def create_default_settings():
	settings = frappe.get_single("SRM Settings")
	company = settings.company or frappe.db.get_value("Company", {}, "name", order_by="creation asc")
	if not company:
		return
	settings.company = company
	settings.warehouse = settings.warehouse or _stores_warehouse(company)
	settings.item_group = settings.item_group or "Used Mobile Phones"
	settings.credit_follow_up_days = settings.credit_follow_up_days or 30
	existing_modes = {row.mode for row in settings.payment_accounts}
	for mode in ("Cash", "UPI", "Card", "Bank"):
		if mode not in existing_modes:
			settings.append("payment_accounts", {"mode": mode, "mode_of_payment": mode, "account": _cash_account(company) if mode == "Cash" else None})
	settings.save(ignore_permissions=True)


def _stores_warehouse(company):
	return frappe.db.get_value("Warehouse", {"company": company, "warehouse_name": "Stores", "is_group": 0}, "name") or frappe.db.get_value("Warehouse", {"company": company, "is_group": 0, "disabled": 0}, "name", order_by="creation asc")


def _cash_account(company):
	return frappe.db.get_value("Company", company, "default_cash_account") or frappe.db.get_value("Account", {"company": company, "account_type": "Cash", "is_group": 0, "disabled": 0}, "name", order_by="creation asc")


def _field(fieldname, label, fieldtype, **kwargs):
	return {"fieldname": fieldname, "label": label, "fieldtype": fieldtype, "module": "Shree Ram Mobile", **kwargs}


def _custom_fields():
	return {
		"Serial No": [
			_field("custom_srm_section", "Phone Details", "Section Break"), _field("custom_imei_2", "IMEI 2", "Data", search_index=1, in_standard_filter=1),
			_field("custom_ram", "RAM", "Data"), _field("custom_storage", "Storage", "Data"), _field("custom_colour", "Colour", "Data"),
			_field("custom_phone_condition", "Condition", "Select", options="Like New\nGood\nFair"), _field("custom_battery_health", "Battery Health %", "Int"),
			_field("custom_selling_price", "Selling Price", "Currency", in_list_view=1), _field("custom_photo", "Phone Photo", "Attach Image"),
			_field("custom_phone_notes", "Notes", "Small Text"), _field("custom_in_section", "Stock IN", "Section Break"),
			_field("custom_purchase_price", "Purchase Price", "Currency", permlevel=1), _field("custom_seller_name", "Bought From", "Data", permlevel=1),
			_field("custom_seller_phone", "Seller Mobile", "Data", permlevel=1), _field("custom_in_date", "IN Date", "Date"),
			_field("custom_purchase_invoice", "Purchase Invoice", "Link", options="Purchase Invoice", read_only=1),
			_field("custom_out_section", "Stock OUT", "Section Break"), _field("custom_sold_price", "Sold Price", "Currency", read_only=1),
			_field("custom_customer_name", "Customer Name", "Data"), _field("custom_customer_phone", "Customer Mobile", "Data"),
			_field("custom_customer_photo", "Customer Photo", "Attach", read_only=1, permlevel=1),
			_field("custom_payment_mode", "Payment Mode", "Data", read_only=1), _field("custom_out_date", "OUT Date", "Date", read_only=1),
			_field("custom_sales_invoice", "Sales Invoice", "Link", options="Sales Invoice", read_only=1),
		],
		"Item": [_field("custom_is_used_phone", "Used Phone", "Check"), _field("custom_image_credit", "Image Credit", "Small Text")],
		"Purchase Invoice": [_field("custom_from_mobile_app", "From Mobile App", "Check", read_only=1)],
		"Sales Invoice": [
			_field("custom_from_mobile_app", "From Mobile App", "Check", read_only=1),
			_field("custom_srm_sale_details", "Mobile Sale Details", "Section Break"),
			_field("custom_srm_proof_type", "Government Proof", "Select", options="PAN\nAadhaar", read_only=1),
			_field("custom_srm_customer_photo", "Customer Photo", "Attach", read_only=1, no_copy=1, permlevel=1),
			_field("custom_srm_proof_number", "Government Proof Number", "Data", read_only=1, no_copy=1, permlevel=1),
			_field("custom_srm_payment_summary", "Payment Summary", "Small Text", read_only=1),
			_field("custom_srm_split_payments", "Split Payments", "Table", options="SRM Sale Payment", read_only=1),
			_field("custom_srm_credit_follow_up_date", "Credit Follow-up Date", "Date", read_only=1),
			_field("custom_srm_credit_follow_up_sent", "Credit Follow-up Sent", "Check", read_only=1, no_copy=1),
		],
	}
