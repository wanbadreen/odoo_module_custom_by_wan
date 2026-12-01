from odoo import api, fields, models, _
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = "sale.order"

    is_internal_portal_order = fields.Boolean(
        string="Internal Portal Order", readonly=True, copy=False, index=True,
    )
    internal_portal_user_id = fields.Many2one(
        "res.users", readonly=True, copy=False, index=True,
        groups="base.group_user",
    )
    internal_portal_submission = fields.Char(
        readonly=True, copy=False, index=True, groups="base.group_user",
    )

    _sql_constraints = [
        ("internal_submission_unique", "unique(internal_portal_submission)",
         "This internal purchase has already been submitted."),
    ]

    def _get_program_domain(self):
        domain = super()._get_program_domain()
        if self.is_internal_portal_order:
            return [("id", "=", 0)]
        return domain

    def _program_check_compute_points(self, programs):
        if self.is_internal_portal_order:
            return {program: {"error": _("Internal purchases do not earn rewards.")}
                    for program in programs}
        return super()._program_check_compute_points(programs)

    def _update_programs_and_rewards(self):
        ordinary = self.filtered(lambda order: not order.is_internal_portal_order)
        if ordinary:
            return super(SaleOrder, ordinary)._update_programs_and_rewards()

    def _internal_assert_no_rewards(self):
        for order in self:
            if not order.is_internal_portal_order:
                continue
            if (order.coupon_point_ids or order.applied_coupon_ids
                    or order.lucky_draw_entries or order.scratch_total_cards
                    or order.order_line.filtered(
                        lambda line: line.is_reward_line or line.is_motogene_promo_reward)):
                raise UserError(_("Internal purchases cannot include promotional or loyalty rewards."))


class MotogenePromotionProgram(models.Model):
    _inherit = "motogene.promotion.program"

    def _is_valid_for_order(self, order):
        if order.is_internal_portal_order:
            return False
        return super()._is_valid_for_order(order)
