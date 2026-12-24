"""Generate two years of synthetic shop transactions on an isolated bench site.

bench --site testing execute shree_ram_mobile.demo_data.seed --kwargs '{"dry_run": True}'
bench --site testing execute shree_ram_mobile.demo_data.seed
"""

from datetime import datetime, time

import frappe
from erpnext.accounts.utils import get_fiscal_year
from frappe.utils import add_days, add_months, getdate

from shree_ram_mobile.services.stock import (
    _settings,
    _stock_in,
    _stock_out,
    erpnext_access,
)
from shree_ram_mobile.utils import _passes_luhn

MODELS = ("iPhone 13", "Galaxy S22", "Pixel 7", "Redmi Note 12", "OnePlus 11")
CASES = ("Available", "Cash", "UPI", "Card", "Finance", "Credit", "Split", "Buy-back",
         "Below cost", "Cancelled purchase", "Cancelled sale")
MONTHS = 24


def seed(dry_run=False, confirm_site=None):
    """Preview the plan, or create it on a demo or explicitly confirmed site."""
    if dry_run is True:
        return _preview(_purchase_dates())

    site = frappe.local.site
    is_demo_site = (
        site == "testing" or site.startswith(("demo-", "test-")) and site.endswith(".localhost")
    )
    if not is_demo_site and confirm_site != site:
        frappe.throw(f"To create demo transactions on {site}, pass confirm_site with the exact site name.")
    with frappe.cache.lock(f"srm-demo-data:{site}", timeout=1800, blocking_timeout=1):
        return _seed()


def _seed():
    imeis = [_imei(index) for index in range(MONTHS * 2)]
    existing = frappe.get_all("Serial No", filters={"name": ["in", imeis]}, pluck="name")
    if existing:
        frappe.throw("Demo IMEIs already exist. Use a fresh demo site to create another dataset.")

    settings = _settings()
    required = {"Cash", "UPI", "Card", "Bank"}
    missing = sorted(required - {row.mode for row in settings.payment_accounts if row.account})
    if missing:
        frappe.throw(f"Set demo payment accounts for {', '.join(missing)} in SRM Settings.")

    dates = _purchase_dates()
    for date in dates:
        get_fiscal_year(date, company=settings.company)
        get_fiscal_year(add_days(date, 6), company=settings.company)

    frappe.db.savepoint("srm_demo_data")
    try:
        with erpnext_access() as user:
            for month, date in enumerate(dates):
                for index in range(month * 2, month * 2 + 2):
                    case = CASES[index % len(CASES)]
                    _create_device(index, imeis[index], date, case, user)
    except Exception:
        frappe.db.rollback(save_point="srm_demo_data")
        raise
    return {**_preview(dates), "dry_run": False, "status": "created"}


def _purchase_dates():
    anchor = getdate(add_days(getdate(), -8))
    return [getdate(add_months(anchor, offset)) for offset in range(1 - MONTHS, 1)]


def _preview(dates):
    counts = dict.fromkeys(CASES, 0)
    for index in range(len(dates) * 2):
        counts[CASES[index % len(CASES)]] += 1
    return {
        "dry_run": True,
        "status": "preview",
        "devices": sum(counts.values()),
        "first_purchase": str(dates[0]),
        "last_purchase": str(dates[-1]),
        "scenarios": counts,
    }


def _create_device(index, imei, date, case, user):
    cost = 6500 + index * 175 + 0.50
    price = cost + 2200
    purchase = {
        "imei": imei, "imei2": _imei(index + 1000) if index % 2 else "",
        "model": f"SRM Demo {MODELS[index % len(MODELS)]}", "brand": "SRM Demo",
        "ram": ("4 GB", "6 GB", "8 GB")[index % 3],
        "storage": ("64 GB", "128 GB", "256 GB")[index % 3],
        "colour": ("Black", "Blue", "Silver")[index % 3],
        "phone_condition": ("Good", "Fair", "Like New")[index % 3],
        "battery_health": 78 + index % 23,
        "purchase_price": cost, "selling_price": price,
        "payment_mode": ("Cash", "UPI", "Bank")[index % 3],
        "seller_name": f"SRM Demo Supplier {index % 8 + 1}", "notes": "Synthetic demo data",
    }
    _stock_in(purchase, user, posting=datetime.combine(date, time(10)))
    if case == "Cancelled purchase":
        _cancel_invoice(imei, "Purchase Invoice", "custom_purchase_invoice")
    if case in ("Available", "Cancelled purchase"):
        return

    modes = ("Finance",) if case == "Cancelled sale" else ("Cash",)
    if case in ("UPI", "Card", "Finance", "Credit"):
        modes = (case,)
    elif case == "Split":
        modes = ("UPI", "Credit")
    if case == "Below cost":
        price = cost - 500
    sale = {
        "imei": imei, "sold_price": price,
        "customer_name": f"SRM Demo Customer {index % 16 + 1}",
        "proof_type": "PAN", "proof_number": "ZZZZZ0000Z",
        "payments": [
            {"mode": mode, "amount": price if len(modes) == 1 else (2000 if i == 0 else price - 2000)}
            for i, mode in enumerate(modes)
        ],
    }
    _stock_out(sale, user, posting=datetime.combine(add_days(date, 2), time(11)))
    if case == "Buy-back":
        _stock_in({**purchase, "purchase_price": cost + 500}, user,
                  posting=datetime.combine(add_days(date, 4), time(12)))
        if index % 2:
            _stock_out(sale, user, posting=datetime.combine(add_days(date, 6), time(13)))
    elif case == "Cancelled sale":
        _cancel_invoice(imei, "Sales Invoice", "custom_sales_invoice")


def _cancel_invoice(imei, doctype, link_field):
    name = frappe.db.get_value("Serial No", imei, link_field)
    frappe.get_doc(doctype, name).cancel()


def _imei(index):
    prefix = f"00000099{index:06d}"
    return next(prefix + str(digit) for digit in range(10) if _passes_luhn(prefix + str(digit)))
