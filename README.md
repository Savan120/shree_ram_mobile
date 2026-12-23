# Shree Ram Mobile

Frappe/ERPNext 16 app for second-hand mobile phone stock, serial-number history, purchases, sales, payments, and the existing Android client API.

## Production install

Run these commands from `/home/ubuntu/frappe-bench`. The install guard stops if the ERPNext setup wizard is incomplete or no Company exists.

```bash
bench --site shreerammobile.com backup
bench get-app /path/to/shree_ram_mobile
bench --site shreerammobile.com install-app shree_ram_mobile
bench --site shreerammobile.com migrate
sudo supervisorctl restart all
```

Open **SRM Settings** after installation. Confirm the Company, warehouse, and payment accounts. UPI, Card, and Bank remain empty unless a suitable account exists. Stock IN creates or reuses the Supplier entered in the mobile app, and Stock OUT creates or reuses the entered Customer. Set tax templates only after the owner confirms the second-hand GST treatment with an accountant.

Run tests on a separate site, never on the shop site:

```bash
bench new-site shree-ram-mobile-test.localhost --admin-password admin
bench --site shree-ram-mobile-test.localhost install-app erpnext
# Complete ERPNext setup and create a Company, then:
bench --site shree-ram-mobile-test.localhost install-app shree_ram_mobile
bench --site shree-ram-mobile-test.localhost run-tests --module shree_ram_mobile.tests.test_stock_api
```

## API examples

Login and save the session cookie:

```bash
curl -c srm-cookie.txt -X POST 'https://shreerammobile.duckdns.org/api/method/login' \
  -H 'Content-Type: application/json' \
  --data '{"usr":"owner@shop.com","pwd":"REPLACE_WITH_PASSWORD"}'
```

Stock in:

```bash
curl -b srm-cookie.txt -X POST 'https://shreerammobile.duckdns.org/api/method/shree_ram_mobile.api.stock_in' \
  -H 'Content-Type: application/json' \
  --data '{"data":{"imei":"490154203237518","model":"Redmi Note 12","brand":"Xiaomi","ram":"6 GB","storage":"128 GB","colour":"Blue","phone_condition":"Good","battery_health":88,"purchase_price":8000,"selling_price":11000,"payment_mode":"Cash","seller_name":"Ramesh","seller_phone":"9800000000"}}'
```

Stock out:

```bash
curl -b srm-cookie.txt -X POST 'https://shreerammobile.duckdns.org/api/method/shree_ram_mobile.api.stock_out' \
  -H 'Content-Type: application/json' \
  --data '{"data":{"imei":"490154203237518","sold_price":10500,"customer_name":"Mehul","customer_phone":"9900000000","proof_type":"PAN","proof_number":"ABCDE1234F","payments":[{"mode":"Cash","amount":3000},{"mode":"UPI","amount":2500,"reference_no":"UPI-123"},{"mode":"Card","amount":2000,"reference_no":"CARD-456"},{"mode":"Finance","amount":3000,"reference_no":"ABC Finance"}]}}'
```

Use `proof_type` as `PAN` or `Aadhaar`. A 30-day customer credit sale uses a payment row with `mode: "Credit"`; the invoice due date and owner follow-up date are set from **SRM Settings > Credit Follow-up Days**. Configure **Credit Follow-up Email** to receive the reminder. Older clients may continue sending one `payment_mode`; the API converts it into one full-value payment row.
