from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class InternalPortalConfig(models.Model):
    _name = "motogene.internal.config"
    _description = "Internal Portal Configuration"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _check_company_auto = True

    name = fields.Char(
        required=True,
        default="MotoGene Internal Portal",
        tracking=True,
    )

    active = fields.Boolean(default=True)

    portal_enabled = fields.Boolean(
        string="Enable Internal Portal",
        default=False,
        tracking=True,
    )

    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
        tracking=True,
    )

    warehouse_id = fields.Many2one(
        "stock.warehouse",
        string="Source Warehouse",
        required=True,
        check_company=True,
        tracking=True,
    )

    stock_location_id = fields.Many2one(
        "stock.location",
        related="warehouse_id.lot_stock_id",
        string="Source Stock Location",
        readonly=True,
    )

    purchase_confirmation_enabled = fields.Boolean(
        string="Enable Purchase Confirmation", default=False, tracking=True,
        help="Enable only after order automation and promotion/loyalty isolation pass staging tests.",
    )

    email_notifications_enabled = fields.Boolean(
        string="Enable Email Notifications", default=False, tracking=True)
    approval_email_partner_ids = fields.Many2many(
        "res.partner", "motogene_internal_approval_email_rel", "config_id", "partner_id",
        string="Purchase Approval Recipients", check_company=True)
    purchase_email_partner_ids = fields.Many2many(
        "res.partner", "motogene_internal_purchase_email_rel", "config_id", "partner_id",
        string="Purchase Confirmation Recipients", check_company=True)
    notify_boss_approved = fields.Boolean(default=True, tracking=True)
    notify_boss_rejected = fields.Boolean(default=True, tracking=True)

    gdex_awb_mode = fields.Selection([
        ("manual", "Manual"), ("conditional", "Conditional Automatic"),
    ], required=True, default="manual", tracking=True)
    gdex_auto_quantity_limit = fields.Integer(default=20, required=True, tracking=True)
    gdex_carton_weight_kg = fields.Float(string="Packing tare (kg)", default=0.0)
    gdex_auto_max_weight_kg = fields.Float(string="Maximum automatic parcel weight (kg)", default=1.0)

    @api.constrains("gdex_auto_quantity_limit", "gdex_carton_weight_kg", "gdex_auto_max_weight_kg")
    def _check_gdex_limits(self):
        import math
        for config in self:
            if config.gdex_auto_quantity_limit < 1 or not math.isfinite(config.gdex_carton_weight_kg) or config.gdex_carton_weight_kg < 0 or not math.isfinite(config.gdex_auto_max_weight_kg) or config.gdex_auto_max_weight_kg <= 0:
                raise ValidationError(_("Configure positive automatic shipment limits and non-negative packing tare."))

    allow_pickup = fields.Boolean(string="Allow Self Collection", default=True, tracking=True)
    allow_gdex = fields.Boolean(string="Allow GDEX Normal Delivery", default=True, tracking=True)

    currency_id = fields.Many2one(
        "res.currency",
        related="company_id.currency_id",
        readonly=True,
    )

    allowed_pricelist_ids = fields.Many2many(
        "product.pricelist",
        "motogene_internal_config_pricelist_rel",
        "config_id",
        "pricelist_id",
        string="Allowed Pricelists",
        check_company=True,
    )

    _sql_constraints = [
        (
            "unique_company_config",
            "unique(company_id)",
            "Only one Internal Portal configuration is allowed per company.",
        ),
    ]

    @api.constrains(
        "company_id",
        "warehouse_id",
        "allowed_pricelist_ids",
        "portal_enabled",
    )
    def _check_portal_configuration(self):
        for record in self:
            if record.warehouse_id.company_id != record.company_id:
                raise ValidationError(
                    _("The warehouse must belong to the selected company.")
                )

            for pricelist in record.allowed_pricelist_ids:
                if (
                    pricelist.company_id
                    and pricelist.company_id != record.company_id
                ):
                    raise ValidationError(
                        _("The pricelist belongs to another company.")
                    )

                if pricelist.currency_id != record.company_id.currency_id:
                    raise ValidationError(
                        _("The pricelist currency must match the company currency.")
                    )

            if record.portal_enabled and not record.allowed_pricelist_ids:
                raise ValidationError(
                    _("Configure at least one allowed pricelist before enabling the portal.")
                )
