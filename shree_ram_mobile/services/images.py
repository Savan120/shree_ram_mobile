import base64
import io
import re
from urllib.parse import urlparse

import frappe
import requests
from frappe.utils.file_manager import save_file
from PIL import Image, ImageOps

USER_AGENT = "ShreeRamMobile/1.0 (info@solufy.com)"
MAX_BYTES = 8 * 1024 * 1024
IMAGE_HOSTS = ("upload.wikimedia.org", "thumb.wikimedia.org")
IGNORED_WORDS = {"apple", "5g", "4g", "phone", "smartphone", "gb"}


def save_phone_photo(data_url, imei):
    if not data_url:
        return None
    return _save_jpeg(_decode_photo(data_url), f"phone-{imei}.jpg")


def prepare_customer_photo(data_url):
    if not data_url:
        return None
    return _jpeg_content(_decode_photo(data_url, "jpeg"), 1000, required_format="JPEG")


def _decode_photo(data_url, formats="jpeg|jpg|png|webp"):
    if not isinstance(data_url, str) or len(data_url) > 4 * ((MAX_BYTES + 2) // 3) + 32:
        frappe.throw("The photo is not valid or is too large.")
    match = re.fullmatch(
        rf"data:image/(?:{formats});base64,(.+)", data_url, re.I | re.S
    )
    if not match:
        frappe.throw("Phone photo is not valid.")
    try:
        content = base64.b64decode(match.group(1), validate=True)
    except ValueError, TypeError:
        frappe.throw("Phone photo is not valid.")
    return content


def save_model_image(url, item_code):
    if not url:
        return None
    parsed = urlparse(str(url))
    if parsed.scheme != "https" or parsed.hostname not in IMAGE_HOSTS:
        frappe.throw("The model photo website is not allowed.")
    response = requests.get(
        url,
        headers={"User-Agent": USER_AGENT},
        timeout=8,
        allow_redirects=False,
        stream=True,
    )
    response.raise_for_status()
    if int(response.headers.get("content-length") or 0) > MAX_BYTES:
        frappe.throw("The model photo is too large.")
    content = _read_limited(response)
    return _save_jpeg(content, f"model-{frappe.scrub(item_code)}.jpg")


def search_model_images(model):
    cache_key = f"srm:model-images:{frappe.generate_hash(model.lower(), 12)}"
    if cached := frappe.cache.get_value(cache_key):
        return cached
    results = []
    failures = 0
    for source in (_wikipedia_images, _commons_images):
        try:
            results.extend(source(model))
        except requests.RequestException:
            failures += 1
    unique = {row["url"]: row for row in results}
    ranked = sorted(unique.values(), key=lambda row: row.pop("score"), reverse=True)[:8]
    answer = {"saved": None, "images": ranked, "offline": failures == 2}
    frappe.cache.set_value(cache_key, answer, expires_in_sec=86400)
    return answer


def _wikipedia_images(model):
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": model,
        "gsrlimit": 12,
        "prop": "pageimages",
        "pithumbsize": 500,
    }
    data = requests.get(
        "https://en.wikipedia.org/w/api.php",
        params=params,
        headers={"User-Agent": USER_AGENT},
        timeout=8,
    ).json()
    return _page_results(
        model, data, "thumbnail", "https://en.wikipedia.org/?curid={pageid}"
    )


def _commons_images(model):
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": model,
        "gsrnamespace": 6,
        "gsrlimit": 12,
        "prop": "imageinfo",
        "iiprop": "url",
        "iiurlwidth": 500,
    }
    data = requests.get(
        "https://commons.wikimedia.org/w/api.php",
        params=params,
        headers={"User-Agent": USER_AGENT},
        timeout=8,
    ).json()
    rows = []
    for page in data.get("query", {}).get("pages", {}).values():
        info = (page.get("imageinfo") or [{}])[0]
        if row := _ranked_row(
            model,
            page.get("title", "").removeprefix("File:"),
            info.get("thumburl"),
            info.get("descriptionurl"),
        ):
            rows.append(row)
    return rows


def _page_results(model, data, image_key, credit_template):
    rows = []
    for page in data.get("query", {}).get("pages", {}).values():
        image = (page.get(image_key) or {}).get("source")
        credit = credit_template.format(pageid=page.get("pageid"))
        if row := _ranked_row(model, page.get("title", ""), image, credit):
            rows.append(row)
    return rows


def _ranked_row(model, title, url, credit):
    if not url or urlparse(url).hostname not in IMAGE_HOSTS:
        return None
    model_words = _words(model)
    title_words = _words(title)
    model_numbers = {
        word for word in model_words if any(char.isdigit() for char in word)
    }
    if model_numbers and not model_numbers.intersection(title_words):
        return None
    matched = len(model_words.intersection(title_words))
    if not matched:
        return None
    extra = len(title_words - model_words)
    exact = model_words.issubset(title_words) and extra <= 2
    return {
        "title": title[:140],
        "url": url,
        "credit": credit,
        "exact": exact,
        "score": matched * 10 - extra + (50 if exact else 0),
    }


def _words(value):
    return {
        word
        for word in re.findall(r"[a-z0-9]+", value.lower())
        if word not in IGNORED_WORDS and not re.fullmatch(r"\d+gb", word)
    }


def _read_limited(response):
    content = bytearray()
    for chunk in response.iter_content(65536):
        content.extend(chunk)
        if len(content) > MAX_BYTES:
            frappe.throw("The model photo is too large.")
    return bytes(content)


def _save_jpeg(content, filename):
    return save_file(filename, _jpeg_content(content, 900), None, None, is_private=0).file_url


def _jpeg_content(content, longest_side, required_format=None):
    if len(content) > MAX_BYTES:
        frappe.throw("The photo is too large.")
    try:
        with Image.open(io.BytesIO(content)) as source:
            if source.width * source.height > 25_000_000:
                frappe.throw("The photo is too large.")
            if required_format and source.format != required_format:
                frappe.throw("Customer photo must be a JPEG.")
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((longest_side, longest_side), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=86, optimize=True)
    except (OSError, ValueError, Image.DecompressionBombError):
        frappe.throw("The photo is not valid.")
    return output.getvalue()
