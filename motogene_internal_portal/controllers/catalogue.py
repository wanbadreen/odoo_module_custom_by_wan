import base64
import binascii
import math
import hashlib
import json
import logging
import re

from odoo.exceptions import UserError
from psycopg2 import errors as pg_errors

from odoo import fields, http
from odoo.http import request
from odoo.tools.float_utils import float_compare

from .internal_portal import MotoGeneInternalPortal

_logger = logging.getLogger(__name__)


def _product_image_uri(value):
    """Build a safe inline image from Odoo's base64 binary field."""
    if not value:
        return ""
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError, binascii.Error):
        return ""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif raw.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif raw.startswith((b"GIF87a", b"GIF89a")):
        mime = "image/gif"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        return ""
    return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))


class MotoGeneInternalCatalogue(MotoGeneInternalPortal):

    def _get_catalogue_domain(self, context):
        company = context["config"].company_id
        role_field = ("internal_portal_allow_boss"
                      if context["role"] == "boss"
                      else "internal_portal_allow_staff")
        return [
            ("active", "=", True),
            ("sale_ok", "=", True),
            ("is_storable", "=", True),
            ("internal_portal_published", "=", True),
            (role_field, "=", True),
            "|", ("company_id", "=", False),
            ("company_id", "=", company.id),
        ]

    def _purchase_limit(self, context, product):
        return (product.internal_portal_boss_limit if context["role"] == "boss"
                else product.internal_portal_staff_limit)

    def _get_catalogue_products(self, context, query="", stock_filter="all"):
        config = context["config"]
        company = config.company_id
        warehouse = config.warehouse_id
        Product = request.env["product.product"].sudo().with_company(company).with_context(
            allowed_company_ids=[company.id],
            location=warehouse.lot_stock_id.id,
        )
        pricelist = context["pricelist"].with_company(company)
        domain = self._get_catalogue_domain(context)
        if query:
            domain += ["|", ("name", "ilike", query), ("default_code", "ilike", query)]
        products = Product.search(domain, order="name, id")
        result = []
        for product in products:
            price, rule_id = pricelist._get_product_price_rule(
                product, 1.0, uom=product.uom_id,
            )
            if not rule_id or not math.isfinite(price) or price < 0:
                continue
            in_stock = float_compare(product.free_qty, 1.0,
                                     precision_rounding=product.uom_id.rounding) >= 0
            if stock_filter == "in" and not in_stock:
                continue
            if stock_filter == "out" and in_stock:
                continue
            result.append({
                "id": product.id,
                "name": product.with_context(display_default_code=False).display_name,
                "sku": product.default_code or "",
                "price_display": "%s %.*f" % (
                    pricelist.currency_id.name,
                    pricelist.currency_id.decimal_places,
                    pricelist.currency_id.round(price),
                ),
                "in_stock": in_stock,
                "purchase_limit": self._purchase_limit(context, product),
                "image_uri": _product_image_uri(product.image_256),
            })
        return result

    @http.route("/internal/shop", type="http", auth="user",
                methods=["GET"], website=True, sitemap=False)
    def internal_shop(self, q="", stock="all", **kwargs):
        context = self._get_portal_context()
        if not context:
            return self._render_page(
                "motogene_internal_portal.portal_access_denied", status=403)
        query = str(q or "").strip()[:100]
        stock_filter = stock if stock in ("all", "in", "out") else "all"
        products = self._get_catalogue_products(context, query, stock_filter)
        return self._render_page("motogene_internal_portal.portal_catalogue", {
            "products": products,
            "query": query,
            "stock_filter": stock_filter,
            "product_count": len(products),
            "pricelist_name": context["pricelist"].name,
            "csrf_token": request.csrf_token(),
        })

    def _cart_owner_domain(self, context):
        return [
            ("user_id", "=", request.env.uid),
            ("partner_id", "=", context["partner"].id),
            ("company_id", "=", context["config"].company_id.id),
        ]

    def _cart_record(self, context, create=False):
        company = context["config"].company_id
        Cart = request.env["motogene.internal.cart"].sudo().with_company(company)
        domain = self._cart_owner_domain(context)
        cart = Cart.search(domain, limit=1)
        if not cart and create:
            cart = Cart.create({
                "user_id": request.env.uid,
                "partner_id": context["partner"].id,
                "company_id": company.id,
            })
        return cart

    def _cart_product(self, context, product_id):
        company = context["config"].company_id
        return request.env["product.product"].sudo().with_company(company).with_context(
            allowed_company_ids=[company.id],
            location=context["config"].warehouse_id.lot_stock_id.id,
        ).search(self._get_catalogue_domain(context) + [("id", "=", product_id)], limit=1)

    def _cart_quote(self, context, product, quantity):
        if not product:
            return None, "unavailable"
        if not 1 <= quantity <= 1000000:
            return None, "quantity"
        limit = self._purchase_limit(context, product)
        if limit and quantity > limit:
            return None, "limit"
        pricelist = context["pricelist"].with_company(context["config"].company_id)
        price, rule_id = pricelist._get_product_price_rule(product, quantity, uom=product.uom_id)
        if not rule_id or not math.isfinite(price) or price < 0:
            return None, "price"
        if not math.isfinite(product.free_qty) or product.free_qty < quantity:
            return None, "stock"
        return price, ""

    def _cart_money(self, currency, amount):
        return "%s %.*f" % (currency.name, currency.decimal_places, currency.round(amount))

    def _cart_errors(self):
        return {
            "unavailable": "This product is no longer available for your account.",
            "quantity": "Enter a valid positive whole-number quantity.",
            "price": "No valid price is available for this quantity.",
            "stock": "Insufficient available stock for the requested quantity.",
            "limit": "The requested quantity exceeds the purchase limit for this product.",
            "operation": "Invalid cart operation.",
            "delivery": "Select an available delivery method.",
            "recipient": "Complete all required recipient details with a valid Malaysian postcode, state and phone number.",
            "empty": "Your cart is empty.",
            "review": "Resolve unavailable items before reviewing your purchase.",
            "changed": "Your purchase details changed. Review them again before confirming.",
            "failed": "Purchase could not be confirmed. Your cart has been retained. Contact Operations.",
            "disabled": "Purchase confirmation is not currently enabled.",
            "custom_price": "Enter a valid nonnegative unit price with the currency decimal precision.",
            "custom_pending": "Custom pricing requires a purchase approval request. Remove custom prices to place a standard purchase.",
            "reason": "Enter a reason for the price request (up to 2000 characters).",
        }

    def _cart_summary(self, context, cart):
        currency = context["pricelist"].currency_id
        messages = self._cart_errors()
        lines = []
        total = 0.0
        all_valid = bool(cart and cart.line_ids)
        total_quantity = 0
        requested_total = 0.0
        has_custom_price = bool(cart and any(cart.line_ids.mapped("custom_price_enabled")))
        is_boss = context["role"] == "boss"
        for line in cart.line_ids:
            total_quantity += line.quantity
            product = self._cart_product(context, line.product_id.id)
            price, problem = self._cart_quote(context, product, line.quantity)
            subtotal = currency.round(price * line.quantity) if price is not None else None
            if problem:
                all_valid = False
            else:
                total += subtotal
            requested_price = line.custom_unit_price if is_boss and line.custom_price_enabled else price
            requested_subtotal = (currency.round(requested_price * line.quantity)
                                  if requested_price is not None else None)
            if not problem and requested_subtotal is not None:
                requested_total += requested_subtotal
            lines.append({
                "original_unit_price": price,
                "requested_unit_price": requested_price,
                "custom_price_enabled": bool(line.custom_price_enabled),
                "custom_input": ("%.*f" % (currency.decimal_places, line.custom_unit_price)
                                 if is_boss and line.custom_price_enabled else
                                 ("%.*f" % (currency.decimal_places, currency.round(price))
                                  if price is not None else "")),
                "requested_price_display": self._cart_money(currency, requested_price)
                                           if is_boss and requested_price is not None else "",
                "requested_subtotal_display": self._cart_money(currency, requested_subtotal)
                                              if is_boss and requested_subtotal is not None else "",
                "product_id": line.product_id.id,
                "name": product.with_context(display_default_code=False).display_name if product else "Unavailable product",
                "sku": product.default_code or "" if product else "",
                "image_uri": _product_image_uri(product.image_256) if product else "",
                "quantity": line.quantity,
                "purchase_limit": self._purchase_limit(context, product) if product else 0,
                "price_display": self._cart_money(currency, price) + " / unit" if price is not None else "",
                "subtotal_display": self._cart_money(currency, subtotal) if subtotal is not None else "",
                "error": messages.get(problem, ""),
            })
        return {
            "lines": lines,
            "all_valid": all_valid,
            "total_quantity": total_quantity,
            "total_display": self._cart_money(currency, total),
            "total_amount": currency.round(total),
            "is_boss": is_boss,
            "has_custom_price": has_custom_price,
            "requested_total_display": self._cart_money(currency, requested_total) if is_boss else "",
            "requested_total_amount": currency.round(requested_total),
            "currency_step": "%.*f" % (currency.decimal_places, currency.rounding),
        }

    @http.route("/internal/cart", type="http", auth="user",
                methods=["GET"], website=True, sitemap=False)
    def internal_cart(self, error="", **kwargs):
        context = self._get_portal_context()
        if not context:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        cart = self._cart_record(context)
        summary = self._cart_summary(context, cart)
        messages = self._cart_errors()
        return self._render_page("motogene_internal_portal.portal_cart", {
            **summary,
            "pricelist_name": context["pricelist"].name,
            "csrf_token": request.csrf_token(),
            "error": messages.get(error, ""),
            "delivery": self._delivery_values(context, cart),
            "delivery_saved": kwargs.get("delivery_saved") == "1",
        })

    @http.route("/internal/cart/change", type="http", auth="user",
                methods=["POST"], csrf=True, website=True, sitemap=False)
    def internal_cart_change(self, product_id="", quantity="", operation="", **kwargs):
        context = self._get_portal_context()
        if not context:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        def redirect(problem=""):
            return request.redirect("/internal/cart" + ("?error=" + problem if problem else ""), code=303)

        if operation not in ("add", "set", "remove"):
            return redirect("operation")
        try:
            pid = int(product_id)
            if not 1 <= pid <= 2147483647:
                return redirect("unavailable")
            qty = int(quantity) if operation != "remove" else 0
        except (ValueError, TypeError, OverflowError):
            return redirect("quantity")
        if operation != "remove" and not 1 <= qty <= 1000000:
            return redirect("quantity")

        # Serialize writes by the authenticated owner, including first cart creation.
        request.env.cr.execute("SELECT id FROM res_users WHERE id = %s FOR UPDATE", (request.env.uid,))
        cart = self._cart_record(context)
        line = cart.line_ids.filtered(lambda item: item.product_id.id == pid)
        if operation == "remove":
            if line:
                line.unlink()
            return redirect()
        if operation == "set" and not line:
            return redirect("unavailable")
        new_qty = qty + (line.quantity if line else 0) if operation == "add" else qty
        product = self._cart_product(context, pid)
        price, problem = self._cart_quote(context, product, new_qty)
        if problem:
            return redirect(problem)
        if not cart:
            cart = self._cart_record(context, create=True)
        if line:
            line.write({"quantity": new_qty})
        else:
            request.env["motogene.internal.cart.line"].sudo().with_company(cart.company_id).create({
                "cart_id": cart.id, "product_id": product.id, "quantity": new_qty,
            })
        return redirect()


    @http.route("/internal/cart/custom-price", type="http", auth="user",
                methods=["POST"], csrf=True, website=True, sitemap=False)
    def internal_cart_custom_price(self, product_id="", operation="", unit_price="", **kwargs):
        def fail(problem=""):
            return request.redirect("/internal/cart" + ("?error=" + problem if problem else ""), code=303)

        request.env.cr.execute("SELECT id FROM res_users WHERE id = %s FOR UPDATE", (request.env.uid,))
        context = self._get_portal_context()
        if not context:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        if operation not in ("set", "clear"):
            return fail("operation")
        if operation == "set" and context["role"] != "boss":
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        try:
            pid = int(product_id)
            if not 1 <= pid <= 2147483647:
                return fail("unavailable")
        except (ValueError, TypeError, OverflowError):
            return fail("unavailable")
        cart = self._cart_record(context)
        line = cart.line_ids.filtered(lambda item: item.product_id.id == pid)
        if not line:
            return fail("unavailable")
        if operation == "clear":
            line.write({"custom_price_enabled": False, "custom_unit_price": 0.0})
            return fail()

        product = self._cart_product(context, pid)
        original, problem = self._cart_quote(context, product, line.quantity)
        if problem:
            return fail(problem)
        currency = context["pricelist"].currency_id
        raw = str(unit_price or "").strip()
        # Technical precision bound, not a commercial minimum or discount limit.
        pattern = r"[0-9]{1,12}" + (r"(?:\.[0-9]{1,%d})?" % currency.decimal_places
                                   if currency.decimal_places else "")
        if not re.fullmatch(pattern, raw):
            return fail("custom_price")
        price = currency.round(float(raw))
        if not math.isfinite(price) or price < 0:
            return fail("custom_price")
        if currency.is_zero(price - currency.round(original)):
            line.write({"custom_price_enabled": False, "custom_unit_price": 0.0})
        else:
            line.write({"custom_price_enabled": True, "custom_unit_price": price})
        return fail()

    def _allowed_delivery_methods(self, context):
        config = context["config"]
        partner = context["partner"]
        return {
            "pickup": bool(config.allow_pickup and partner.internal_portal_allow_pickup),
            "gdex": bool(config.allow_gdex and partner.internal_portal_allow_gdex),
        }

    def _delivery_values(self, context, cart):
        allowed = self._allowed_delivery_methods(context)
        country = request.env.ref("base.my").sudo()
        states = request.env["res.country.state"].sudo().search(
            [("country_id", "=", country.id)], order="name")
        return {
            "allow_pickup": allowed["pickup"],
            "allow_gdex": allowed["gdex"],
            "method": cart.delivery_method if cart else "pickup",
            "name": cart.recipient_name or "" if cart else "",
            "phone": cart.recipient_phone or "" if cart else "",
            "street": cart.recipient_street or "" if cart else "",
            "street2": cart.recipient_street2 or "" if cart else "",
            "postcode": cart.recipient_postcode or "" if cart else "",
            "city": cart.recipient_city or "" if cart else "",
            "state_id": cart.recipient_state_id.id if cart else False,
            "state_name": cart.recipient_state_id.name or "" if cart else "",
            "states": [{"id": state.id, "name": state.name} for state in states],
        }

    @http.route("/internal/cart/delivery", type="http", auth="user",
                methods=["POST"], csrf=True, website=True, sitemap=False)
    def internal_cart_delivery(self, method="", **kwargs):
        context = self._get_portal_context()
        if not context:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)

        def fail(problem):
            return request.redirect("/internal/cart?error=" + problem, code=303)

        request.env.cr.execute("SELECT id FROM res_users WHERE id = %s FOR UPDATE", (request.env.uid,))
        cart = self._cart_record(context)
        if not cart or not cart.line_ids:
            return fail("empty")

        allowed = self._allowed_delivery_methods(context)
        if method not in allowed or not allowed[method]:
            return fail("delivery")

        values = {"delivery_method": method}
        fields_limits = {
            "recipient_name": 120, "recipient_phone": 30,
            "recipient_street": 200, "recipient_street2": 200,
            "recipient_postcode": 5, "recipient_city": 100,
        }
        for field, maximum in fields_limits.items():
            value = str(kwargs.get(field) or "").strip() if method == "gdex" else ""
            if len(value) > maximum:
                return fail("recipient")
            values[field] = value
        values["recipient_state_id"] = False

        if method == "gdex":
            if any(not values[field] for field in fields_limits if field != "recipient_street2"):
                return fail("recipient")
            postcode = values["recipient_postcode"]
            phone = values["recipient_phone"]
            digits = "".join(c for c in phone if c in "0123456789")
            if len(postcode) != 5 or any(c not in "0123456789" for c in postcode):
                return fail("recipient")
            if not 7 <= len(digits) <= 15 or any(c not in "0123456789+ -()" for c in phone):
                return fail("recipient")
            try:
                state_id = int(kwargs.get("recipient_state_id", ""))
                if not 1 <= state_id <= 2147483647:
                    return fail("recipient")
            except (ValueError, TypeError, OverflowError):
                return fail("recipient")
            state = request.env["res.country.state"].sudo().search([
                ("id", "=", state_id),
                ("country_id", "=", request.env.ref("base.my").id),
            ], limit=1)
            if not state:
                return fail("recipient")
            values["recipient_state_id"] = state.id

        cart.write(values)
        return request.redirect("/internal/cart?delivery_saved=1", code=303)

    def _checkout_delivery_problem(self, context, cart):
        allowed = self._allowed_delivery_methods(context)
        if cart.delivery_method == "pickup":
            return "" if allowed["pickup"] else "delivery"
        if cart.delivery_method != "gdex" or not allowed["gdex"]:
            return "delivery"
        required = {
            "recipient_name": 120,
            "recipient_phone": 30,
            "recipient_street": 200,
            "recipient_postcode": 5,
            "recipient_city": 100,
        }
        for field, maximum in required.items():
            value = (cart[field] or "").strip()
            if not value or len(value) > maximum:
                return "recipient"
        if len(cart.recipient_street2 or "") > 200:
            return "recipient"
        postcode = cart.recipient_postcode
        phone = cart.recipient_phone
        digits = "".join(c for c in phone if c in "0123456789")
        if len(postcode) != 5 or any(c not in "0123456789" for c in postcode):
            return "recipient"
        if not 7 <= len(digits) <= 15 or any(c not in "0123456789+ -()" for c in phone):
            return "recipient"
        if not cart.recipient_state_id or cart.recipient_state_id.country_id != request.env.ref("base.my").sudo():
            return "recipient"
        return ""

    @http.route("/internal/checkout", type="http", auth="user",
                methods=["GET"], website=True, sitemap=False)
    def internal_checkout(self, **kwargs):
        context = self._get_portal_context()
        if not context:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        cart = self._cart_record(context)
        if not cart or not cart.line_ids:
            return request.redirect("/internal/cart?error=empty", code=303)
        summary = self._cart_summary(context, cart)
        if not summary["all_valid"]:
            return request.redirect("/internal/cart?error=review", code=303)
        problem = self._checkout_delivery_problem(context, cart)
        if problem:
            return request.redirect("/internal/cart?error=" + problem, code=303)
        return self._render_page("motogene_internal_portal.portal_checkout", {
            **summary,
            "customer_name": context["partner"].name,
            "pricelist_name": context["pricelist"].name,
            "delivery": self._delivery_values(context, cart),
            "confirmation_enabled": context["config"].purchase_confirmation_enabled,
            "review_token": self._review_token(context, cart, summary),
            "csrf_token": request.csrf_token(),
            "delivery_display": self._cart_money(context["pricelist"].currency_id, 0.0)
                                if cart.delivery_method == "pickup" else "Free Delivery",
        })


    def _review_token(self, context, cart, summary):
        # Tie confirmation to saved details, price and cart revision, not browser amounts.
        payload = {
            "owner": request.env.uid,
            "cart": cart.id,
            "revision": str(cart.write_date),
            "lines": [(line["product_id"], line["quantity"], line["price_display"],
                       line["subtotal_display"]) for line in summary["lines"]],
            "line_revisions": [(line.id, str(line.write_date)) for line in cart.line_ids],
            "pricelist": context["pricelist"].id,
            "warehouse": context["config"].warehouse_id.id,
            "company": context["config"].company_id.id,
            "currency": context["pricelist"].currency_id.id,
            "role": context["role"],
            "price_snapshot": [(line["product_id"], line["original_unit_price"],
                                line["requested_unit_price"], line["custom_price_enabled"])
                               for line in summary["lines"]],
            "delivery": {key: cart[key] or "" for key in (
                "delivery_method", "recipient_name", "recipient_phone", "recipient_street",
                "recipient_street2", "recipient_postcode", "recipient_city")},
            "state": cart.recipient_state_id.id,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def _purchase_request_owner_domain(self, context):
        return [
            ("user_id", "=", request.env.uid),
            ("partner_id", "=", context["partner"].id),
            ("company_id", "=", context["config"].company_id.id),
        ]

    @http.route("/internal/checkout/request", type="http", auth="user",
                methods=["POST"], csrf=True, website=True, sitemap=False)
    def internal_checkout_request(self, review_token="", reviewed="", reason="", **kwargs):
        def fail(problem):
            return request.redirect("/internal/cart?error=" + problem, code=303)

        request.env.cr.execute("SELECT id FROM res_users WHERE id = %s FOR UPDATE", (request.env.uid,))
        context = self._get_portal_context()
        if not context or context["role"] != "boss":
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        config = context["config"]
        if not config.purchase_confirmation_enabled:
            return fail("disabled")
        if reviewed != "yes" or not re.fullmatch(r"[0-9a-f]{64}", review_token or ""):
            return fail("changed")
        reason = str(reason or "").strip()
        if not reason or len(reason) > 2000:
            return fail("reason")
        company = config.company_id
        Purchase = request.env["motogene.internal.purchase.request"].sudo().with_company(company).with_context(
            allowed_company_ids=[company.id])
        owner = self._purchase_request_owner_domain(context)
        # Serialize submission with every other cart mutation for this owner.
        previous = Purchase.search(owner + [("submission_reference", "=", review_token)], limit=1)
        if previous:
            return request.redirect("/internal/request/success?reference=" + review_token, code=303)
        cart = self._cart_record(context)
        if not cart or not cart.line_ids:
            return fail("empty")
        summary = self._cart_summary(context, cart)
        if not summary["all_valid"]:
            return fail("review")
        problem = self._checkout_delivery_problem(context, cart)
        if problem:
            return fail(problem)
        if not summary["has_custom_price"] or review_token != self._review_token(context, cart, summary):
            return fail("changed")
        currency = context["pricelist"].currency_id
        try:
            with request.env.cr.savepoint():
                lines = []
                for item in summary["lines"]:
                    product = self._cart_product(context, item["product_id"])
                    if not product:
                        raise UserError("Product unavailable.")
                    original = item["original_unit_price"]
                    requested_price = item["requested_unit_price"]
                    if not all(math.isfinite(p) and p >= 0 for p in (original, requested_price)):
                        raise UserError("Invalid price.")
                    lines.append((0, 0, {
                        "product_id": product.id,
                        "product_name": product.display_name,
                        "uom_id": product.uom_id.id,
                        "quantity": item["quantity"],
                        "original_unit_price": original,
                        "requested_unit_price": requested_price,
                    }))
                values = {
                    "submission_reference": review_token,
                    "user_id": request.env.uid,
                    "partner_id": context["partner"].id,
                    "company_id": company.id,
                    "warehouse_id": config.warehouse_id.id,
                    "pricelist_id": context["pricelist"].id,
                    "currency_id": currency.id,
                    "reason": reason,
                    "state": "pending",
                    "line_ids": lines,
                    "delivery_method": cart.delivery_method,
                }
                if cart.delivery_method == "gdex":
                    values.update({key: cart[key] for key in (
                        "recipient_name", "recipient_phone", "recipient_street",
                        "recipient_street2", "recipient_postcode", "recipient_city")})
                    values["recipient_state_id"] = cart.recipient_state_id.id
                purchase = Purchase.with_context(mail_create_nosubscribe=True, mail_create_nolog=True).create(values)
                if not currency.is_zero(purchase.original_total - summary["total_amount"]) or not currency.is_zero(
                        purchase.requested_total - summary["requested_total_amount"]):
                    raise UserError("Request total differs from reviewed subtotal.")
                config._queue_internal_notification("request_submitted", purchase=purchase)
                cart.line_ids.unlink()
                cart.write({
                    "delivery_method": "pickup", "recipient_name": False,
                    "recipient_phone": False, "recipient_street": False,
                    "recipient_street2": False, "recipient_postcode": False,
                    "recipient_city": False, "recipient_state_id": False,
                })
        except (pg_errors.SerializationFailure, pg_errors.DeadlockDetected):
            raise
        except Exception:
            _logger.exception("Internal purchase request failed for user %s", request.env.uid)
            return fail("failed")
        return request.redirect("/internal/request/success?reference=" + review_token, code=303)

    @http.route("/internal/request/success", type="http", auth="user",
                methods=["GET"], website=True, sitemap=False)
    def internal_request_success(self, reference="", **kwargs):
        context = self._get_portal_context()
        if not context or context["role"] != "boss":
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        purchase = request.env["motogene.internal.purchase.request"].sudo().search(
            self._purchase_request_owner_domain(context) + [("submission_reference", "=", reference)], limit=1
        ) if re.fullmatch(r"[0-9a-f]{64}", reference or "") else False
        if not purchase:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        return self._render_page("motogene_internal_portal.portal_request_success", {
            "request_name": purchase.name,
            "original_total": self._cart_money(purchase.currency_id, purchase.original_total),
            "requested_total": self._cart_money(purchase.currency_id, purchase.requested_total),
            "request_state": dict(purchase._fields["state"].selection).get(purchase.state, purchase.state),
        })

    def _request_history_values(self, purchase, detail=False):
        currency = purchase.currency_id
        states = dict(purchase._fields["state"].selection)
        values = {
            "reference": purchase.submission_reference,
            "name": purchase.name,
            "state": purchase.state,
            "state_label": states.get(purchase.state, purchase.state),
            "requested_at": fields.Datetime.context_timestamp(
                request.env.user, purchase.requested_at).strftime("%d %b %Y, %H:%M") if purchase.requested_at else "",
            "original_total": self._cart_money(currency, purchase.original_total),
            "requested_total": self._cart_money(currency, purchase.requested_total),
            "order_name": purchase.sale_order_id.name or "",
            "can_cancel": purchase.state == "pending" and not purchase.sale_order_id,
            "decision_unread": purchase.decision_unread and purchase.state in ("approved", "rejected"),
        }
        if detail:
            values.update({
                "reason": purchase.reason or "",
                "rejection_reason": purchase.rejection_reason or "",
                "reviewed_at": fields.Datetime.context_timestamp(
                    request.env.user, purchase.reviewed_at).strftime("%d %b %Y, %H:%M") if purchase.reviewed_at else "",
                "cancelled_at": fields.Datetime.context_timestamp(
                    request.env.user, purchase.cancelled_at).strftime("%d %b %Y, %H:%M") if purchase.cancelled_at else "",
                "delivery_method": "GDEX Normal Delivery" if purchase.delivery_method == "gdex" else "Self Collection",
                "recipient": [value for value in (
                    purchase.recipient_name, purchase.recipient_phone, purchase.recipient_street,
                    purchase.recipient_street2, purchase.recipient_postcode, purchase.recipient_city,
                    purchase.recipient_state_id.name, "Malaysia",
                ) if value] if purchase.delivery_method == "gdex" else [],
                "delivery_names": ", ".join(purchase.picking_ids.filtered(
                    lambda p: p.picking_type_code == "outgoing" and p.state != "cancel").mapped("name")),
                "lines": [{
                    "name": line.product_name,
                    "quantity": line.quantity,
                    "original_price": self._cart_money(currency, line.original_unit_price),
                    "requested_price": self._cart_money(currency, line.requested_unit_price),
                    "subtotal": self._cart_money(currency, line.requested_subtotal),
                } for line in purchase.line_ids],
            })
        return values

    def _owned_purchase_request(self, context, reference):
        Purchase = request.env["motogene.internal.purchase.request"].sudo()
        if not re.fullmatch(r"[0-9a-f]{64}", reference or ""):
            return Purchase.browse()
        return Purchase.search(self._purchase_request_owner_domain(context) + [
            ("submission_reference", "=", reference),
        ], limit=1)

    @http.route("/internal/requests", type="http", auth="user",
                methods=["GET"], website=True, sitemap=False)
    def internal_request_history(self, state="all", page="1", **kwargs):
        context = self._get_portal_context()
        if not context or context["role"] != "boss":
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        states = ("all", "pending", "approved", "rejected", "cancelled")
        state = state if state in states else "all"
        try:
            page = max(1, min(int(page), 1000000))
        except (ValueError, TypeError, OverflowError):
            page = 1
        domain = self._purchase_request_owner_domain(context)
        if state != "all":
            domain.append(("state", "=", state))
        Purchase = request.env["motogene.internal.purchase.request"].sudo()
        size = 20
        total = Purchase.search_count(domain)
        pages = max(1, (total + size - 1) // size)
        page = min(page, pages)
        purchases = Purchase.search(domain, order="id desc", limit=size, offset=(page - 1) * size)
        return self._render_page("motogene_internal_portal.portal_request_history", {
            "purchases": [self._request_history_values(p) for p in purchases],
            "state": state, "page": page, "pages": pages,
            "filters": [("all", "All"), ("pending", "Pending"), ("approved", "Approved"),
                        ("rejected", "Rejected"), ("cancelled", "Cancelled")],
        })

    @http.route("/internal/requests/detail", type="http", auth="user",
                methods=["GET"], website=True, sitemap=False)
    def internal_request_detail(self, reference="", error="", **kwargs):
        context = self._get_portal_context()
        if not context or context["role"] != "boss":
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        purchase = self._owned_purchase_request(context, reference)
        if not purchase:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        return self._render_page("motogene_internal_portal.portal_request_detail", {
            "purchase": self._request_history_values(purchase, detail=True),
            "csrf_token": request.csrf_token(),
            "error": "Only pending requests can be cancelled." if error == "state" else "",
        })

    @http.route("/internal/requests/read", type="http", auth="user",
                methods=["POST"], csrf=True, website=True, sitemap=False)
    def internal_request_mark_read(self, reference="", **kwargs):
        context = self._get_portal_context()
        if not context or context["role"] != "boss":
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        purchase = self._owned_purchase_request(context, reference)
        if not purchase:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        request.env.cr.execute(
            "SELECT id FROM motogene_internal_purchase_request WHERE id = %s FOR UPDATE", (purchase.id,))
        purchase.invalidate_recordset()
        context = self._get_portal_context()
        if not context or context["role"] != "boss" or not self._owned_purchase_request(context, reference):
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        if purchase.state in ("approved", "rejected") and purchase.decision_unread:
            purchase.write({"decision_unread": False, "decision_read_at": fields.Datetime.now()})
        return request.redirect("/internal/requests/detail?reference=" + reference, code=303)

    @http.route("/internal/requests/cancel", type="http", auth="user",
                methods=["POST"], csrf=True, website=True, sitemap=False)
    def internal_request_cancel(self, reference="", confirmed="", **kwargs):
        context = self._get_portal_context()
        if not context or context["role"] != "boss":
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        purchase = self._owned_purchase_request(context, reference)
        if not purchase:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        # Same row lock as admin approve/reject: only one transition may win.
        request.env.cr.execute(
            "SELECT id FROM motogene_internal_purchase_request WHERE id = %s FOR UPDATE", (purchase.id,))
        purchase.invalidate_recordset()
        context = self._get_portal_context()
        if not context or context["role"] != "boss" or not self._owned_purchase_request(context, reference):
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        url = "/internal/requests/detail?reference=" + reference
        if purchase.state == "cancelled":
            return request.redirect(url, code=303)
        if confirmed != "yes" or purchase.state != "pending" or purchase.sale_order_id:
            return request.redirect(url + "&error=state", code=303)
        purchase.with_context(mail_create_nosubscribe=True).write({
            "state": "cancelled", "cancelled_at": fields.Datetime.now(),
        })
        return request.redirect(url, code=303)

    @http.route("/internal/checkout/confirm", type="http", auth="user",
                methods=["POST"], csrf=True, website=True, sitemap=False)
    def internal_checkout_confirm(self, review_token="", reviewed="", **kwargs):
        def fail(problem):
            return request.redirect("/internal/cart?error=" + problem, code=303)

        request.env.cr.execute("SELECT id FROM res_users WHERE id = %s FOR UPDATE", (request.env.uid,))
        context = self._get_portal_context()
        if not context:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        if not context["config"].purchase_confirmation_enabled:
            return fail("disabled")
        if reviewed != "yes" or len(review_token) != 64 or any(c not in "0123456789abcdef" for c in review_token):
            return fail("changed")
        company = context["config"].company_id
        partner = context["partner"]
        Order = request.env["sale.order"].sudo().with_company(company).with_context(
            allowed_company_ids=[company.id])
        owner_domain = [
            ("is_internal_portal_order", "=", True),
            ("internal_portal_user_id", "=", request.env.uid),
            ("partner_id", "=", partner.id),
            ("company_id", "=", company.id),
        ]
        previous = Order.search(owner_domain + [
            ("internal_portal_submission", "=", review_token)], limit=1)
        if previous:
            return request.redirect("/internal/purchase/success?reference=" + review_token, code=303)
        cart = self._cart_record(context)
        if not cart or not cart.line_ids:
            return fail("empty")
        summary = self._cart_summary(context, cart)
        if not summary["all_valid"]:
            return fail("review")
        problem = self._checkout_delivery_problem(context, cart)
        if problem:
            return fail(problem)
        if summary["has_custom_price"]:
            return fail("custom_pending")
        if review_token != self._review_token(context, cart, summary):
            return fail("changed")

        try:
            with request.env.cr.savepoint():
                shipping = partner
                if cart.delivery_method == "gdex":
                    shipping = request.env["res.partner"].sudo().with_company(company).create({
                        "name": cart.recipient_name,
                        "type": "delivery",
                        "parent_id": partner.id,
                        "company_id": company.id,
                        "phone": cart.recipient_phone,
                        "street": cart.recipient_street,
                        "street2": cart.recipient_street2,
                        "zip": cart.recipient_postcode,
                        "city": cart.recipient_city,
                        "state_id": cart.recipient_state_id.id,
                        "country_id": request.env.ref("base.my").id,
                    })
                delivery_type = "Normal" if cart.delivery_method == "gdex" else "Pickup"
                lines = []
                for item in cart.line_ids:
                    product = self._cart_product(context, item.product_id.id)
                    price, problem = self._cart_quote(context, product, item.quantity)
                    if problem:
                        raise UserError("Cart changed.")
                    lines.append((0, 0, {
                        "product_id": product.id,
                        "product_uom_qty": item.quantity,
                        "product_uom": product.uom_id.id,
                        "price_unit": price,
                        "discount": 0.0,
                    }))
                order = Order.create({
                    "partner_id": partner.id,
                    "partner_invoice_id": partner.address_get(["invoice"])["invoice"],
                    "partner_shipping_id": shipping.id,
                    "company_id": company.id,
                    "warehouse_id": context["config"].warehouse_id.id,
                    "pricelist_id": context["pricelist"].id,
                    "x_studio_order_type": delivery_type,
                    "is_internal_portal_order": True,
                    "internal_portal_user_id": request.env.uid,
                    "internal_portal_submission": review_token,
                    "origin": "Internal Portal",
                    "order_line": lines,
                })
                order._internal_assert_no_rewards()
                if not company.currency_id.is_zero(order.amount_total - summary["total_amount"]):
                    raise UserError("Order total differs from reviewed product subtotal.")
                order.action_confirm()
                order._internal_assert_no_rewards()
                if not company.currency_id.is_zero(order.amount_total - summary["total_amount"]):
                    raise UserError("Confirmed order total differs from review.")
                if order.state != "sale":
                    raise UserError("Sales order was not confirmed.")
                deliveries = order.picking_ids.filtered(
                    lambda picking: picking.picking_type_code == "outgoing"
                    and picking.state != "cancel")
                if not deliveries:
                    raise UserError("No outgoing delivery was generated.")
                deliveries.write({"x_studio_order_type": delivery_type, "partner_id": shipping.id})
                # Fail closed when stock cannot actually be reserved.
                deliveries.action_assign()
                if any(picking.state != "assigned" for picking in deliveries):
                    raise UserError("Delivery could not be fully reserved.")
                context["config"]._queue_internal_notification("purchase_confirmed", order=order)
                request.env["motogene.internal.gdex.job"].sudo()._register_order(order)
                cart.line_ids.unlink()
                cart.write({
                    "delivery_method": "pickup", "recipient_name": False,
                    "recipient_phone": False, "recipient_street": False,
                    "recipient_street2": False, "recipient_postcode": False,
                    "recipient_city": False, "recipient_state_id": False,
                })
        except (pg_errors.SerializationFailure, pg_errors.DeadlockDetected):
            raise
        except Exception:
            _logger.exception("Internal purchase confirmation failed for user %s", request.env.uid)
            return fail("failed")
        return request.redirect("/internal/purchase/success?reference=" + review_token, code=303)

    @http.route("/internal/purchase/success", type="http", auth="user",
                methods=["GET"], website=True, sitemap=False)
    def internal_purchase_success(self, reference="", **kwargs):
        context = self._get_portal_context()
        if not context:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        order = request.env["sale.order"].sudo().search([
            ("is_internal_portal_order", "=", True),
            ("internal_portal_user_id", "=", request.env.uid),
            ("partner_id", "=", context["partner"].id),
            ("company_id", "=", context["config"].company_id.id),
            ("internal_portal_submission", "=", reference),
        ], limit=1) if reference else False
        if not order:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        return self._render_page("motogene_internal_portal.portal_purchase_success", {
            "order_id": order.id,
            "gdex": request.env["motogene.internal.gdex.job"].sudo()._portal_tracking(order),
            "order_name": order.name,
            "order_total": self._cart_money(order.currency_id, order.amount_total),
            "delivery_names": ", ".join(order.picking_ids.filtered(
                lambda p: p.picking_type_code == "outgoing" and p.state != "cancel").mapped("name")),
        })

    def _internal_order_owner_domain(self, context):
        return [
            ("is_internal_portal_order", "=", True),
            ("internal_portal_user_id", "=", request.env.uid),
            ("partner_id", "=", context["partner"].id),
            ("company_id", "=", context["config"].company_id.id),
            ("state", "in", ["sale", "cancel"]),
        ]

    def _internal_fulfillment(self, order):
        # Only outgoing transfers belonging to this order and company.
        pickings = order.picking_ids.filtered(
            lambda p: p.picking_type_code == "outgoing" and p.company_id == order.company_id)
        active = pickings.filtered(lambda p: p.state != "cancel")
        done = active.filtered(lambda p: p.state == "done")
        pending = active - done
        pickup = order.x_studio_order_type == "Pickup"
        gdex = order.x_studio_order_type == "Normal"
        labels = {
            "order_cancelled": "Order Cancelled",
            "awaiting": "Awaiting Fulfillment",
            "processing": "Processing",
            "stock": "Awaiting Stock",
            "reserved": "Stock Reserved" if pickup else ("Preparing Shipment" if gdex else "Stock Reserved"),
            "partial": "Partially Fulfilled",
            "done": "Collected" if pickup else ("Dispatched" if gdex else "Fulfilled"),
            "delivery_cancelled": "Delivery Cancelled",
        }
        picking_codes = {
            "draft": "processing", "waiting": "processing", "confirmed": "stock",
            "assigned": "reserved", "done": "done", "cancel": "delivery_cancelled",
        }
        # Check gross outbound quantities against the current physical order
        # demand. A cancelled remainder must not imply full fulfillment.
        demand_lines = order.order_line.filtered(
            lambda l: not l.display_type and not l.is_delivery and l.product_id.is_storable
            and l.product_uom_qty > 0)
        complete = bool(demand_lines)
        for line in demand_lines:
            moves = done.move_ids.filtered(
                lambda m: m.state == "done" and m.sale_line_id == line
                and m.product_id == line.product_id and m.location_dest_id.usage == "customer")
            quantity = sum(m.product_uom._compute_quantity(
                m.quantity, line.product_uom, round=False) for m in moves)
            if fields.Float.compare(quantity, line.product_uom_qty,
                                    precision_rounding=line.product_uom.rounding) < 0:
                complete = False
                break
        if order.state == "cancel":
            code = "order_cancelled"
        elif not pickings:
            code = "awaiting"
        elif not active:
            code = "delivery_cancelled"
        elif done:
            code = "done" if not pending and complete else "partial"
        elif any(p.state == "confirmed" for p in pending):
            code = "stock"
        elif all(p.state == "assigned" for p in pending):
            code = "reserved"
        else:
            code = "processing"
        return {
            "code": code,
            "label": labels[code],
            "pickings": [{
                "name": p.name,
                "label": labels[picking_codes.get(p.state, "processing")],
            } for p in pickings.sorted("id")],
        }

    @http.route("/internal/orders", type="http", auth="user",
                methods=["GET"], website=True, sitemap=False)
    def internal_order_history(self, state="all", page="1", fulfillment="all", **kwargs):
        context = self._get_portal_context()
        if not context:
            return self._render_page("motogene_internal_portal.portal_access_denied", status=403)
        state = state if state in ("all", "sale", "cancel") else "all"
        try:
            page = max(1, min(int(page), 1000000))
        except (ValueError, TypeError, OverflowError):
            page = 1
        company = context["config"].company_id
        Order = request.env["sale.order"].sudo().with_company(company).with_context(
            allowed_company_ids=[company.id])
        domain = self._internal_order_owner_domain(context)
        if state != "all":
            domain.append(("state", "=", state))
        fulfillment_filters = [
            ("all", "All delivery statuses"), ("awaiting", "Awaiting Fulfillment"),
            ("processing", "Processing"), ("stock", "Awaiting Stock"),
            ("reserved", "Reserved / Preparing"), ("partial", "Partially Fulfilled"),
            ("done", "Collected / Dispatched"), ("delivery_cancelled", "Delivery Cancelled"),
            ("order_cancelled", "Order Cancelled"),
        ]
        if fulfillment not in dict(fulfillment_filters):
            fulfillment = "all"
        size = 20
        # Filter the authorized order set before pagination. No cross-user scan.
        if fulfillment != "all":
            matching = Order.search(domain, order="date_order desc, id desc").filtered(
                lambda o: self._internal_fulfillment(o)["code"] == fulfillment)
            total = len(matching)
            pages = max(1, (total + size - 1) // size)
            page = min(page, pages)
            orders = matching[(page - 1) * size:page * size]
        else:
            total = Order.search_count(domain)
            pages = max(1, (total + size - 1) // size)
            page = min(page, pages)
            orders = Order.search(domain, order="date_order desc, id desc",
                                  limit=size, offset=(page - 1) * size)
        purchases = request.env["motogene.internal.purchase.request"].sudo().search(
            self._purchase_request_owner_domain(context) + [
                ("state", "=", "approved"), ("sale_order_id", "in", orders.ids),
            ]) if orders else request.env["motogene.internal.purchase.request"].sudo().browse()
        custom_ids = set(purchases.mapped("sale_order_id").ids)
        values = []
        for order in orders:
            values.append({
                "id": order.id,
                "gdex": request.env["motogene.internal.gdex.job"].sudo()._portal_tracking(order),
                "fulfillment": self._internal_fulfillment(order),
                "name": order.name,
                "date": fields.Datetime.context_timestamp(
                    request.env.user, order.date_order).strftime("%d %b %Y, %H:%M")
                    if order.date_order else "",
                "state": order.state,
                "state_label": "Cancelled" if order.state == "cancel" else "Confirmed",
                "type": "Approved Custom Purchase" if order.id in custom_ids else "Standard Purchase",
                "total": self._cart_money(order.currency_id, order.amount_total),
                "delivery": {"Normal": "GDEX Normal Delivery", "Pickup": "Self Collection"}.get(
                    order.x_studio_order_type, "Not specified"),
            })
        return self._render_page("motogene_internal_portal.portal_order_history", {
            "orders": values, "state": state, "page": page, "pages": pages,
            "total_count": total,
            "fulfillment": fulfillment, "fulfillment_filters": fulfillment_filters,
            "filters": [("all", "All"), ("sale", "Confirmed"), ("cancel", "Cancelled")],
        })

    @http.route("/internal/orders/detail", type="http", auth="user",
                methods=["GET"], website=True, sitemap=False)
    def internal_order_detail(self, order_id="", **kwargs):
        context = self._get_portal_context()
        denied = "motogene_internal_portal.portal_access_denied"
        if not context or not re.fullmatch(r"[1-9][0-9]{0,9}", str(order_id)):
            return self._render_page(denied, status=403)
        order_id = int(order_id)
        if order_id > 2147483647:
            return self._render_page(denied, status=403)
        company = context["config"].company_id
        order = request.env["sale.order"].sudo().with_company(company).with_context(
            allowed_company_ids=[company.id]).search(
                self._internal_order_owner_domain(context) + [("id", "=", order_id)], limit=1)
        if not order:
            return self._render_page(denied, status=403)

        purchase = request.env["motogene.internal.purchase.request"].sudo().search(
            self._purchase_request_owner_domain(context) + [
                ("state", "=", "approved"), ("sale_order_id", "=", order.id),
            ], limit=1)
        currency = order.currency_id
        def money(amount):
            return self._cart_money(currency, amount)

        snapshots = {line.product_id.id: line for line in purchase.line_ids} if purchase else {}
        lines = []
        delivery_fee = 0.0
        for line in order.order_line:
            if line.display_type:
                continue
            if line.is_delivery:
                delivery_fee += line.price_total
                continue
            snapshot = snapshots.get(line.product_id.id)
            original = None
            approved = None
            if snapshot and snapshot.uom_id == line.product_uom and purchase.currency_id == currency:
                original = money(snapshot.original_unit_price)
                approved = money(snapshot.requested_unit_price)
            lines.append({
                "name": line.name or line.product_id.display_name,
                "quantity": line.product_uom_qty,
                "uom": line.product_uom.name,
                "unit_price": money(line.price_unit),
                "discount": line.discount,
                "subtotal": money(line.price_subtotal),
                "original_price": original,
                "approved_price": approved,
            })
        deliveries = order.picking_ids.filtered(
            lambda p: p.picking_type_code == "outgoing" and p.company_id == company
            and p.state != "cancel")
        delivery = {"Normal": "GDEX Normal Delivery", "Pickup": "Self Collection"}.get(
            order.x_studio_order_type, "Not specified")
        recipient = []
        if order.x_studio_order_type == "Normal":
            shipping = order.partner_shipping_id
            recipient = [value for value in (
                shipping.name, shipping.phone or shipping.mobile, shipping.street, shipping.street2,
                shipping.zip, shipping.city, shipping.state_id.name, shipping.country_id.name,
            ) if value]
        comparison = None
        if purchase:
            snapshot_currency = purchase.currency_id
            comparison = {
                "original": self._cart_money(snapshot_currency, purchase.original_total),
                "approved": self._cart_money(snapshot_currency, purchase.requested_total),
                "difference": self._cart_money(
                    snapshot_currency, purchase.original_total - purchase.requested_total),
            }
        return self._render_page("motogene_internal_portal.portal_order_detail", {
            "order": {
                "name": order.name,
                "customer": order.partner_id.name,
                "date": fields.Datetime.context_timestamp(
                    request.env.user, order.date_order).strftime("%d %b %Y, %H:%M")
                    if order.date_order else "",
                "state": order.state,
                "state_label": "Cancelled" if order.state == "cancel" else "Confirmed",
                "type": "Approved Custom Purchase" if purchase else "Standard Purchase",
                "delivery": delivery,
                "delivery_names": deliveries.mapped("name"),
                "gdex": request.env["motogene.internal.gdex.job"].sudo()._portal_tracking(order),
                "fulfillment": self._internal_fulfillment(order),
                "recipient": recipient,
                "lines": lines,
                "delivery_fee": money(delivery_fee),
                "subtotal": money(order.amount_untaxed),
                "tax": money(order.amount_tax),
                "total": money(order.amount_total),
                "comparison": comparison,
                "request_reference": purchase.submission_reference if purchase and context["role"] == "boss" else "",
            },
        })
