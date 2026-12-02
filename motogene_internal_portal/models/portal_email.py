import logging

from markupsafe import Markup
from psycopg2 import errors as pg_errors

from odoo import api, fields, models
from odoo.tools import email_normalize

_logger = logging.getLogger(__name__)


class InternalPortalEmailEvent(models.Model):
    _name = "motogene.internal.email.event"
    _description = "Internal Portal Email Queue Audit"
    _order = "id desc"

    event_key = fields.Char(required=True, readonly=True, index=True)
    company_id = fields.Many2one("res.company", required=True, readonly=True)
    event_type = fields.Selection([
        ("request_submitted", "Approval Required"),
        ("request_approved", "Boss Approval"),
        ("request_rejected", "Boss Rejection"),
        ("purchase_confirmed", "Purchase Information"),
        ("gdex_update", "GDEX Shipment Update"),
    ], required=True, readonly=True)
    recipient_email = fields.Char(required=True, readonly=True)
    mail_id = fields.Many2one("mail.mail", readonly=True, ondelete="set null")

    _sql_constraints = [
        ("unique_event_recipient", "unique(event_key, recipient_email)",
         "This notification has already been queued."),
    ]


class InternalPortalConfig(models.Model):
    _inherit = "motogene.internal.config"

    def _queue_internal_notification(self, event, purchase=None, order=None):
        # Never send synchronously. Each recipient is isolated in a savepoint.
        # No public RPC method exposes this helper.
        try:
            with self.env.cr.savepoint():
                self._queue_internal_notification_impl(event, purchase=purchase, order=order)
        except (pg_errors.SerializationFailure, pg_errors.DeadlockDetected):
            raise
        except Exception:
            _logger.exception("Internal Portal email preparation failed: %s", event)

    def _queue_internal_notification_impl(self, event, purchase=None, order=None):
        self.ensure_one()
        if not self.email_notifications_enabled:
            return
        company = self.company_id
        if purchase and purchase.company_id != company:
            return
        if order and order.company_id != company:
            return
        if event == "request_submitted" and purchase and purchase.state == "pending":
            recipients = self.approval_email_partner_ids
            subject = "Internal Portal: Purchase approval required"
            record = purchase
        elif event == "request_approved" and purchase and purchase.state == "approved" and self.notify_boss_approved:
            recipients = purchase.partner_id
            subject = "Internal Portal: Your purchase request is approved"
            record = purchase
        elif event == "request_rejected" and purchase and purchase.state == "rejected" and self.notify_boss_rejected:
            recipients = purchase.partner_id
            subject = "Internal Portal: Your purchase request is rejected"
            record = purchase
        elif event == "purchase_confirmed" and order and order.state == "sale" and order.is_internal_portal_order:
            recipients = self.purchase_email_partner_ids
            subject = "Internal Portal: Purchase confirmed"
            record = order
        else:
            return

        base = self.env["ir.config_parameter"].sudo().get_param("web.base.url", "").rstrip("/")
        # Only authenticated destinations, never direct approve links or tokens.
        if event == "request_submitted":
            url = base + "/odoo/action-" + str(self.env.ref(
                "motogene_internal_portal.action_internal_purchase_requests").id) + "/" + str(purchase.id)
            label = "Review in Odoo"
        elif event == "purchase_confirmed":
            url = base + "/odoo/sales/" + str(order.id)
            label = "View Sales Order"
        else:
            url = base + "/internal/requests"
            label = "View My Purchase Requests"

        def money(currency, amount):
            return "%s %.*f" % (currency.name, currency.decimal_places, currency.round(amount))

        body = Markup("<p>%s</p><p>Reference: <strong>%s</strong><br/>Customer: %s</p>") % (
            subject, record.name, record.partner_id.name)
        if purchase:
            body += Markup("<p>Original total: %s<br/>Requested total: %s<br/>Status: %s</p>") % (
                money(purchase.currency_id, purchase.original_total),
                money(purchase.currency_id, purchase.requested_total),
                dict(purchase._fields["state"].selection).get(purchase.state, purchase.state))
            if event == "request_submitted":
                body += Markup("<p>Request reason: %s</p><p>Approval must be completed in Odoo.</p>") % purchase.reason
            if event == "request_rejected":
                body += Markup("<p>Rejection reason: %s</p>") % purchase.rejection_reason
            if event == "request_approved":
                order = purchase.sale_order_id
        if order:
            deliveries = order.picking_ids.filtered(
                lambda p: p.picking_type_code == "outgoing" and p.state != "cancel")
            body += Markup("<p>Sales Order: %s<br/>Delivery Order: %s<br/>Order total: %s</p>") % (
                order.name, ", ".join(deliveries.mapped("name")),
                money(order.currency_id, order.amount_total))
            body += Markup("<ul>")
            for line in order.order_line:
                body += Markup("<li>%s — %s × %s</li>") % (
                    line.product_id.display_name, line.product_uom_qty,
                    money(order.currency_id, line.price_unit))
            body += Markup("</ul>")
        if base.startswith(("https://", "http://")):
            body += Markup('<p><a href="%s">%s</a></p>') % (url, label)

        Event = self.env["motogene.internal.email.event"].sudo()
        Mail = self.env["mail.mail"].sudo().with_company(company)
        key = "%s:%s:%s" % (event, record._name, record.id)
        sender = company.partner_id.email_formatted or self.env.user.email_formatted
        for partner in recipients:
            if not partner.active or (partner.company_id and partner.company_id != company):
                continue
            address = email_normalize(partner.email or "")
            if not address:
                _logger.warning("Internal Portal notification skipped: invalid email on contact %s", partner.id)
                continue
            try:
                with self.env.cr.savepoint():
                    if Event.search_count([("event_key", "=", key), ("recipient_email", "=", address)]):
                        continue
                    audit = Event.create({
                        "event_key": key, "company_id": company.id,
                        "event_type": event, "recipient_email": address,
                    })
                    vals = {
                        "subject": subject + " — " + record.name,
                        "body_html": body, "email_to": address,
                        "state": "outgoing", "auto_delete": False,
                        "model": record._name, "res_id": record.id,
                    }
                    if sender:
                        vals["email_from"] = sender
                    queued = Mail.create(vals)
                    audit.mail_id = queued.id
            except (pg_errors.SerializationFailure, pg_errors.DeadlockDetected):
                raise
            except Exception:
                _logger.exception("Internal Portal email queue failed: %s, contact %s", event, partner.id)
