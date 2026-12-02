import hashlib
import logging
import math
from urllib.parse import quote

from markupsafe import Markup
from psycopg2 import errors as pg_errors

from odoo import api, fields, models, _
from odoo.exceptions import AccessError
from odoo.tools import email_normalize

_logger = logging.getLogger(__name__)
TRACKING_URL = "https://esvr5.gdexpress.com/WebsiteEtracking/Home/Etracking?id=GDEX&input="


class InternalGdexJob(models.Model):
    _name = "motogene.internal.gdex.job"
    _description = "Internal Portal GDEX Shipment Queue"
    _order = "id desc"
    _rec_name = "order_id"
    _check_company_auto = True

    order_id = fields.Many2one("sale.order", required=True, readonly=True, ondelete="restrict", check_company=True, index=True)
    company_id = fields.Many2one(related="order_id.company_id", store=True, readonly=True, index=True)
    partner_id = fields.Many2one(related="order_id.partner_id", readonly=True)
    state = fields.Selection([
        ("pending", "Automatic Queued"), ("manual", "Manual Required"),
        ("failed", "Failed - Review"), ("uncertain", "Unknown - Verify GDEX"),
        ("generated", "AWB Available"), ("cancelled", "Cancelled"),
    ], required=True, readonly=True, default="manual", index=True)
    reason = fields.Char(readonly=True)
    quantity = fields.Float(readonly=True)
    quantity_limit = fields.Integer(readonly=True)
    weight_kg = fields.Float(readonly=True)
    checked_at = fields.Datetime(readonly=True, index=True)
    picking_ids = fields.One2many(related="order_id.picking_ids", readonly=True)
    _sql_constraints = [("unique_order", "unique(order_id)", "Only one shipment queue entry per order.")]

    @api.model
    def _config(self, order):
        return self.env["motogene.internal.config"].sudo().search([
            ("company_id", "=", order.company_id.id), ("active", "=", True)], limit=1)

    @api.model
    def _pickings(self, order):
        return order.picking_ids.filtered(lambda p: p.company_id == order.company_id
            and p.picking_type_code == "outgoing" and p.x_studio_order_type == "Normal")

    @api.model
    def _plan(self, order, config):
        lines = order.order_line.filtered(lambda l: not l.display_type and not l.is_delivery
            and l.product_id.type != "service" and l.product_uom_qty > 0)
        quantity = sum(l.product_uom_qty for l in lines)
        limit = config.gdex_auto_quantity_limit if config else 20
        result = {"state": "manual", "quantity": quantity, "quantity_limit": limit, "weight_kg": 0.0}
        def manual(reason):
            return dict(result, reason=reason)
        if quantity > limit:
            return manual("quantity_limit")
        if not config or not config.portal_enabled or not config.purchase_confirmation_enabled or not config.allow_gdex or config.gdex_awb_mode == "manual":
            return manual("manual_mode")
        partner = order.partner_id
        if not partner.active or partner.internal_portal_access_level not in ("staff", "boss") or not partner.internal_portal_allow_gdex:
            return manual("access_changed")
        if not order.internal_portal_user_id.active or order.internal_portal_user_id.partner_id != partner:
            return manual("access_changed")
        if order.warehouse_id != config.warehouse_id or not lines:
            return manual("packing_review")
        if any(l.product_uom != l.product_id.uom_id or not l.product_id.is_storable
               or not float(l.product_uom_qty).is_integer() for l in lines):
            return manual("packing_review")
        # Standard product variant weight follows the database weight UOM.
        # Convert to kg without rounding each unit before multiplying.
        weight_uom = self.env["product.template"]._get_weight_uom_id_from_ir_config_parameter()
        kg_uom = self.env.ref("uom.product_uom_kgm")
        if not weight_uom or weight_uom.category_id != kg_uom.category_id:
            return manual("packing_review")
        if any(not math.isfinite(l.product_id.weight)
               or l.product_id.weight <= 0 for l in lines):
            return manual("packing_review")
        weight = config.gdex_carton_weight_kg + sum(
            l.product_uom_qty * weight_uom._compute_quantity(
                l.product_id.weight, kg_uom, round=False) for l in lines)
        result["weight_kg"] = weight
        if config.gdex_carton_weight_kg <= 0 or not math.isfinite(weight) or weight <= 0 or weight > config.gdex_auto_max_weight_kg:
            return manual("packing_review")
        pickings = order.picking_ids.filtered(lambda p: p.company_id == order.company_id
            and p.picking_type_code == "outgoing" and p.state != "cancel")
        if len(pickings) != 1 or pickings.state != "assigned" or pickings.x_studio_order_type != "Normal":
            return manual("packing_review")
        picking = pickings
        if picking.partner_id != order.partner_shipping_id or picking.partner_id.country_id.code != "MY":
            return manual("packing_review")
        for line in lines:
            moves = picking.move_ids.filtered(lambda m: m.sale_line_id == line
                and m.product_id == line.product_id and m.state == "assigned"
                and m.location_dest_id.usage == "customer")
            reserved = sum(m.product_uom._compute_quantity(m.quantity, line.product_uom, round=False) for m in moves)
            if fields.Float.compare(reserved, line.product_uom_qty, precision_rounding=line.product_uom.rounding) != 0:
                return manual("packing_review")
        if any(m.state != "cancel" and (not m.sale_line_id or m.sale_line_id not in lines)
               for m in picking.move_ids):
            return manual("packing_review")
        return dict(result, state="pending", reason=False)

    @api.model
    def _register_order(self, order):
        if not order.is_internal_portal_order or order.state != "sale" or order.x_studio_order_type != "Normal":
            return
        if self.sudo().search_count([("order_id", "=", order.id)]):
            return
        order = order.sudo().with_company(order.company_id)
        config = self._config(order)
        job = self.sudo().create(dict(self._plan(order, config), order_id=order.id))
        if job.state == "manual":
            job._notify("manual", job._public_message(), operations=True)
        return job

    def _public_message(self):
        self.ensure_one()
        if self.state == "manual" and self.reason == "quantity_limit":
            return _("Your order exceeds the automatic shipment limit of %s units. Operations will arrange your shipment manually. You will be notified when tracking is available.") % self.quantity_limit
        if self.state == "pending":
            return _("Generating tracking number automatically.")
        if self.state in ("manual", "failed", "uncertain"):
            return _("Operations will arrange or verify your shipment manually. You will be notified when tracking is available.")
        return _("Awaiting tracking number.")

    def _notify(self, event, message, operations=False, identity=""):
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                config = self._config(self.order_id)
                if not config or not config.email_notifications_enabled:
                    return
                order = self.order_id
                recipients = order.partner_id
                if operations:
                    recipients |= config.purchase_email_partner_ids
                base = self.env["ir.config_parameter"].sudo().get_param("web.base.url", "").rstrip("/")
                url = base + "/internal/orders/detail?order_id=" + str(order.id)
                key = "gdex:%s:%s:%s" % (self.id, event, hashlib.sha256(identity.encode()).hexdigest()[:32])
                Event = self.env["motogene.internal.email.event"].sudo()
                for partner in recipients:
                    if not partner.active or (partner.company_id and partner.company_id != self.company_id):
                        continue
                    address = email_normalize(partner.email or "")
                    if not address or Event.search_count([("event_key", "=", key), ("recipient_email", "=", address)]):
                        continue
                    with self.env.cr.savepoint():
                        audit = Event.create({"event_key": key, "company_id": self.company_id.id,
                            "event_type": "gdex_update", "recipient_email": address})
                        body = Markup("<p>Order: %s</p><p>%s</p>") % (order.name, message)
                        if partner == order.partner_id and base.startswith("https://"):
                            body += Markup('<p><a href="%s">View My Order</a></p>') % url
                        vals = {"subject": "Internal Portal: GDEX shipment update - " + order.name,
                            "body_html": body, "email_to": address, "state": "outgoing",
                            "auto_delete": False, "model": "sale.order", "res_id": order.id}
                        sender = self.company_id.partner_id.email_formatted
                        if sender:
                            vals["email_from"] = sender
                        audit.mail_id = self.env["mail.mail"].sudo().with_company(self.company_id).create(vals)
        except (pg_errors.SerializationFailure, pg_errors.DeadlockDetected):
            raise
        except Exception:
            _logger.exception("Internal GDEX notification preparation failed for job %s", self.id)

    def _lock(self):
        self.ensure_one()
        self.env.cr.execute("SELECT id FROM motogene_internal_gdex_job WHERE id=%s FOR UPDATE SKIP LOCKED", (self.id,))
        if not self.env.cr.fetchone():
            return False
        self.invalidate_recordset()
        return True

    def _refresh(self):
        self.ensure_one()
        order = self.order_id
        self.checked_at = fields.Datetime.now()
        if order.state != "sale" or order.x_studio_order_type != "Normal":
            self.state = "cancelled"
            return
        pickings = self._pickings(order).filtered(lambda p: p.state != "cancel")
        if not pickings:
            self.write({"state": "manual", "reason": "packing_review"})
            return
        Cons = self.env["motogene.gdex.consignment"].sudo()
        attempts = Cons.search([("picking_id", "in", pickings.ids), ("state", "in", ["uncertain", "cancel_pending"])])
        if attempts:
            self.write({"state": "uncertain", "reason": "verify_gdex"})
        elif all(p.mori_awb_no for p in pickings):
            self.write({"state": "generated", "reason": False})
        elif self.state == "generated":
            self.write({"state": "manual", "reason": "packing_review"})
        for p in pickings:
            awb = (p.mori_awb_no or "").strip()
            if not awb:
                continue
            cons = Cons.search([("picking_id", "=", p.id), ("awb", "=", awb), ("state", "=", "success")], limit=1)
            if attempts.filtered(lambda a: a.picking_id == p):
                continue
            self._notify("awb", _("Tracking number available: %s (%s).") % (awb, p.name),
                         identity="%s:%s" % (p.id, awb))
            if p.state == "done":
                self._notify("dispatched", _("Shipment dispatched: %s.") % p.name, identity=str(p.id))
            if cons and cons.tracking_status and not cons.tracking_error:
                self._notify("tracking", _("GDEX status for %s: %s") % (awb, cons.tracking_status),
                             identity="%s:%s:%s" % (p.id, awb, cons.tracking_status))
        if self.state in ("manual", "failed", "uncertain"):
            self._notify(self.state, self._public_message(), operations=True)

    def _process(self):
        self.ensure_one()
        if self.state != "pending":
            return
        self._refresh()
        if self.state != "pending":
            return
        order = self.order_id
        config = self._config(order)
        plan = self._plan(order, config)
        if plan["state"] != "pending":
            self.write(plan)
            self._notify("manual", self._public_message(), operations=True)
            return
        picking = self._pickings(order).filtered(lambda p: p.state != "cancel")
        if picking.mori_awb_no:
            self.state = "generated"
            return
        Cons = self.env["motogene.gdex.consignment"].sudo().with_company(self.company_id)
        prior = Cons.search([("picking_id", "=", picking.id)], limit=1)
        if prior:
            if prior.state == "failed":
                self.write({"state": "failed", "reason": "review_gdex"})
            elif prior.state == "cancelled":
                self.write({"state": "manual", "reason": "review_gdex"})
            else:
                self.write({"state": "uncertain", "reason": "verify_gdex"})
            self._notify(self.state, self._public_message(), operations=True)
            return
        # An in-memory transient line avoids a FK/key-share lock on the picking.
        # The GDEX engine reads line values and commits its own reservation/result
        # in private cursors. No unsaved wizard row is needed by that engine.
        partner = picking.partner_id
        line = self.env["motogene.gdex.wizard.line"].sudo().with_company(self.company_id).new({
            "picking_id": picking.id,
            "receiver_name": partner.name,
            "receiver_mobile": partner.mobile or partner.phone,
            "receiver_address1": ", ".join(x for x in (partner.street, partner.street2, partner.city) if x),
            "receiver_postcode": partner.zip,
            "weight": plan["weight_kg"], "pieces": 1, "note_source": "none",
        })
        attempt_id, outcome = Cons.create_from_wizard_line(line)
        # The next monitor cycle reconciles the durable external result.
        if attempt_id and outcome.startswith("SUCCESS:"):
            self.write({"state": "generated", "reason": False, "weight_kg": plan["weight_kg"]})
        elif outcome.startswith("FAILED:") or not attempt_id:
            self.write({"state": "failed", "reason": "review_gdex"})
        else:
            self.write({"state": "uncertain", "reason": "verify_gdex"})
        if self.state != "generated":
            self._notify(self.state, self._public_message(), operations=True)

    @api.model
    def _cron_process_gdex(self):
        jobs = self.sudo().search([("state", "=", "pending")], order="id asc", limit=3)
        for job in jobs:
            try:
                with self.env.cr.savepoint():
                    if job._lock():
                        job._process()
            except (pg_errors.SerializationFailure, pg_errors.DeadlockDetected):
                raise
            except Exception:
                _logger.exception("Internal GDEX queue processing failed for job %s", job.id)
                with self.env.cr.savepoint():
                    job.write({"state": "uncertain", "reason": "verify_gdex"})
        return True

    @api.model
    def _cron_monitor_gdex(self):
        domain = [("state", "!=", "cancelled")]
        jobs = self.sudo().search(domain + [("checked_at", "=", False)], order="id asc", limit=100)
        if len(jobs) < 100:
            jobs |= self.sudo().search(domain + [("checked_at", "!=", False)],
                order="checked_at asc, id asc", limit=100 - len(jobs))
        for job in jobs:
            try:
                with self.env.cr.savepoint():
                    if job._lock():
                        job._refresh()
            except (pg_errors.SerializationFailure, pg_errors.DeadlockDetected):
                raise
            except Exception:
                _logger.exception("Internal GDEX monitoring failed for job %s", job.id)
        return True

    @api.model
    def internal_gdex_attention_count(self):
        if not self.env.user.has_group("motogene_internal_portal.group_internal_portal_admin"):
            return 0
        return self.search_count([("state", "in", ["manual", "failed", "uncertain"])])

    @api.model
    def internal_open_gdex_attention(self):
        if not self.env.user.has_group("motogene_internal_portal.group_internal_portal_admin"):
            raise AccessError(_("Internal Portal administrator access required."))
        self.check_access("read")
        action = self.env.ref("motogene_internal_portal.action_internal_gdex_jobs").read()[0]
        action["domain"] = [("state", "in", ["manual", "failed", "uncertain"])]
        return action

    @api.model
    def _portal_tracking(self, order):
        if order.x_studio_order_type != "Normal":
            return None
        job = self.sudo().search([("order_id", "=", order.id), ("company_id", "=", order.company_id.id)], limit=1)
        rows = []
        Cons = self.env["motogene.gdex.consignment"].sudo()
        for p in self._pickings(order).sorted("id"):
            awb = (p.mori_awb_no or "").strip()
            cons = Cons.search([("picking_id", "=", p.id), ("awb", "=", awb), ("state", "=", "success")], limit=1) if awb else Cons.browse()
            unresolved = Cons.search_count([("picking_id", "=", p.id), ("state", "in", ["uncertain", "cancel_pending"])])
            cancelled_awb = awb and Cons.search_count([("picking_id", "=", p.id), ("awb", "=", awb), ("state", "=", "cancelled")])
            valid = bool(awb and not unresolved and not cancelled_awb and p.state != "cancel" and order.state != "cancel")
            rows.append({
                "name": p.name, "awb": awb if valid else "",
                "url": TRACKING_URL + quote(awb, safe="") if valid else "",
                "message": "Delivery Cancelled" if p.state == "cancel" or order.state == "cancel" else
                    ("Operations is verifying this shipment." if unresolved or cancelled_awb else ("Tracking number available." if valid else
                     (job._public_message() if job and job.state != "generated" else "Awaiting tracking number."))),
                "courier_status": cons.tracking_status if valid and cons else "",
                "stale": bool(cons and cons.tracking_error),
                "checked": fields.Datetime.context_timestamp(self.env.user, cons.tracking_checked_at).strftime("%d %b %Y, %H:%M")
                    if valid and cons and cons.tracking_checked_at else "",
            })
        return {"rows": rows, "message": job._public_message() if job and job.state != "generated" else "Awaiting tracking number."}
