from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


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

    internal_portal_staff_limit = fields.Integer(
        string="Staff Quantity Limit",
        default=0,
        help="Maximum units of each variant per cart/order for Staff. Zero means unlimited.",
        groups="motogene_internal_portal.group_internal_portal_admin",
    )

    internal_portal_boss_limit = fields.Integer(
        string="Boss Quantity Limit",
        default=0,
        help="Maximum units of each variant per cart/order for Boss. Zero means unlimited.",
        groups="motogene_internal_portal.group_internal_portal_admin",
    )

    @api.constrains("internal_portal_staff_limit", "internal_portal_boss_limit")
    def _check_internal_portal_limits(self):
        for product in self:
            if product.internal_portal_staff_limit < 0 or product.internal_portal_boss_limit < 0:
                raise ValidationError(_("Internal portal quantity limits cannot be negative."))
