import json
import re

import frappe
from frappe.utils import flt

MAX_TEXT = 140
SHOP_ROLES = ("Phone Shop Owner", "Phone Shop Staff", "System Manager")


def is_owner():
    roles = set(frappe.get_roles())
    return bool(roles.intersection(("Phone Shop Owner", "System Manager")))


def request_data(data):
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except TypeError, ValueError:
            frappe.throw("The request data is not valid.")
    if not isinstance(data, dict):
        frappe.throw("The request data is not valid.")
    return frappe._dict(data)


def clean_text(value, label, max_length=MAX_TEXT):
    value = str(value or "").strip()
    if len(value) > max_length:
        frappe.throw(f"{label} is too long.")
    return value


def clean_imei(value, required=True):
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits and not required:
        return ""
    if len(digits) != 15 or not _passes_luhn(digits):
        frappe.throw("IMEI is not correct.")
    return digits


def positive_amount(value, label="Price"):
    amount = flt(value)
    if amount <= 0:
        frappe.throw(f"{label} is missing.")
    return amount


def bounded_int(value, label, minimum, maximum, empty=0):
    if value in (None, ""):
        return empty
    try:
        number = int(value)
    except TypeError, ValueError:
        frappe.throw(f"{label} is not correct.")
    if number < minimum or number > maximum:
        frappe.throw(f"{label} is not correct.")
    return number


def _passes_luhn(number):
    total = 0
    parity = len(number) % 2
    for index, character in enumerate(number):
        digit = int(character)
        if index % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0
