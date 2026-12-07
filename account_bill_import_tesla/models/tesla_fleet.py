import json
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlparse

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

AUTHORIZE_URL = "https://auth.tesla.com/oauth2/v3/authorize"
TOKEN_URL = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
SCOPES = "openid offline_access vehicle_charging_cmds"
CALLBACK_PATH = "/tesla/oauth/callback"
KEY_PATH = "/.well-known/appspecific/com.tesla.3p.public-key.pem"
TIMEOUT = 20
RUN_SECONDS = 60          # a cron round of all jobs is short; the rest comes with the next run
RUN_CALLS = 40
PAGE_SIZE = 50
FIRST_DAYS = 90
OVERLAP_DAYS = 7          # invoices appear some days after the session


class TeslaError(Exception):
    pass


class TeslaFleetAccount(models.Model):
    _name = "tesla.fleet.account"
    _description = "Tesla Account"

    name = fields.Char(required=True, default="Tesla")
    active = fields.Boolean(default=True)
    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    region_url = fields.Char("Fleet API Region", required=True, default="https://fleet-api.prd.eu.vn.cloud.tesla.com",
                             help="Base address of the Fleet API for the region of the Tesla account, e.g. "
                             "https://fleet-api.prd.eu.vn.cloud.tesla.com for Europe or "
                             "https://fleet-api.prd.na.vn.cloud.tesla.com for North America.")
    domain = fields.Char(required=True, default=lambda self: self._default_domain(),
                         help="The public domain of this Odoo, as entered as allowed origin of the Tesla "
                         "application (without https://). The public key is served there.")
    client_id = fields.Char("Client ID", groups="base.group_system", copy=False)
    client_secret = fields.Char(groups="base.group_system", copy=False)
    refresh_token = fields.Char(groups="base.group_system", copy=False)
    private_key = fields.Text(groups="base.group_system", copy=False)
    public_key = fields.Text(readonly=True, copy=False)
    oauth_state = fields.Char(groups="base.group_system", copy=False)
    registered = fields.Boolean("Registered at Tesla", readonly=True, copy=False)
    authorized = fields.Boolean("Signed In", compute="_compute_authorized", compute_sudo=True)
    journal_id = fields.Many2one("account.journal", "Bill Journal", required=True, check_company=True,
                                 domain="[('type', '=', 'purchase')]")
    partner_id = fields.Many2one("res.partner", "Vendor", required=True)
    last_sync = fields.Datetime("Last Import", readonly=True, copy=False)
    last_result = fields.Char("Result of the Last Import", readonly=True, copy=False)
    session_count = fields.Integer(compute="_compute_session_count")

    @api.model
    def _default_domain(self):
        return urlparse(self.env["ir.config_parameter"].sudo().get_param("web.base.url") or "").hostname or ""

    @api.depends("refresh_token")
    def _compute_authorized(self):
        for account in self:
            account.authorized = bool(account.refresh_token)

    def _compute_session_count(self):
        data = dict(self.env["tesla.charging.session"]._read_group(
            [("account_id", "in", self.ids)], ["account_id"], ["__count"]))
        for account in self:
            account.session_count = data.get(account, 0)

    def _check_admin(self):
        if not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only administrators may set up the Tesla access."))

    # ------------------------------------------------------------------
    # Key and registration
    # ------------------------------------------------------------------
    def action_create_key(self):
        self.ensure_one()
        self._check_admin()
        account = self.sudo()
        if account.private_key:
            raise UserError(_("This account already has a key. Tesla knows it; do not replace it."))
        key = ec.generate_private_key(ec.SECP256R1())
        account.write({
            "private_key": key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                             serialization.NoEncryption()).decode(),
            "public_key": key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()})
        return True

    def _redirect_uri(self):
        return "https://%s%s" % (self.domain.strip().lower(), CALLBACK_PATH)

    def _token_request(self, data):
        answer = requests.post(TOKEN_URL, data=data, timeout=TIMEOUT)
        if answer.status_code != 200:
            detail = ""
            try:
                detail = (answer.json().get("error_description") or answer.json().get("error") or "")[:200]
            except ValueError:
                pass
            raise TeslaError(self.env._("Tesla refused the sign-in (HTTP %(code)s). %(detail)s",
                                        code=answer.status_code, detail=detail))
        return answer.json()

    def _credentials(self):
        account = self.sudo()
        if not (account.client_id and account.client_secret):
            raise TeslaError(self.env._("Client ID or client secret is missing."))
        return account

    def action_register(self):
        """Register the application for the region; Tesla fetches the public key from the domain."""
        self.ensure_one()
        self._check_admin()
        account = self.sudo()
        if not account.public_key:
            raise UserError(_("Create the key first."))
        try:
            account = self._credentials()
            token = self._token_request({
                "grant_type": "client_credentials", "client_id": account.client_id,
                "client_secret": account.client_secret, "scope": SCOPES, "audience": self.region_url})["access_token"]
            answer = requests.post(self.region_url.rstrip("/") + "/api/1/partner_accounts", timeout=TIMEOUT,
                                   headers={"Authorization": "Bearer " + token},
                                   json={"domain": self.domain.strip().lower()})
            if answer.status_code >= 400:
                raise TeslaError(self.env._("Tesla refused the registration (HTTP %(code)s): %(text)s",
                                            code=answer.status_code, text=answer.text[:300]))
        except (TeslaError, requests.RequestException) as error:
            raise UserError(str(error)) from error
        account.registered = True
        return True

    def action_authorize(self):
        """Send the owner of the Tesla account to Tesla to allow the access."""
        self.ensure_one()
        self._check_admin()
        account = self.sudo()
        self._credentials()
        account.oauth_state = "%s-%s" % (self.id, secrets.token_urlsafe(24))
        return {"type": "ir.actions.act_url", "target": "self", "url": AUTHORIZE_URL + "?" + urlencode({
            "response_type": "code", "client_id": account.client_id, "redirect_uri": self._redirect_uri(),
            "scope": SCOPES, "state": account.oauth_state, "prompt": "login"})}

    def _authorize_finish(self, code):
        account = self._credentials()
        content = self._token_request({
            "grant_type": "authorization_code", "client_id": account.client_id,
            "client_secret": account.client_secret, "code": code, "audience": self.region_url,
            "redirect_uri": self._redirect_uri()})
        if not content.get("refresh_token"):
            raise TeslaError(self.env._("Tesla gave no refresh token; the scope offline_access is missing."))
        account.write({"refresh_token": content["refresh_token"], "oauth_state": False})

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------
    def _access_token(self):
        account = self.sudo()
        if not account.refresh_token:
            raise TeslaError(self.env._("Sign in at Tesla first."))
        content = self._token_request({"grant_type": "refresh_token", "client_id": account.client_id,
                                       "refresh_token": account.refresh_token})
        # Refresh tokens are single use: keep the new one before anything else can fail.
        if content.get("refresh_token"):
            account.refresh_token = content["refresh_token"]
        return content["access_token"]

    def _api(self, state, path, params=None, raw=False):
        if state["calls"] >= RUN_CALLS or time.monotonic() > state["deadline"]:
            raise TeslaError("budget")
        state["calls"] += 1
        answer = requests.get(self.region_url.rstrip("/") + path, params=params, timeout=TIMEOUT,
                              headers={"Authorization": "Bearer " + state["token"]})
        if answer.status_code >= 400:
            raise TeslaError(self.env._("Tesla answered HTTP %(code)s on %(path)s: %(text)s",
                                        code=answer.status_code, path=path, text=answer.text[:200]))
        return answer.content if raw else answer.json()

    # ------------------------------------------------------------------
    # Import
    # ------------------------------------------------------------------
    def _sync(self):
        self.ensure_one()
        Session = self.env["tesla.charging.session"].sudo()
        state = {"token": self._access_token(), "calls": 0, "deadline": time.monotonic() + RUN_SECONDS}
        now = datetime.now(timezone.utc).replace(microsecond=0)
        start = (self.last_sync.replace(tzinfo=timezone.utc) - timedelta(days=OVERLAP_DAYS)) if self.last_sync \
            else now - timedelta(days=FIRST_DAYS)
        new, complete, page = Session, True, 1
        try:
            while True:
                content = self._api(state, "/api/1/dx/charging/history", params={
                    "pageNo": page, "pageSize": PAGE_SIZE, "sortBy": "chargeStartDateTime", "sortOrder": "ASC",
                    "startTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "endTime": now.strftime("%Y-%m-%dT%H:%M:%SZ")})
                data = ((content.get("response") or {}).get("data")) or content.get("data") or []
                new |= Session._store(self, data)
                if len(data) < PAGE_SIZE:
                    break
                page += 1
        except TeslaError as error:
            if str(error) != "budget":
                raise
            complete = False
        bills = Session.search([("account_id", "=", self.id), ("move_id", "=", False), ("state", "=", "new")])._make_bills()
        pdfs = 0
        try:
            pdfs = Session.search([("account_id", "=", self.id), ("move_id", "!=", False),
                                   ("pdf_state", "=", "none")], order="date")._fetch_pdfs(state)
        except TeslaError as error:
            if str(error) != "budget":
                raise
        result = self.env._("%(new)s new charging sessions, %(bills)s draft bills, %(pdfs)s invoice PDFs.",
                            new=len(new), bills=len(bills), pdfs=pdfs)
        values = {"last_result": result}
        if complete:
            values["last_sync"] = fields.Datetime.now()
        self.sudo().write(values)
        _logger.info("Tesla account %s: %s", self.id, result)
        return result

    def action_sync(self):
        self.ensure_one()
        try:
            result = self._sync()
        except (TeslaError, requests.RequestException) as error:
            raise UserError(str(error)) from error
        return {"type": "ir.actions.client", "tag": "display_notification", "params": {
            "title": _("Tesla Charging"), "message": result, "type": "success", "sticky": False,
            "next": {"type": "ir.actions.client", "tag": "soft_reload"}}}

    def action_open_sessions(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": _("Charging Sessions"),
                "res_model": "tesla.charging.session", "view_mode": "list,form",
                "domain": [("account_id", "=", self.id)]}

    @api.model
    def _cron_sync(self):
        for account in self.search([]):
            if not account.sudo().refresh_token:
                continue
            try:
                with self.env.cr.savepoint():
                    account._sync()
            except Exception as error:  # noqa: BLE001 -- one account must not stop the others
                _logger.warning("Tesla account %s failed: %s", account.id, error)
                account.sudo().write({"last_result": str(error)[:500]})


class TeslaChargingSession(models.Model):
    _name = "tesla.charging.session"
    _description = "Tesla Charging Session"
    _order = "date desc, id desc"
    _rec_name = "session_ref"

    account_id = fields.Many2one("tesla.fleet.account", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="account_id.company_id", store=True)
    session_ref = fields.Char("Session", required=True, index=True)
    vin = fields.Char("VIN")
    site = fields.Char("Charging Site")
    date = fields.Date()
    amount = fields.Monetary()
    currency_id = fields.Many2one("res.currency")
    payload = fields.Text("Data from Tesla")
    state = fields.Selection([("new", "New"), ("bill", "Bill Created"), ("skipped", "Skipped")], default="new")
    pdf_state = fields.Selection([("none", "Not Fetched"), ("done", "Attached"), ("missing", "Not Available")],
                                 default="none", string="Invoice PDF")
    move_id = fields.Many2one("account.move", "Bill", ondelete="set null")
    note = fields.Char()

    _session_unique = models.Constraint("unique(account_id, session_ref)", "This charging session is already imported.")

    @staticmethod
    def _fees(data):
        return [fee for fee in (data.get("fees") or []) if float(fee.get("totalDue") or 0.0)]

    @api.model
    def _store(self, account, sessions):
        refs = [str(s.get("sessionId") or s.get("chargeSessionId") or "") for s in sessions]
        known = set(self.search([("account_id", "=", account.id), ("session_ref", "in", refs)]).mapped("session_ref"))
        vals_list = []
        for ref, data in zip(refs, sessions):
            if not ref or ref in known:
                continue
            known.add(ref)
            fees = self._fees(data)
            currency = self.env["res.currency"].with_context(active_test=False).search(
                [("name", "=", (fees[0].get("currencyCode") if fees else None))], limit=1)
            moment = data.get("chargeStopDateTime") or data.get("chargeStartDateTime") or ""
            vals_list.append({
                "account_id": account.id, "session_ref": ref, "vin": data.get("vin"),
                "site": data.get("siteLocationName"), "date": moment[:10] or False,
                "amount": sum(float(fee.get("totalDue") or 0.0) for fee in fees), "currency_id": currency.id,
                "payload": json.dumps(data),
                "state": "new" if fees else "skipped",
                "note": False if fees else self.env._("Nothing was billed for this session."),
            })
        return self.create(vals_list)

    def _make_bills(self):
        """A draft vendor bill per billed session; nothing is posted."""
        done = self.browse()
        for session in self:
            data = json.loads(session.payload or "{}")
            account = session.account_id
            lines = [(0, 0, {
                "name": "%s %s, %s" % ((fee.get("feeType") or "CHARGING").capitalize(), session.site or "",
                                       session.vin or ""),
                "quantity": 1, "price_unit": float(fee.get("totalDue") or 0.0), "tax_ids": [(6, 0, [])],
            }) for fee in self._fees(data)]
            if not lines:
                session.state = "skipped"
                continue
            move = self.env["account.move"].sudo().with_company(account.company_id).with_context(
                mail_create_nosubscribe=True, tracking_disable=True).create({
                    "move_type": "in_invoice", "journal_id": account.journal_id.id,
                    "partner_id": account.partner_id.id, "invoice_date": session.date,
                    "ref": ("Tesla %s %s" % (session.site or "", session.session_ref))[:120],
                    "currency_id": session.currency_id.id or account.company_id.currency_id.id,
                    "invoice_line_ids": lines, "tesla_session_id": session.id})
            session.write({"state": "bill", "move_id": move.id,
                           "note": self.env._("Total incl. taxes as one line - check the tax against the PDF.")})
            done |= session
        return done

    def _fetch_pdfs(self, state):
        count = 0
        for session in self:
            invoices = (json.loads(session.payload or "{}").get("invoices")) or []
            if not invoices:
                # Tesla issues the invoice some time after the session; ask again for a while.
                if session.date and session.date < fields.Date.today() - timedelta(days=30):
                    session.pdf_state = "missing"
                continue
            for invoice in invoices:
                content = session.account_id._api(
                    state, "/api/1/dx/charging/invoice/%s" % invoice.get("contentId"), raw=True)
                if content[:4] != b"%PDF":
                    session.write({"pdf_state": "missing", "note": self.env._("Tesla returned no PDF.")})
                    break
                self.env["ir.attachment"].sudo().create({
                    "name": invoice.get("fileName") or "tesla-invoice.pdf", "raw": content,
                    "res_model": "account.move", "res_id": session.move_id.id, "mimetype": "application/pdf"})
            else:
                session.pdf_state = "done"
                count += 1
        return count
