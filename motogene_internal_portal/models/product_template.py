from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = "product.template"

    internal_portal_published = fields.Boolean(
        string="Published on Internal Portal",
        default=False,
        copy=False,
        tracking=True,
        groups="motogene_internal_portal.group_internal_portal_admin",
    )

    internal_portal_allow_staff = fields.Boolean(
        string="Available to Staff",
        default=True,
        groups="motogene_internal_portal.group_internal_portal_admin",
    )

    internal_portal_allow_boss = fields.Boolean(
        string="Available to Boss",
        default=True,
        groups="motogene_internal_portal.group_internal_portal_admin",
    )
