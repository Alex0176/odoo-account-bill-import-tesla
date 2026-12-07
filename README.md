# Odoo Vendor Bills from Tesla Charging

Odoo 19.0 addon by **Biricon IT Services GmbH** (LGPL-3).

| Module | Description |
|---|---|
| [account_bill_import_tesla](account_bill_import_tesla/) | Reads the charging history of a Tesla account through the Tesla Fleet API and creates a draft vendor bill with the invoice PDF for every paid charging session. |

## What it does

Every charging session that Tesla billed (Supercharger and other charging billed by Tesla) becomes a **draft**
vendor bill in the journal you choose, with the invoice PDF of Tesla attached, the vehicle (VIN), the charging site
and the session number. Nothing is posted, paid or sent; an accountant checks and posts the drafts.

- **Read-only:** the module only calls the charging history and the charging invoice of the Fleet API. It never
  sends a command to a vehicle.
- **Own Tesla application:** you register your own application at developer.tesla.com; the module hosts the public
  key Tesla asks for, registers the application for your region and handles the sign-in of the account owner.
- **No duplicates:** a session is imported once, identified by its Tesla session number.
- **Every four hours** a scheduled action reads the new sessions; *Import Now* does it on request.

## Setup

1. Create an application at developer.tesla.com (OAuth type *Authorization code and machine-to-machine*, scope
   *Vehicle Charging Management*). Allowed origin: the address of your Odoo, e.g. `https://odoo.example.com`;
   redirect URI: `https://odoo.example.com/tesla/oauth/callback`.
2. In Odoo: *Accounting > Configuration > Tesla Charging*, create an account, choose the vendor and the bill journal,
   enter client ID and client secret (administrators only).
3. *Create Key*, then *Register at Tesla*. The public key is served at
   `/.well-known/appspecific/com.tesla.3p.public-key.pem` of the domain you entered.
4. *Sign In at Tesla*: the owner of the Tesla account allows the access once.
5. *Import Now*.

Tesla bills the Fleet API by usage; see Tesla's documentation for the current prices and the monthly discount.

## Limits

- Only sessions billed by Tesla have an invoice. Free or cancelled sessions and charging at other operators are not
  in the charging history with an amount.
- The amounts come from Tesla's charging history; the taxes are not split by the API. The draft carries the total
  as one line per fee without a tax - check it against the attached PDF.
- Subscriptions such as Premium Connectivity are not part of the charging history.

Tesla is a trademark of Tesla, Inc. This module is not affiliated with or endorsed by Tesla.
