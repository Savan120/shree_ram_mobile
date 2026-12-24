app_name = "shree_ram_mobile"
app_title = "Shree Ram Mobile"
app_publisher = "Solufy"
app_description = "Second-hand mobile phone stock and sales management"
app_email = "info@solufy.com"
app_license = "mit"

required_apps = ["erpnext"]

before_install = "shree_ram_mobile.install.before_install"
after_install = "shree_ram_mobile.install.after_install"
after_migrate = "shree_ram_mobile.install.after_migrate"
before_tests = "shree_ram_mobile.install.before_tests"

doc_events = {
	"Purchase Invoice": {"on_cancel": "shree_ram_mobile.services.stock.on_purchase_cancel"},
	"Sales Invoice": {"on_cancel": "shree_ram_mobile.services.stock.on_sales_cancel"},
}

scheduler_events = {
	"daily": ["shree_ram_mobile.tasks.send_credit_follow_up_emails"],
	"cron": {"*/15 * * * *": ["shree_ram_mobile.drive.schedule_backups"]},
}
