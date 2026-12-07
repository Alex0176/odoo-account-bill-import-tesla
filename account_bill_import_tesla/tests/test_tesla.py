from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import HttpCase, tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

MODULE = "odoo.addons.account_bill_import_tesla.models.tesla_fleet.requests"
PDF = b"%PDF-1.4 tesla"


class _Answer:
    def __init__(self, data=None, status=200, content=b"{}"):
        self._data, self.status_code, self.content, self.text = data, status, content, ""

    def json(self):
        return self._data


class _Common(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.vendor = cls.env["res.partner"].create({"name": "Tesla"})
        cls.account = cls.env["tesla.fleet.account"].create({
            "partner_id": cls.vendor.id, "journal_id": cls.company_data["default_journal_purchase"].id,
            "domain": "127.0.0.1", "client_id": "id", "client_secret": "secret"})
        cls.cur = cls.env.company.currency_id.name
        cls.day = fields.Date.context_today(cls.env.user)

    def _session(self, ref, total, invoices=True):
        return {"sessionId": ref, "vin": "5YJ3TEST", "siteLocationName": "Supercharger Test",
                "chargeStartDateTime": "%sT08:00:00+01:00" % self.day, "chargeStopDateTime": "%sT08:30:00+01:00" % self.day,
                "fees": [{"feeType": "CHARGING", "currencyCode": self.cur, "totalDue": total}],
                "invoices": [{"contentId": "C-%s" % ref, "fileName": "inv-%s.pdf" % ref}] if invoices else []}


@tagged("post_install", "-at_install")
class TestTesla(_Common):
    def _run(self, sessions):
        calls, tokens = [], []

        def post(url, data=None, **kw):
            tokens.append(data)
            return _Answer({"access_token": "access", "refresh_token": "refresh-%s" % len(tokens)})

        def get(url, params=None, **kw):
            calls.append(url.split(".com")[-1])
            if "/charging/history" in url:
                return _Answer({"response": {"data": sessions}})
            if "/charging/invoice/" in url:
                return _Answer(content=PDF)
            return _Answer({}, status=404)

        with patch(MODULE + ".post", post), patch(MODULE + ".get", get):
            self.account._sync()
        return calls, tokens

    def test_import(self):
        with self.assertRaises(UserError):
            self.account.action_sync()
        self.account.refresh_token = "refresh-0"
        calls, tokens = self._run([self._session("S1", 24.3), self._session("S2", 0), self._session("S3", 8.75, False)])
        self.assertEqual(tokens[0]["grant_type"], "refresh_token")
        self.assertEqual(self.account.refresh_token, "refresh-1", "the rotated refresh token is kept")
        sessions = self.env["tesla.charging.session"].search([], order="session_ref")
        self.assertEqual(sessions.mapped("state"), ["bill", "skipped", "bill"])
        bill = sessions[0].move_id
        self.assertEqual((bill.move_type, bill.state, bill.partner_id, bill.amount_total),
                         ("in_invoice", "draft", self.vendor, 24.3))
        self.assertIn("S1", bill.ref)
        self.assertEqual(sessions[0].pdf_state, "done")
        attachment = self.env["ir.attachment"].search([("res_model", "=", "account.move"), ("res_id", "=", bill.id)])
        self.assertEqual((attachment.name, attachment.raw), ("inv-S1.pdf", PDF))
        self.assertEqual(sessions[2].pdf_state, "none", "the invoice of a fresh session may still come")
        self.assertIn("/api/1/dx/charging/invoice/C-S1", calls)
        self._run([self._session("S1", 24.3)])
        self.assertEqual(self.env["tesla.charging.session"].search_count([]), 3, "no duplicates")

    def test_key_and_authorize(self):
        self.account.with_user(self.env.ref("base.user_admin")).action_create_key()
        self.assertIn("BEGIN PUBLIC KEY", self.account.public_key)
        self.assertIn("PRIVATE KEY", self.account.sudo().private_key)
        with self.assertRaises(UserError):
            self.account.with_user(self.env.ref("base.user_admin")).action_create_key()
        self.account.registered = True
        action = self.account.with_user(self.env.ref("base.user_admin")).action_authorize()
        self.assertIn("auth.tesla.com", action["url"])
        self.assertIn("vehicle_charging_cmds", action["url"])
        self.assertIn("127.0.0.1%2Ftesla%2Foauth%2Fcallback", action["url"])
        with patch(MODULE + ".post", lambda *a, **k: _Answer({"access_token": "a", "refresh_token": "r"})):
            self.account._authorize_finish("code")
        self.assertTrue(self.account.authorized)
        self.assertFalse(self.account.sudo().oauth_state)


@tagged("post_install", "-at_install")
class TestTeslaKeyRoute(_Common, HttpCase):
    def test_public_key_route(self):
        path = "/.well-known/appspecific/com.tesla.3p.public-key.pem"
        self.assertEqual(self.url_open(path).status_code, 404, "no key yet")
        self.account.with_user(self.env.ref("base.user_admin")).action_create_key()
        answer = self.url_open(path)
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.text, self.account.public_key)
        self.assertNotIn("PRIVATE", answer.text)
