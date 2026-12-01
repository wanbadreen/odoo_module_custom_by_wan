from odoo import fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    internal_portal_access_level = fields.Selection(
        selection=[
            ("disabled", "Disabled"),
            ("staff", "Staff"),
            ("boss", "Boss"),
        ],
        string="Internal Portal Access",
        default="disabled",
        required=True,
        copy=False,
        tracking=True,
        groups="motogene_internal_portal.group_internal_portal_admin",
        help="Controls access to the internal management portal.",
    )

    internal_portal_allow_pickup = fields.Boolean(
        string="Allow Self Collection", default=True, copy=False, tracking=True,
        groups="motogene_internal_portal.group_internal_portal_admin",
    )
    internal_portal_allow_gdex = fields.Boolean(
        string="Allow GDEX Delivery", default=False, copy=False, tracking=True,
        groups="motogene_internal_portal.group_internal_portal_admin",
    )
