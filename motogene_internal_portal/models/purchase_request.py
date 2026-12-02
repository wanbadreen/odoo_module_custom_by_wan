import math
import uuid

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError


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
    decision_unread = fields.Boolean(default=False, readonly=True, copy=False, index=True)
    decision_read_at = fields.Datetime(readonly=True, copy=False)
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

    @api.model
    def internal_pending_badge_count(self):
        # No sudo: apply the normal company record rule and admin ACL.
        if not self.env.user.has_group("motogene_internal_portal.group_internal_portal_admin"):
            return 0
        return self.search_count([("state", "=", "pending")])

    @api.model
    def internal_open_pending_requests(self):
        if not self.env.user.has_group("motogene_internal_portal.group_internal_portal_admin"):
            raise AccessError(_("Only Internal Portal administrators can review requests."))
        self.check_access("read")
        action = self.env["ir.actions.actions"]._for_xml_id(
            "motogene_internal_portal.action_internal_purchase_requests")
        action["context"] = {"search_default_pending": 1}
        return action

    def _lock_for_admin_review(self):
        self.ensure_one()
        if not self.env.user.has_group("motogene_internal_portal.group_internal_portal_admin"):
            raise AccessError(_("Only Internal Portal administrators can review requests."))
        self.check_access("read")
        self.env.cr.execute(
            "SELECT id FROM motogene_internal_purchase_request WHERE id = %s FOR UPDATE",
            (self.id,),
        )
        self.invalidate_recordset()
        self.check_access("read")
        if self.state != "pending" or self.sale_order_id:
            raise UserError(_("Only pending requests can be reviewed."))
        return self.sudo().with_company(self.company_id).with_context(
            allowed_company_ids=[self.company_id.id])

    def _validate_approval_snapshot(self):
        self.ensure_one()
        configs = self.env["motogene.internal.config"].sudo().search([
            ("active", "=", True), ("portal_enabled", "=", True),
        ], limit=2)
        if len(configs) != 1:
            raise UserError(_("Portal configuration is unavailable or ambiguous."))
        config = configs
        company = self.company_id
        partner = self.partner_id.with_company(company)
        user = self.user_id
        if (config.company_id != company or config.warehouse_id != self.warehouse_id
                or self.warehouse_id.company_id != company or not config.purchase_confirmation_enabled):
            raise UserError(_("Purchase confirmation or the original warehouse is no longer available."))
        if not user.active or user._is_public() or user.partner_id != partner or not partner.active or partner.internal_portal_access_level != "boss":
            raise UserError(_("Requester no longer has Boss access."))
        current = partner.property_product_pricelist
        for pricelist in (current, self.pricelist_id):
            if (not pricelist or not pricelist.active or pricelist not in config.allowed_pricelist_ids
                    or (pricelist.company_id and pricelist.company_id != company)
                    or pricelist.currency_id != self.currency_id):
                raise UserError(_("Requester or submitted pricelist is no longer eligible."))
        if self.currency_id != company.currency_id:
            raise UserError(_("Request currency is no longer valid."))
        if self.delivery_method == "pickup":
            if not config.allow_pickup or not partner.internal_portal_allow_pickup:
                raise UserError(_("Self Collection is no longer permitted."))
        elif self.delivery_method == "gdex":
            if not config.allow_gdex or not partner.internal_portal_allow_gdex:
                raise UserError(_("GDEX delivery is no longer permitted."))
            required = {"recipient_name": 120, "recipient_phone": 30,
                        "recipient_street": 200, "recipient_postcode": 5, "recipient_city": 100}
            if any(not (self[key] or "").strip() or len(self[key]) > limit
                   for key, limit in required.items()):
                raise UserError(_("Invalid recipient details."))
            phone = self.recipient_phone
            postcode = self.recipient_postcode
            if (len(self.recipient_street2 or "") > 200 or len(postcode) != 5
                    or any(c not in "0123456789" for c in postcode)
                    or not 7 <= sum(c in "0123456789" for c in phone) <= 15
                    or any(c not in "0123456789+ -()" for c in phone)
                    or self.recipient_state_id.country_id != self.env.ref("base.my")):
                raise UserError(_("Invalid Malaysian delivery details."))
        else:
            raise UserError(_("Invalid delivery method."))
        if not self.line_ids:
            raise UserError(_("Request contains no products."))
        Product = self.env["product.product"].sudo().with_company(company).with_context(
            allowed_company_ids=[company.id], location=self.warehouse_id.lot_stock_id.id)
        for line in self.line_ids:
            product = Product.browse(line.product_id.id)
            if (not product.exists() or not product.active or not product.sale_ok
                    or not product.is_storable or not product.internal_portal_published
                    or not product.internal_portal_allow_boss
                    or (product.company_id and product.company_id != company)
                    or product.uom_id != line.uom_id):
                raise UserError(_("Product is no longer eligible: %s") % line.product_name)
            if (not 1 <= line.quantity <= 1000000
                    or (product.internal_portal_boss_limit and line.quantity > product.internal_portal_boss_limit)):
                raise UserError(_("Purchase limit exceeded: %s") % line.product_name)
            if not math.isfinite(product.free_qty) or product.free_qty < line.quantity:
                raise UserError(_("Insufficient stock: %s") % line.product_name)
            if not all(math.isfinite(p) and p >= 0 for p in
                       (line.original_unit_price, line.requested_unit_price)):
                raise UserError(_("Invalid submitted prices."))
        return config

    def action_approve(self):
        reviewer = self.env.uid
        purchase = self._lock_for_admin_review()
        with self.env.cr.savepoint():
            config = purchase._validate_approval_snapshot()
            company = purchase.company_id
            partner = purchase.partner_id.with_company(company)
            shipping = partner
            if purchase.delivery_method == "gdex":
                shipping = purchase.env["res.partner"].create({
                    "name": purchase.recipient_name, "type": "delivery",
                    "parent_id": partner.id, "company_id": company.id,
                    "phone": purchase.recipient_phone, "street": purchase.recipient_street,
                    "street2": purchase.recipient_street2, "zip": purchase.recipient_postcode,
                    "city": purchase.recipient_city, "state_id": purchase.recipient_state_id.id,
                    "country_id": purchase.env.ref("base.my").id,
                })
            delivery_type = "Normal" if purchase.delivery_method == "gdex" else "Pickup"
            order = purchase.env["sale.order"].create({
                "partner_id": partner.id,
                "partner_invoice_id": partner.address_get(["invoice"])["invoice"],
                "partner_shipping_id": shipping.id,
                "company_id": company.id,
                "warehouse_id": config.warehouse_id.id,
                "pricelist_id": purchase.pricelist_id.id,
                "x_studio_order_type": delivery_type,
                "is_internal_portal_order": True,
                "internal_portal_user_id": purchase.user_id.id,
                "internal_portal_submission": purchase.submission_reference,
                "origin": purchase.name,
                "order_line": [(0, 0, {
                    "product_id": line.product_id.id,
                    "product_uom_qty": line.quantity,
                    "product_uom": line.uom_id.id,
                    "price_unit": line.requested_unit_price,
                    "discount": 0.0,
                }) for line in purchase.line_ids],
            })
            purchase._assert_order_matches_snapshot(order)
            order.action_confirm()
            purchase._assert_order_matches_snapshot(order)
            if order.state != "sale":
                raise UserError(_("Sales order was not confirmed."))
            deliveries = order.picking_ids.filtered(
                lambda p: p.picking_type_code == "outgoing" and p.state != "cancel")
            if not deliveries:
                raise UserError(_("No outgoing delivery was generated."))
            deliveries.write({"x_studio_order_type": delivery_type, "partner_id": shipping.id})
            deliveries.action_assign()
            if any(p.state != "assigned" for p in deliveries):
                raise UserError(_("Delivery could not be reserved."))
            # Check actual reserved quantities, not just the picking status.
            for line in order.order_line:
                moves = deliveries.move_ids.filtered(
                    lambda move: move.sale_line_id == line and move.state != "cancel")
                reserved = sum(move.product_uom._compute_quantity(move.quantity, line.product_uom)
                               for move in moves)
                if reserved + 1e-8 < line.product_uom_qty:
                    raise UserError(_("Incomplete reservation: %s") % line.product_id.display_name)
            purchase.write({
                "state": "approved", "sale_order_id": order.id,
                "decision_unread": True, "decision_read_at": False,
                "reviewed_by_id": reviewer, "reviewed_at": fields.Datetime.now(),
            })
            config._queue_internal_notification("request_approved", purchase=purchase)
            config._queue_internal_notification("purchase_confirmed", order=order)
            order.env["motogene.internal.gdex.job"].sudo()._register_order(order)
        return True

    def _assert_order_matches_snapshot(self, order):
        self.ensure_one()
        order._internal_assert_no_rewards()
        if not self.currency_id.is_zero(order.amount_total - self.requested_total):
            raise UserError(_("Sales order total differs from the approved request."))
        if len(order.order_line) != len(self.line_ids):
            raise UserError(_("Sales order lines differ from the approved request."))
        for snapshot in self.line_ids:
            lines = order.order_line.filtered(lambda line: line.product_id == snapshot.product_id)
            if (len(lines) != 1 or lines.product_uom != snapshot.uom_id
                    or lines.product_uom_qty != snapshot.quantity
                    or abs(lines.price_unit - snapshot.requested_unit_price) > 1e-8
                    or lines.discount):
                raise UserError(_("Sales order price or quantity differs from the approved request."))

    def action_open_reject(self):
        self.ensure_one()
        if not self.env.user.has_group("motogene_internal_portal.group_internal_portal_admin"):
            raise AccessError(_("Only Internal Portal administrators can review requests."))
        self.check_access("read")
        if self.state != "pending":
            raise UserError(_("Only pending requests can be rejected."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Reject Purchase Request"),
            "res_model": "motogene.internal.purchase.reject",
            "view_mode": "form",
            "target": "new",
            "context": {"default_request_id": self.id},
        }

    def _reject_with_reason(self, reason):
        reviewer = self.env.uid
        purchase = self._lock_for_admin_review()
        reason = (reason or "").strip()
        if not reason or len(reason) > 2000:
            raise UserError(_("Enter a rejection reason of up to 2000 characters."))
        purchase.write({
            "state": "rejected", "rejection_reason": reason,
            "decision_unread": True, "decision_read_at": False,
            "reviewed_by_id": reviewer, "reviewed_at": fields.Datetime.now(),
        })
        config = purchase.env["motogene.internal.config"].sudo().search([
            ("company_id", "=", purchase.company_id.id), ("active", "=", True),
        ], limit=1)
        if config:
            config._queue_internal_notification("request_rejected", purchase=purchase)
        return True


class InternalPurchaseReject(models.TransientModel):
    _name = "motogene.internal.purchase.reject"
    _description = "Reject Internal Purchase Request"

    request_id = fields.Many2one("motogene.internal.purchase.request", required=True, readonly=True)
    reason = fields.Text(required=True)

    def action_reject(self):
        self.ensure_one()
        self.check_access("read")
        self.request_id._reject_with_reason(self.reason)
        return {"type": "ir.actions.act_window_close"}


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
    current_unit_price_display = fields.Char(string="Current Pricelist Price", compute="_compute_current_price")

    def _compute_current_price(self):
        for line in self:
            request = line.request_id
            pricelist = request.partner_id.sudo().with_company(request.company_id).property_product_pricelist
            line.current_unit_price_display = _("Unavailable")
            if (pricelist and pricelist.active and pricelist.currency_id == request.currency_id
                    and line.product_id and line.uom_id):
                price, rule = pricelist.sudo().with_company(request.company_id)._get_product_price_rule(
                    line.product_id, line.quantity, uom=line.uom_id)
                if rule and math.isfinite(price) and price >= 0:
                    currency = request.currency_id
                    line.current_unit_price_display = "%s %.*f" % (
                        currency.name, currency.decimal_places, currency.round(price))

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
