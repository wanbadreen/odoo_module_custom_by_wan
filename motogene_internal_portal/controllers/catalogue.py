import base64
import binascii
import math

from odoo import http
from odoo.http import request
from odoo.tools.float_utils import float_compare

from .internal_portal import MotoGeneInternalPortal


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
        })
