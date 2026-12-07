from odoo import fields, models


class AccountMove(models.Model):
    _inherit = "account.move"

    tesla_session_id = fields.Many2one("tesla.charging.session", "Tesla Charging Session", copy=False,
                                       readonly=True, index="btree_not_null")
