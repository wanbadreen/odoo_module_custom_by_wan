from odoo import http
from odoo.http import request


class MotoGeneInternalPortal(http.Controller):

    def _render_page(self, template, values=None, status=200):
        response = request.render(
            template,
            values or {},
        )
        response.status_code = status
        response.headers["Cache-Control"] = (
            "private, no-store, max-age=0"
        )
        response.headers["X-Robots-Tag"] = (
            "noindex, nofollow"
        )
        response.headers["X-Frame-Options"] = "DENY"
        return response

    def _get_portal_context(self):
        user = request.env.user

        if not user.active or user._is_public():
            return None

        # Use only the contact linked to the
        # authenticated Odoo user.
        partner = user.partner_id.sudo()

        if not partner.exists() or not partner.active:
            return None

        role = partner.internal_portal_access_level

        if role not in ("staff", "boss"):
            return None

        # Phase 1A supports one enabled configuration.
        configs = request.env[
            "motogene.internal.config"
        ].sudo().search([
            ("active", "=", True),
            ("portal_enabled", "=", True),
        ], limit=2)

        # Fail closed if configuration is ambiguous.
        if len(configs) != 1:
            return None

        config = configs[0]
        company = config.company_id

        if not company or not config.warehouse_id:
            return None

        if config.warehouse_id.company_id != company:
            return None

        partner = partner.with_company(company)

        pricelist = partner.property_product_pricelist

        if (
            not pricelist
            or not pricelist.active
            or pricelist not in config.allowed_pricelist_ids
        ):
            return None

        if (
            pricelist.company_id
            and pricelist.company_id != company
        ):
            return None

        if pricelist.currency_id != company.currency_id:
            return None

        return {
            "partner": partner,
            "role": role,
            "config": config,
            "pricelist": pricelist,
        }

    @http.route(
        "/internal",
        type="http",
        auth="user",
        methods=["GET"],
        website=True,
        sitemap=False,
    )
    def internal_home(self, **kwargs):

        context = self._get_portal_context()

        if not context:
            return self._render_page(
                "motogene_internal_portal.portal_access_denied",
                status=403,
            )

        unread_count = 0
        if context["role"] == "boss":
            unread_count = request.env["motogene.internal.purchase.request"].sudo().search_count([
                ("user_id", "=", request.env.uid),
                ("partner_id", "=", context["partner"].id),
                ("company_id", "=", context["config"].company_id.id),
                ("state", "in", ["approved", "rejected"]),
                ("decision_unread", "=", True),
            ])

        # Pass display values only. Do not expose
        # privileged ORM recordsets to templates.
        values = {
            "customer_name": context["partner"].name,
            "access_level": context["role"],
            "pricelist_name": context["pricelist"].name,
            "portal_name": context["config"].name,
            "is_boss": context["role"] == "boss",
            "unread_count": unread_count,
        }

        return self._render_page(
            "motogene_internal_portal.portal_home",
            values,
        )
