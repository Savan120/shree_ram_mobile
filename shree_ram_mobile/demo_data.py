"""Generate two years of synthetic shop transactions on an isolated bench site.

bench --site testing execute shree_ram_mobile.demo_data.seed --kwargs '{"dry_run": True}'
bench --site testing execute shree_ram_mobile.demo_data.seed
"""

from datetime import datetime, time

import frappe
from erpnext.accounts.utils import get_fiscal_years
from frappe.utils import add_days, add_months, add_years, getdate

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
    dates = _purchase_dates()
    frappe.db.savepoint("srm_demo_data")
    created_years = []
    try:
        with erpnext_access() as user:
            demo_bank = _set_demo_bank(settings)
            _validate_payment_accounts(settings)
            _ensure_fiscal_years(dates, settings.company, created_years)
            for month, date in enumerate(dates):
                for index in range(month * 2, month * 2 + 2):
                    case = CASES[index % len(CASES)]
                    _create_device(index, imeis[index], date, case, user, settings)
    except Exception:
        frappe.db.rollback(save_point="srm_demo_data")
        if created_years:
            frappe.cache.delete_value("fiscal_years")
        raise
    return {**_preview(dates), "dry_run": False, "status": "created",
            "fiscal_years_created": created_years, "demo_bank_account": demo_bank}


def _set_demo_bank(settings):
    filters = {"account_name": "SRM Demo Bank", "company": settings.company}
    account = frappe.db.get_value("Account", filters, "name")
    if not account:
        parent = frappe.db.get_value("Account", {
            "company": settings.company, "account_name": "Bank Accounts",
            "is_group": 1, "root_type": "Asset", "disabled": 0,
        }, "name")
        if not parent:
            frappe.throw("Create an active Bank Accounts group for the demo company first.")
        account = frappe.get_doc({
            "doctype": "Account", **filters, "parent_account": parent,
            "account_type": "Bank", "is_group": 0,
        }).insert().name
    # The seed passes this document in memory and never saves SRM Settings.
    for row in settings.payment_accounts:
        if row.mode in ("UPI", "Card", "Bank"):
            row.account = account
    return account


def _validate_payment_accounts(settings):
    modes = ("Cash", "UPI", "Card", "Bank")
    mappings = {row.mode: row.account for row in settings.payment_accounts}
    names = sorted({mappings[mode] for mode in modes if mappings.get(mode)})
    accounts = {
        row.name: row
        for row in frappe.get_all(
            "Account",
            filters={"name": ["in", names]},
            fields=["name", "company", "is_group", "disabled", "account_type"],
        )
    } if names else {}
    problems = []
    for mode in modes:
        name = mappings.get(mode)
        account = accounts.get(name)
        if not account:
            problems.append(f"{mode}: choose an account.")
        elif account.is_group:
            problems.append(f"{mode}: {name} is a group account.")
        elif account.company != settings.company or account.disabled:
            problems.append(f"{mode}: {name} must be active and belong to {settings.company}.")
        elif account.account_type not in ("Bank", "Cash"):
            problems.append(f"{mode}: {name} must have account type Bank or Cash.")
    if problems:
        frappe.throw("Correct these posting accounts in SRM Settings.<br>" + "<br>".join(
            frappe.utils.escape_html(problem) for problem in problems
        ))


def _ensure_fiscal_years(dates, company, created_years):
    active = get_fiscal_years(company=company)
    ranges = [(getdate(row.year_start_date), getdate(row.year_end_date)) for row in active]
    anchor = next(
        (start for start, end in ranges if getdate(add_days(add_years(start, 1), -1)) == end),
        None,
    )
    for purchase_date in dates:
        for posting_date in (purchase_date, getdate(add_days(purchase_date, 2)),
                             getdate(add_days(purchase_date, 4)), getdate(add_days(purchase_date, 6))):
            if any(start <= posting_date <= end for start, end in ranges):
                continue
            start, end = _fiscal_bounds(posting_date, anchor)
            created_years.append(_create_fiscal_year(company, start, end))
            ranges.append((start, end))


def _fiscal_bounds(posting_date, anchor):
    if anchor is None:
        anchor = posting_date.replace(month=4, day=1)
    start = getdate(add_years(anchor, posting_date.year - anchor.year))
    if start > posting_date:
        start = getdate(add_years(anchor, posting_date.year - anchor.year - 1))
    return start, getdate(add_days(add_years(start, 1), -1))


def _create_fiscal_year(company, start, end):
    overlaps = frappe.get_all(
        "Fiscal Year",
        filters={"year_start_date": ["<=", end], "year_end_date": [">=", start]},
        pluck="name",
    )
    for name in overlaps:
        fiscal_year = frappe.get_doc("Fiscal Year", name)
        if not fiscal_year.companies or any(row.company == company for row in fiscal_year.companies):
            frappe.throw(f"Fiscal Year {name} overlaps {start} to {end} for {company}. Review it before seeding.")
    return frappe.get_doc({
        "doctype": "Fiscal Year",
        "year": f"{company} {start} to {end}",
        "year_start_date": start,
        "year_end_date": end,
        "companies": [{"company": company}],
    }).insert().name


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


def _create_device(index, imei, date, case, user, settings):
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
    _stock_in(purchase, user, posting=datetime.combine(date, time(10)), settings=settings)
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
    _stock_out(sale, user, posting=datetime.combine(add_days(date, 2), time(11)), settings=settings)
    if case == "Buy-back":
        _stock_in({**purchase, "purchase_price": cost + 500}, user,
                  posting=datetime.combine(add_days(date, 4), time(12)), settings=settings)
        if index % 2:
            _stock_out(sale, user, posting=datetime.combine(add_days(date, 6), time(13)), settings=settings)
    elif case == "Cancelled sale":
        _cancel_invoice(imei, "Sales Invoice", "custom_sales_invoice")


def _cancel_invoice(imei, doctype, link_field):
    name = frappe.db.get_value("Serial No", imei, link_field)
    frappe.get_doc(doctype, name).cancel()


def _imei(index):
    prefix = f"00000099{index:06d}"
    return next(prefix + str(digit) for digit in range(10) if _passes_luhn(prefix + str(digit)))
