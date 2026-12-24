import frappe
from frappe.query_builder import Order
from frappe.query_builder.functions import Count, Sum
from frappe.utils import add_days, flt, getdate, nowdate

from shree_ram_mobile.services.images import search_model_images
from shree_ram_mobile.services.stock import stock_in_phone, stock_out_phone
from shree_ram_mobile.utils import clean_imei, clean_text, is_owner, request_data

PAGE_SIZE = 40


@frappe.whitelist()
def boot():
    frappe.only_for(("Phone Shop Owner", "Phone Shop Staff", "System Manager"))
    owner = is_owner()
    features = ["customer_photo"] if frappe.get_meta("Serial No").has_field("custom_customer_photo") else []
    if owner and frappe.db.exists("DocType", "SRM Drive Settings") and frappe.db.exists("DocType", "SRM Drive Backup"):
        features.append("drive_backup")
    return {
        "user": frappe.session.user,
        "full_name": frappe.utils.get_fullname(),
        "owner": owner,
        "features": features,
    }


@frappe.whitelist()
def summary():
    frappe.only_for(("Phone Shop Owner", "Phone Shop Staff", "System Manager"))
    today = nowdate()
    serial = frappe.qb.DocType("Serial No")
    item = frappe.qb.DocType("Item")
    movement = frappe.qb.DocType("SRM Phone Movement")
    in_stock_condition = (
        (serial.status == "Active")
        & serial.warehouse.isnotnull()
        & (serial.warehouse != "")
        & (item.custom_is_used_phone == 1)
    )
    in_stock_count = (
        frappe.qb.from_(serial)
        .join(item)
        .on(item.name == serial.item_code)
        .select(Count(serial.name))
        .where(in_stock_condition)
    ).run()[0][0] or 0
    movement_counts = (
        frappe.qb.from_(movement)
        .select(movement.movement, Count(movement.name).as_("count"))
        .where((movement.cancelled == 0) & (movement.moved_on >= today))
        .groupby(movement.movement)
    ).run(as_dict=True)
    counts = {row.movement: int(row.count) for row in movement_counts}
    brands = (
        frappe.qb.from_(serial)
        .join(item)
        .on(item.name == serial.item_code)
        .select(item.brand, Count(serial.name).as_("count"))
        .where(in_stock_condition)
        .groupby(item.brand)
        .orderby(Count(serial.name), order=Order.desc)
    ).run(as_dict=True)
    answer = {
        "in_stock": int(in_stock_count),
        "in_today": counts.get("IN", 0),
        "out_today": counts.get("OUT", 0),
        "brands": brands,
    }
    if is_owner():
        stock_cost = (
            frappe.qb.from_(serial)
            .join(item)
            .on(item.name == serial.item_code)
            .select(Sum(serial.custom_purchase_price))
            .where(in_stock_condition)
        ).run()[0][0] or 0
        period = (
            frappe.qb.from_(movement)
            .select(
                Sum(movement.amount).as_("sales"),
                Sum(movement.amount - movement.cost).as_("profit"),
            )
            .where(
                (movement.movement == "OUT")
                & (movement.cancelled == 0)
                & (movement.moved_on >= add_days(today, -30))
            )
        ).run(as_dict=True)[0]
        answer.update(
            {
                "stock_cost": flt(stock_cost),
                "sales_30": flt(period.sales),
                "profit_30": flt(period.profit),
            }
        )
    return answer


@frappe.whitelist()
def phones(
    search: str = "",
    brand: str = "",
    status: str = "In Stock",
    sort: str = "new",
    start: int = 0,
    limit: int = PAGE_SIZE,
):
    frappe.only_for(("Phone Shop Owner", "Phone Shop Staff", "System Manager"))
    search = clean_text(search, "Search")
    brand = clean_text(brand, "Brand")
    status = status if status in ("In Stock", "Sold") else "In Stock"
    start = max(int(start or 0), 0)
    limit = max(1, min(500, limit))
    rows = _phone_query(search, brand, status, sort, start, limit).run(as_dict=True)
    return {
        "rows": [_phone_object(row) for row in rows[:limit]],
        "more": len(rows) > limit,
    }


@frappe.whitelist()
def lookup(imei: str):
    frappe.only_for(("Phone Shop Owner", "Phone Shop Staff", "System Manager"))
    imei = clean_imei(imei)
    serial_name = frappe.db.get_value("Serial No", imei, "name") or frappe.db.get_value(
        "Serial No", {"custom_imei_2": imei}, "name"
    )
    if not serial_name:
        return {"phone": None}
    rows = _phone_query_by_name(serial_name).run(as_dict=True)
    # A phone whose purchase was cancelled is neither in stock nor sold, so it can be added again.
    if not rows or not (rows[0].status == "Delivered" or (rows[0].status == "Active" and rows[0].warehouse)):
        return {"phone": None}
    history = frappe.get_all(
        "SRM Phone Movement",
        filters={"imei": serial_name, "cancelled": 0},
        fields=["movement", "party", "amount", "moved_on", "voucher_no"],
        order_by="moved_on desc",
        limit=20,
    )
    return {
        "phone": _phone_object(rows[0]),
        "history": [_movement_object(row) for row in history],
    }


@frappe.whitelist()
def movements(start: int = 0, limit: int = PAGE_SIZE):
    frappe.only_for(("Phone Shop Owner", "Phone Shop Staff", "System Manager"))
    start = max(int(start or 0), 0)
    limit = max(1, min(500, limit))
    movement = frappe.qb.DocType("SRM Phone Movement")
    item = frappe.qb.DocType("Item")
    rows = (
        frappe.qb.from_(movement)
        .join(item)
        .on(item.name == movement.item)
        .select(
            movement.imei,
            movement.movement,
            item.item_name.as_("model"),
            movement.party,
            movement.amount,
            movement.moved_on,
            movement.voucher_no,
        )
        .where(movement.cancelled == 0)
        .orderby(movement.moved_on, order=Order.desc)
        .orderby(movement.name)
        .limit(limit + 1)
        .offset(start)
    ).run(as_dict=True)
    return {
        "rows": [_movement_object(row) for row in rows[:limit]],
        "more": len(rows) > limit,
    }


@frappe.whitelist()
def model_images(model: str):
    frappe.only_for(("Phone Shop Owner", "Phone Shop Staff", "System Manager"))
    model = clean_text(model, "Model")
    if not model:
        frappe.throw("Model is required.")
    item = frappe.db.get_value(
        "Item", {"item_name": model, "custom_is_used_phone": 1}, ["image"], as_dict=True
    )
    if item and item.image:
        return {"saved": item.image, "images": [], "offline": False}
    return search_model_images(model)


@frappe.whitelist(methods=["GET"])
def customer_photo(imei: str, v: str = ""):
    frappe.only_for(("Phone Shop Owner", "Phone Shop Staff", "System Manager"))
    phone = lookup(imei)["phone"]
    photo = phone and frappe.db.get_value("Serial No", phone["imei"], "custom_customer_photo")
    file_name = photo and frappe.db.get_value(
        "File",
        {
            "file_url": photo,
            "is_private": 1,
            "attached_to_doctype": "Sales Invoice",
            "attached_to_name": phone["sales_invoice"],
        },
        "name",
    )
    if not file_name:
        frappe.throw("Customer photo not found.", frappe.DoesNotExistError)
    frappe.local.response.update(
        filename="customer.jpg",
        filecontent=frappe.get_doc("File", file_name).get_content(),
        type="download",
        display_content_as="inline",
    )
    frappe.local.response_headers["Cache-Control"] = "private, max-age=86400"


@frappe.whitelist(methods=["POST"])
def stock_in(data: dict | str):
    frappe.only_for(("Phone Shop Owner", "Phone Shop Staff", "System Manager"))
    serial_name = stock_in_phone(request_data(data))
    return _phone_object(_phone_query_by_name(serial_name).run(as_dict=True)[0])


@frappe.whitelist(methods=["POST"])
def stock_out(data: dict | str):
    frappe.only_for(("Phone Shop Owner", "Phone Shop Staff", "System Manager"))
    serial_name = stock_out_phone(request_data(data))
    return _phone_object(_phone_query_by_name(serial_name).run(as_dict=True)[0])


def _phone_query(search, brand, status, sort, start, limit):
    serial, item, query = _base_phone_query()
    condition = item.custom_is_used_phone == 1
    if status == "In Stock":
        condition &= (
            (serial.status == "Active")
            & serial.warehouse.isnotnull()
            & (serial.warehouse != "")
        )
    else:
        condition &= serial.status == "Delivered"
    if brand:
        condition &= item.brand == brand
    if search:
        like = f"%{search}%"
        condition &= (
            serial.name.like(like)
            | serial.custom_imei_2.like(like)
            | item.item_name.like(like)
            | serial.custom_colour.like(like)
            | serial.custom_customer_name.like(like)
            | serial.custom_customer_phone.like(like)
        )
    price = serial.custom_sold_price if status == "Sold" else serial.custom_selling_price
    order_field = price if sort in ("low", "high") else serial.modified
    order = Order.asc if sort == "low" else Order.desc
    return (
        query.where(condition)
        .orderby(order_field, order=order)
        .orderby(serial.name)
        .limit(limit + 1)
        .offset(start)
    )


def _phone_query_by_name(name):
    serial, item, query = _base_phone_query()
    return query.where((serial.name == name) & (item.custom_is_used_phone == 1)).limit(
        1
    )


def _base_phone_query():
    serial = frappe.qb.DocType("Serial No")
    item = frappe.qb.DocType("Item")
    fields = [
        serial.name.as_("imei"),
        serial.custom_imei_2.as_("imei2"),
        item.item_name.as_("model"),
        item.brand,
        serial.custom_ram.as_("ram"),
        serial.custom_storage.as_("storage"),
        serial.custom_colour.as_("colour"),
        serial.custom_phone_condition.as_("phone_condition"),
        serial.custom_battery_health.as_("battery_health"),
        serial.custom_selling_price.as_("selling_price"),
        serial.status,
        serial.warehouse,
        serial.custom_photo.as_("photo"),
        item.image.as_("item_image"),
        item.custom_image_credit.as_("image_credit"),
        serial.custom_in_date.as_("in_date"),
        serial.custom_out_date.as_("out_date"),
        serial.custom_sold_price.as_("sold_price"),
        serial.custom_customer_name.as_("customer_name"),
        serial.custom_customer_phone.as_("customer_phone"),
        serial.custom_customer_photo.as_("customer_photo_url"),
        serial.custom_payment_mode.as_("payment_mode"),
        serial.custom_sales_invoice.as_("sales_invoice"),
        serial.custom_phone_notes.as_("notes"),
        serial.custom_purchase_price.as_("purchase_price"),
        serial.custom_seller_name.as_("seller_name"),
        serial.custom_seller_phone.as_("seller_phone"),
        serial.custom_purchase_invoice.as_("purchase_invoice"),
    ]
    return (
        serial,
        item,
        frappe.qb.from_(serial)
        .join(item)
        .on(item.name == serial.item_code)
        .select(*fields),
    )


def _phone_object(row):
    phone = frappe._dict(row)
    phone.has_customer_photo = bool(phone.pop("customer_photo_url", None))
    phone.status = (
        "In Stock" if phone.status == "Active" and phone.warehouse else "Sold"
    )
    phone.image = phone.photo or phone.item_image
    phone.image_credit = None if phone.photo else phone.image_credit or None
    for key in ("warehouse", "item_image"):
        phone.pop(key, None)
    for key in (
        "photo",
        "image",
        "imei2",
        "brand",
        "ram",
        "storage",
        "colour",
        "phone_condition",
        "in_date",
        "out_date",
        "customer_name",
        "customer_phone",
        "payment_mode",
        "sales_invoice",
        "notes",
    ):
        phone[key] = (
            phone.get(key) or None if key not in ("notes",) else phone.get(key) or ""
        )
    for key in ("battery_health", "selling_price", "sold_price"):
        phone[key] = flt(phone.get(key))
    if not is_owner():
        for key in (
            "purchase_price",
            "seller_name",
            "seller_phone",
            "purchase_invoice",
        ):
            phone.pop(key, None)
    else:
        phone.purchase_price = flt(phone.purchase_price)
    return phone


def _movement_object(row):
    row = frappe._dict(row)
    if not is_owner() and row.movement == "IN":
        for key in ("party", "amount", "voucher_no"):
            row.pop(key, None)
    else:
        row.amount = flt(row.amount)
    return row
