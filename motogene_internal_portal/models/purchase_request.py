import math
import uuid

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class InternalPurchaseRequest(models.Model):
    _name = "motogene.internal.purchase.request"
    _description = "Internal Purchase Approval Request"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"
    _check_company_auto = True

    name = fields.Char(required=True, readonly=True, copy=False,
                       default=lambda self: "IPR-" + uuid.uuid4().hex.upper())
    submission_reference = fields.Char(required=True, readonly=True, copy=False, index=True)
    user_id = fields.Many2one("res.users", required=True, readonly=True, ondelete="restrict", index=True)
    partner_id = fields.Many2one("res.partner", required=True, readonly=True, ondelete="restrict", index=True)
    company_id = fields.Many2one("res.company", required=True, readonly=True, ondelete="restrict", index=True)
    warehouse_id = fields.Many2one("stock.warehouse", required=True, readonly=True,
                                   ondelete="restrict", check_company=True)
    pricelist_id = fields.Many2one("product.pricelist", required=True, readonly=True,
                                   ondelete="restrict", check_company=True)
    currency_id = fields.Many2one("res.currency", required=True, readonly=True, ondelete="restrict")
    requested_at = fields.Datetime(required=True, readonly=True, default=fields.Datetime.now)
    reason = fields.Text(required=True, readonly=True)
    state = fields.Selection([
        ("pending", "Pending Approval"), ("approved", "Approved"),
        ("rejected", "Rejected"), ("cancelled", "Cancelled"),
    ], required=True, default="pending", readonly=True, copy=False, tracking=True, index=True)
    line_ids = fields.One2many("motogene.internal.purchase.request.line", "request_id", readonly=True)
    original_total = fields.Monetary(compute="_compute_totals", store=True)
    requested_total = fields.Monetary(compute="_compute_totals", store=True)
    delivery_method = fields.Selection([
        ("pickup", "Self Collection"), ("gdex", "GDEX Normal Delivery"),
    ], required=True, readonly=True, default="pickup")
    recipient_name = fields.Char(readonly=True)
    recipient_phone = fields.Char(readonly=True)
    recipient_street = fields.Char(readonly=True)
    recipient_street2 = fields.Char(readonly=True)
    recipient_postcode = fields.Char(readonly=True)
    recipient_city = fields.Char(readonly=True)
    recipient_state_id = fields.Many2one("res.country.state", readonly=True, ondelete="restrict")
    reviewed_by_id = fields.Many2one("res.users", readonly=True, ondelete="restrict", copy=False)
    reviewed_at = fields.Datetime(readonly=True, copy=False)
    rejection_reason = fields.Text(readonly=True, copy=False)
    cancelled_at = fields.Datetime(readonly=True, copy=False)
    sale_order_id = fields.Many2one("sale.order", readonly=True, ondelete="restrict",
                                    check_company=True, copy=False)
    picking_ids = fields.One2many(related="sale_order_id.picking_ids", readonly=True)

    _sql_constraints = [
        ("unique_reference", "unique(name)", "Request reference must be unique."),
        ("unique_submission", "unique(submission_reference)", "Submission already exists."),
        ("unique_sale_order", "unique(sale_order_id)", "Sales order already linked to a request."),
    ]

    @api.depends("line_ids.original_subtotal", "line_ids.requested_subtotal")
    def _compute_totals(self):
        for record in self:
            record.original_total = sum(record.line_ids.mapped("original_subtotal"))
            record.requested_total = sum(record.line_ids.mapped("requested_subtotal"))

    @api.constrains("reason", "user_id", "partner_id", "currency_id", "pricelist_id", "company_id")
    def _check_snapshot(self):
        for record in self:
            if not (record.reason or "").strip() or len(record.reason) > 2000:
                raise ValidationError(_("Enter a reason of up to 2000 characters."))
            if record.user_id.partner_id != record.partner_id:
                raise ValidationError(_("Requester must match the customer contact."))
            if record.currency_id != record.company_id.currency_id or record.currency_id != record.pricelist_id.currency_id:
                raise ValidationError(_("Request currency must match the company and pricelist."))


class InternalPurchaseRequestLine(models.Model):
    _name = "motogene.internal.purchase.request.line"
    _description = "Internal Purchase Approval Request Line"
    _order = "id"
    _check_company_auto = True

    request_id = fields.Many2one("motogene.internal.purchase.request", required=True,
                                 ondelete="cascade", index=True)
    company_id = fields.Many2one(related="request_id.company_id", store=True)
    currency_id = fields.Many2one(related="request_id.currency_id", store=True)
    product_id = fields.Many2one("product.product", required=True, readonly=True,
                                 ondelete="restrict", check_company=True)
    product_name = fields.Char(required=True, readonly=True)
    uom_id = fields.Many2one("uom.uom", required=True, readonly=True, ondelete="restrict")
    quantity = fields.Integer(required=True, readonly=True)
    original_unit_price = fields.Float(required=True, readonly=True, digits="Product Price")
    requested_unit_price = fields.Float(required=True, readonly=True, digits="Product Price")
    original_subtotal = fields.Monetary(compute="_compute_subtotals", store=True)
    requested_subtotal = fields.Monetary(compute="_compute_subtotals", store=True)

    _sql_constraints = [
        ("unique_product", "unique(request_id, product_id)", "Product already exists in request."),
        ("positive_quantity", "check(quantity > 0 AND quantity <= 1000000)", "Invalid quantity."),
        ("nonnegative_prices", "check(original_unit_price >= 0 AND requested_unit_price >= 0)", "Prices cannot be negative."),
    ]

    @api.constrains("original_unit_price", "requested_unit_price")
    def _check_prices(self):
        for line in self:
            if not all(math.isfinite(value) and value >= 0 for value in
                       (line.original_unit_price, line.requested_unit_price)):
                raise ValidationError(_("Prices must be finite and nonnegative."))

    @api.depends("quantity", "original_unit_price", "requested_unit_price", "currency_id")
    def _compute_subtotals(self):
        for line in self:
            currency = line.currency_id
            original = line.quantity * line.original_unit_price
            requested = line.quantity * line.requested_unit_price
            line.original_subtotal = currency.round(original) if currency else original
            line.requested_subtotal = currency.round(requested) if currency else requested
