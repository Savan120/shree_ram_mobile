import frappe
from frappe.tests import IntegrationTestCase

from shree_ram_mobile import api
from shree_ram_mobile.services.stock import stock_in_phone, stock_out_phone


class TestStockAPI(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.settings = frappe.get_single("SRM Settings")
		account = frappe.db.get_value("Company", self.settings.company, "default_cash_account") or frappe.db.get_value(
			"Account", {"company": self.settings.company, "account_type": ["in", ["Cash", "Bank"]], "is_group": 0}, "name"
		)
		for row in self.settings.payment_accounts:
			if row.mode in ("Cash", "UPI", "Card", "Bank"):
				row.account = account
		self.settings.save(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_stock_in_and_duplicate_are_atomic(self):
		data = self._in_data(1)
		stock_in_phone(data)
		serial = frappe.get_doc("Serial No", data["imei"])
		self.assertEqual(serial.status, "Active")
		self.assertTrue(serial.warehouse)
		invoice = frappe.get_doc("Purchase Invoice", serial.custom_purchase_invoice)
		self.assertEqual(invoice.docstatus, 1)
		self.assertEqual(invoice.outstanding_amount, 0)
		self.assertEqual(frappe.db.get_value("Supplier", invoice.supplier, "supplier_name"), data["seller_name"])
		before = frappe.db.count("Purchase Invoice", {"custom_from_mobile_app": 1})
		with self.assertRaises(frappe.ValidationError):
			stock_in_phone(data)
		self.assertEqual(frappe.db.count("Purchase Invoice", {"custom_from_mobile_app": 1}), before)

	def test_upi_sale_and_second_sale_refused(self):
		data = self._in_data(2)
		stock_in_phone(data)
		stock_out_phone(self._out_data(data["imei"], 10500, "UPI"))
		serial = frappe.get_doc("Serial No", data["imei"])
		invoice = frappe.get_doc("Sales Invoice", serial.custom_sales_invoice)
		self.assertEqual(invoice.status, "Paid")
		self.assertEqual(frappe.db.get_value("Customer", invoice.customer, "customer_name"), "Mehul")
		self.assertTrue(frappe.db.exists("Payment Entry Reference", {"reference_doctype": "Sales Invoice", "reference_name": invoice.name, "docstatus": 1}))
		with self.assertRaises(frappe.ValidationError):
			stock_out_phone(self._out_data(data["imei"], 11000, "UPI"))

	def test_buyback_profit_and_history(self):
		data = self._in_data(3, purchase_price=8000)
		stock_in_phone(data)
		stock_out_phone(self._out_data(data["imei"], 10500, "Cash"))
		data["purchase_price"] = 8500
		stock_in_phone(data)
		stock_out_phone(self._out_data(data["imei"], 11000, "Cash"))
		self.assertEqual(frappe.db.count("SRM Phone Movement", {"imei": data["imei"], "cancelled": 0}), 4)
		result = api.summary()
		self.assertGreaterEqual(result["profit_30"], 5000)

	def test_finance_sale_stays_unpaid(self):
		data = self._in_data(4)
		stock_in_phone(data)
		stock_out_phone(self._out_data(data["imei"], 11000, "Finance"))
		invoice_name = frappe.db.get_value("Serial No", data["imei"], "custom_sales_invoice")
		self.assertGreater(frappe.db.get_value("Sales Invoice", invoice_name, "outstanding_amount"), 0)

	def test_staff_redaction_and_role_guards(self):
		data = self._in_data(5)
		stock_in_phone(data)
		self._make_user("srm-staff@example.com", "Phone Shop Staff")
		frappe.set_user("srm-staff@example.com")
		phone = api.lookup(data["imei"])["phone"]
		for key in ("purchase_price", "seller_name", "seller_phone", "purchase_invoice"):
			self.assertNotIn(key, phone)
		history = api.lookup(data["imei"])["history"][0]
		for key in ("party", "amount", "voucher_no"):
			self.assertNotIn(key, history)
		self.assertNotIn("profit_30", api.summary())
		self._make_user("srm-other@example.com", None)
		frappe.set_user("srm-other@example.com")
		with self.assertRaises(frappe.PermissionError):
			api.boot()
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			api.boot()

	def test_bad_inputs_are_refused(self):
		data = self._in_data(6)
		with self.assertRaises(frappe.ValidationError):
			stock_in_phone({**data, "imei": "123"})
		with self.assertRaises(frappe.ValidationError):
			stock_in_phone({**data, "purchase_price": 0})
		with self.assertRaises(frappe.ValidationError):
			stock_in_phone({**data, "image_url": "https://example.com/phone.jpg"})
		stock_in_phone(data)
		with self.assertRaises(frappe.ValidationError):
			stock_in_phone({**self._in_data(7), "imei2": data["imei"]})

	def test_setup_is_idempotent_and_preserves_settings(self):
		from shree_ram_mobile.install import after_install, after_migrate

		self.settings.purchase_tax_template = None
		self.settings.save(ignore_permissions=True)
		after_install()
		after_migrate()
		count = frappe.db.count("Custom Field", {"module": "Shree Ram Mobile"})
		after_install()
		after_migrate()
		self.assertEqual(frappe.db.count("Custom Field", {"module": "Shree Ram Mobile"}), count)
		for fieldname in ("custom_seller_name", "custom_seller_phone"):
			self.assertFalse(frappe.db.exists("Custom Field", {"dt": "Purchase Invoice", "fieldname": fieldname}))
		for fieldname in ("custom_walkin_name", "custom_walkin_phone"):
			self.assertFalse(frappe.db.exists("Custom Field", {"dt": "Sales Invoice", "fieldname": fieldname}))
		self.assertIsNone(frappe.get_single("SRM Settings").purchase_tax_template)

	def _in_data(self, seed, purchase_price=8000):
		return {
			"imei": _imei(seed), "imei2": "", "model": f"SRM Test Phone {seed}", "brand": "SRM Test",
			"ram": "6 GB", "storage": "128 GB", "colour": "Blue", "phone_condition": "Good",
			"battery_health": 88, "purchase_price": purchase_price, "selling_price": 11000,
			"payment_mode": "Cash", "seller_name": "Ramesh", "seller_phone": "9800000000", "notes": "",
		}

	def _out_data(self, imei, price, mode):
		return {"imei": imei, "sold_price": price, "payment_mode": mode, "customer_name": "Mehul", "customer_phone": "9900000000"}

	def _make_user(self, email, role):
		user = frappe.get_doc({"doctype": "User", "email": email, "first_name": "SRM", "send_welcome_email": 0})
		if role:
			user.append("roles", {"role": role})
		user.insert(ignore_permissions=True)


def _imei(seed):
	prefix = f"49015420323{seed:03d}"[:14]
	for check in range(10):
		candidate = prefix + str(check)
		if _luhn(candidate):
			return candidate
	raise AssertionError("Could not create IMEI")


def _luhn(number):
	total = 0
	parity = len(number) % 2
	for index, character in enumerate(number):
		digit = int(character)
		if index % 2 == parity:
			digit = digit * 2 - 9 if digit * 2 > 9 else digit * 2
		total += digit
	return total % 10 == 0
