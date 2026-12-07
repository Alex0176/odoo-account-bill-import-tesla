import logging

from werkzeug.exceptions import NotFound

from odoo import http
from odoo.http import request

from ..models.tesla_fleet import CALLBACK_PATH, KEY_PATH, TeslaError

_logger = logging.getLogger(__name__)


class TeslaFleet(http.Controller):
    @http.route(KEY_PATH, type="http", auth="public", methods=["GET"], csrf=False, sitemap=False)
    def tesla_public_key(self, **kw):
        """The public key Tesla fetches when the application is registered."""
        host = (request.httprequest.host or "").split(":")[0].lower()
        account = request.env["tesla.fleet.account"].sudo().search(
            [("public_key", "!=", False), ("domain", "=ilike", host)], limit=1)
        if not account:
            raise NotFound()
        return request.make_response(account.public_key, headers=[
            ("Content-Type", "application/x-pem-file"), ("Cache-Control", "no-store")])

    @http.route(CALLBACK_PATH, type="http", auth="user", methods=["GET"], sitemap=False)
    def tesla_oauth_callback(self, code=None, state=None, error=None, **kw):
        """Tesla sends the owner of the account back here after the sign-in."""
        if not request.env.user.has_group("base.group_system"):
            raise NotFound()
        account = request.env["tesla.fleet.account"].sudo().search([("oauth_state", "=", state)], limit=1) \
            if state else request.env["tesla.fleet.account"]
        if not account or not code:
            _logger.warning("Tesla sign-in came back without a known state (error: %s)", error)
            return request.redirect("/odoo")
        try:
            account._authorize_finish(code)
        except TeslaError as failure:
            account.last_result = str(failure)[:500]
        return request.redirect("/odoo/tesla-charging/%s" % account.id)
