import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, nowdate
from unittest.mock import patch

from shree_ram_mobile import api
from shree_ram_mobile.services.images import save_model_image
from shree_ram_mobile.services.stock import stock_in_phone, stock_out_phone
from shree_ram_mobile.tasks import send_credit_follow_up_emails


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

	def test_shop_staff_can_submit_stock_and_remains_logged_in(self):
		user = "srm-stock-staff@example.com"
		self._make_user(user, "Phone Shop Staff")
		frappe.set_user(user)
		data = self._in_data(10)
		api.stock_in(data)
		self.assertEqual(frappe.session.user, user)
		purchase_invoice = frappe.db.get_value(
			"Serial No", data["imei"], "custom_purchase_invoice"
		)
		self.assertEqual(frappe.db.get_value("Purchase Invoice", purchase_invoice, "owner"), user)
		api.stock_out(self._out_data(data["imei"], 11000, "Cash"))
		self.assertEqual(frappe.session.user, user)
		sales_invoice = frappe.db.get_value("Serial No", data["imei"], "custom_sales_invoice")
		self.assertEqual(frappe.db.get_value("Sales Invoice", sales_invoice, "owner"), user)

	def test_same_customer_name_uses_mobile_to_select_party(self):
		invoices = []
		for seed, mobile in ((11, "919900000001"), (12, "+91 99000 00002"), (13, "9900000001")):
			data = self._in_data(seed)
			stock_in_phone(data)
			out = self._out_data(data["imei"], 11000, "Cash")
			out["customer_phone"] = mobile
			stock_out_phone(out)
			invoices.append(frappe.db.get_value("Serial No", data["imei"], "custom_sales_invoice"))
		customers = [frappe.db.get_value("Sales Invoice", name, "customer") for name in invoices]
		self.assertNotEqual(customers[0], customers[1])
		self.assertEqual(customers[0], customers[2])
		self.assertEqual(
			frappe.db.get_value("Customer", customers[1], "customer_name"), "Mehul 0002"
		)

	def test_wikimedia_thumbnail_host_is_accepted(self):
		response = frappe._dict(headers={"content-length": "4"})
		response.raise_for_status = lambda: None
		response.iter_content = lambda size: iter((b"test",))
		with (
			patch("shree_ram_mobile.services.images.requests.get", return_value=response) as download,
			patch("shree_ram_mobile.services.images._save_jpeg", return_value="/files/model.jpg"),
		):
			self.assertEqual(
				save_model_image("https://thumb.wikimedia.org/phone.jpg", "Phone"),
				"/files/model.jpg",
			)
			download.assert_called_once()
		with self.assertRaises(frappe.ValidationError):
			save_model_image("https://example.com/phone.jpg", "Phone")

	def test_government_proof_never_appears_in_api_replies(self):
		data = self._in_data(14)
		stock_in_phone(data)
		proof_number = "ABCDE1234F"
		out_reply = api.stock_out(self._out_data(data["imei"], 11000, "Cash"))
		replies = [out_reply, api.lookup(data["imei"]), api.phones(status="Sold"), api.movements()]
		for reply in replies:
			self.assertNotIn(proof_number, frappe.as_json(reply))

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

	def test_split_sale_creates_part_payments_and_keeps_finance_outstanding(self):
		data = self._in_data(8)
		stock_in_phone(data)
		out = self._out_data(data["imei"], 10500, "Finance")
		out["payments"] = [
			{"mode": "Cash", "amount": 3000},
			{"mode": "UPI", "amount": 2500, "reference_no": "UPI-123"},
			{"mode": "Card", "amount": 2000, "reference_no": "CARD-456"},
			{"mode": "Finance", "amount": 3000, "reference_no": "ABC Finance"},
		]
		stock_out_phone(out)
		invoice_name = frappe.db.get_value("Serial No", data["imei"], "custom_sales_invoice")
		invoice = frappe.get_doc("Sales Invoice", invoice_name)
		self.assertEqual(invoice.custom_srm_proof_type, "PAN")
		self.assertEqual(invoice.custom_srm_proof_number, "ABCDE1234F")
		self.assertEqual(len(invoice.custom_srm_split_payments), 4)
		self.assertEqual(invoice.outstanding_amount, 3000)
		self.assertEqual(
			sum(bool(row.payment_entry) for row in invoice.custom_srm_split_payments), 3
		)

	def test_credit_sale_sets_follow_up_and_emails_owner_once(self):
		data = self._in_data(9)
		stock_in_phone(data)
		out = self._out_data(data["imei"], 11000, "Credit")
		out.update({"proof_type": "Aadhaar", "proof_number": "1234 5678 9012"})
		stock_out_phone(out)
		invoice_name = frappe.db.get_value("Serial No", data["imei"], "custom_sales_invoice")
		invoice = frappe.get_doc("Sales Invoice", invoice_name)
		self.assertEqual(invoice.due_date, getdate(add_days(nowdate(), 30)))
		self.assertEqual(invoice.outstanding_amount, 11000)
		frappe.db.set_value(
			"Sales Invoice", invoice.name, "custom_srm_credit_follow_up_date", nowdate()
		)
		self.settings.credit_follow_up_email = "owner@example.com"
		self.settings.save(ignore_permissions=True)
		with patch("frappe.sendmail") as sendmail:
			self.assertEqual(send_credit_follow_up_emails(), {"sent": 1})
			sendmail.assert_called_once()
		self.assertEqual(
			frappe.db.get_value("Sales Invoice", invoice.name, "custom_srm_credit_follow_up_sent"),
			1,
		)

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
		with self.assertRaises(frappe.ValidationError):
			stock_out_phone({**self._out_data(data["imei"], 11000, "Cash"), "proof_number": "BAD"})
		with self.assertRaises(frappe.ValidationError):
			stock_out_phone(
				{
					**self._out_data(data["imei"], 11000, "Cash"),
					"payments": [{"mode": "Cash", "amount": 10000}],
				}
			)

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

	def test_tax_template_is_applied_inside_the_price(self):
		company = self.settings.company
		parent = frappe.db.get_value(
			"Account", {"company": company, "root_type": "Liability", "is_group": 1, "parent_account": ["is", "set"]}
		)
		account = frappe.get_doc(
			{"doctype": "Account", "account_name": "SRM Test GST", "parent_account": parent, "company": company, "account_type": "Tax"}
		).insert().name
		self.settings.sales_tax_template = frappe.get_doc(
			{
				"doctype": "Sales Taxes and Charges Template", "title": "SRM Test 18", "company": company,
				"taxes": [{"charge_type": "On Net Total", "account_head": account, "rate": 18, "description": "GST"}],
			}
		).insert().name
		self.settings.save()
		data = self._in_data(20)
		stock_in_phone(data)
		stock_out_phone(self._out_data(data["imei"], 11800, "Cash"))
		invoice = self._sale(data["imei"])
		self.assertEqual((invoice.grand_total, invoice.net_total, invoice.outstanding_amount), (11800, 10000, 0))
		self.assertEqual(invoice.total_taxes_and_charges, 1800)
		self.settings.reload()
		self.settings.sales_tax_template = None
		self.settings.save()

	def test_paise_are_not_left_pending(self):
		data = self._in_data(21, purchase_price=7999.4)
		stock_in_phone(data)
		stock_out_phone(self._out_data(data["imei"], 10499.5, "Cash"))
		self.assertEqual(self._sale(data["imei"]).outstanding_amount, 0)

	def test_buyback_ignores_capital_letters_but_not_another_model(self):
		data = self._in_data(22)
		stock_in_phone(data)
		stock_out_phone(self._out_data(data["imei"], 11000, "Cash"))
		with self.assertRaisesRegex(frappe.ValidationError, data["model"]):
			stock_in_phone({**data, "model": "Another Phone"})
		stock_in_phone({**data, "model": data["model"].lower()})
		self.assertEqual(api.lookup(data["imei"])["phone"]["status"], "In Stock")

	def test_cancelled_purchase_is_not_shown_as_sold(self):
		data = self._in_data(23)
		stock_in_phone(data)
		name = frappe.db.get_value("Serial No", data["imei"], "custom_purchase_invoice")
		frappe.get_doc("Purchase Invoice", name).cancel()
		self.assertIsNone(api.lookup(data["imei"])["phone"])
		stock_in_phone(data)
		self.assertEqual(api.lookup(data["imei"])["phone"]["status"], "In Stock")

	def test_sold_list_sorts_by_sold_price(self):
		for seed, asked, sold in ((24, 90000, 9000), (25, 10000, 95000)):
			data = {**self._in_data(seed), "selling_price": asked}
			stock_in_phone(data)
			stock_out_phone(self._out_data(data["imei"], sold, "Cash"))
		prices = [row["sold_price"] for row in api.phones(status="Sold", sort="high")["rows"]]
		self.assertEqual(prices, sorted(prices, reverse=True))

	def test_phone_and_movement_page_limits(self):
		for seed in (26, 27):
			stock_in_phone(self._in_data(seed))

		phones = api.phones(search="SRM Test Phone", limit=500)
		self.assertGreaterEqual(len(phones["rows"]), 2)
		for endpoint, kwargs in ((api.phones, {"search": "SRM Test Phone"}), (api.movements, {})):
			first = endpoint(limit=0, **kwargs)
			second = endpoint(start=1, limit=1, **kwargs)
			combined = endpoint(limit=2, **kwargs)
			self.assertTrue(first["more"])
			self.assertEqual(len(first["rows"]), 1)
			self.assertEqual(first["rows"] + second["rows"], combined["rows"])

	def test_customer_photo_is_private_and_survives_buyback_on_invoice(self):
		from base64 import b64encode
		from io import BytesIO
		from PIL import Image

		image = BytesIO()
		Image.new("RGB", (1200, 600), "blue").save(image, format="JPEG")
		data = self._in_data(28)
		stock_in_phone(data)
		sale = self._out_data(data["imei"], 11000, "Cash")
		with self.assertRaises(frappe.ValidationError):
			stock_out_phone({**sale, "customer_photo": "invalid"})
		self.assertEqual(api.lookup(data["imei"])["phone"]["status"], "In Stock")
		stock_out_phone({**sale, "customer_photo": "data:image/jpeg;base64," + b64encode(image.getvalue()).decode()})
		invoice = self._sale(data["imei"])
		url = invoice.custom_srm_customer_photo
		self.assertTrue(url.startswith("/private/files/"))
		self.assertTrue(frappe.db.exists("File", {"file_url": url, "is_private": 1, "attached_to_name": invoice.name}))
		self.assertTrue(api.lookup(data["imei"])["phone"]["has_customer_photo"])
		self._make_user("srm-photo-other@example.com", None)
		try:
			for user in ("Guest", "srm-photo-other@example.com"):
				frappe.set_user(user)
				with self.assertRaises(frappe.PermissionError):
					api.customer_photo(data["imei"])
		finally:
			frappe.set_user("Administrator")
		stock_in_phone(data)
		self.assertFalse(api.lookup(data["imei"])["phone"]["has_customer_photo"])
		self.assertEqual(invoice.reload().custom_srm_customer_photo, url)

	def _sale(self, imei):
		return frappe.get_doc("Sales Invoice", frappe.db.get_value("Serial No", imei, "custom_sales_invoice"))

	def _in_data(self, seed, purchase_price=8000):
		return {
			"imei": _imei(seed), "imei2": "", "model": f"SRM Test Phone {seed}", "brand": "SRM Test",
			"ram": "6 GB", "storage": "128 GB", "colour": "Blue", "phone_condition": "Good",
			"battery_health": 88, "purchase_price": purchase_price, "selling_price": 11000,
			"payment_mode": "Cash", "seller_name": "Ramesh", "seller_phone": "9800000000", "notes": "",
		}

	def _out_data(self, imei, price, mode):
		return {
			"imei": imei,
			"sold_price": price,
			"payment_mode": mode,
			"customer_name": "Mehul",
			"customer_phone": "9900000000",
			"proof_type": "PAN",
			"proof_number": "ABCDE1234F",
		}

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
