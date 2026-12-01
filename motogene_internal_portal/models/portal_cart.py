import math

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class InternalPortalCart(models.Model):
    _name = "motogene.internal.cart"
    _description = "Internal Portal Cart"
    _check_company_auto = True

    user_id = fields.Many2one("res.users", required=True, ondelete="cascade", index=True)
    partner_id = fields.Many2one("res.partner", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one("res.company", required=True, ondelete="cascade", index=True)
    line_ids = fields.One2many("motogene.internal.cart.line", "cart_id")

    delivery_method = fields.Selection(
        [("pickup", "Self Collection"), ("gdex", "GDEX Normal Delivery")],
        default="pickup",
    )
    recipient_name = fields.Char()
    recipient_phone = fields.Char()
    recipient_street = fields.Char()
    recipient_street2 = fields.Char()
    recipient_postcode = fields.Char()
    recipient_city = fields.Char()
    recipient_state_id = fields.Many2one("res.country.state", ondelete="set null")

    _sql_constraints = [
        ("unique_owner", "unique(user_id, partner_id, company_id)",
         "Only one cart is allowed per user, contact and company."),
    ]


class InternalPortalCartLine(models.Model):
    _name = "motogene.internal.cart.line"
    _description = "Internal Portal Cart Line"
    _check_company_auto = True

    cart_id = fields.Many2one("motogene.internal.cart", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one("res.company", related="cart_id.company_id", store=True)
    product_id = fields.Many2one("product.product", required=True, ondelete="cascade", check_company=True)
    quantity = fields.Integer(required=True, default=1)
    custom_price_enabled = fields.Boolean(default=False, copy=False)
    custom_unit_price = fields.Float(digits="Product Price", copy=False)

    @api.constrains("custom_unit_price", "custom_price_enabled")
    def _check_custom_price(self):
        for line in self:
            if not math.isfinite(line.custom_unit_price) or line.custom_unit_price < 0:
                raise ValidationError(_("Custom price must be finite and nonnegative."))
            if not line.custom_price_enabled and line.custom_unit_price:
                raise ValidationError(_("Clear the custom price when disabling the override."))

    _sql_constraints = [
        ("unique_product", "unique(cart_id, product_id)", "Product already exists in this cart."),
        ("positive_quantity", "check(quantity > 0)", "Quantity must be positive."),
    ]
