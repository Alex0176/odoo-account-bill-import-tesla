# Copyright 2026 Biricon IT Services GmbH
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "Vendor Bills from Tesla Charging",
    "summary": "Reads the charging history of a Tesla account through the Fleet API and creates draft vendor "
    "bills with the invoice PDF",
    "version": "19.0.1.0.0",
    "category": "Accounting/Accounting",
    "author": "Biricon IT Services GmbH",
    "website": "https://github.com/Alex0176/odoo-account-bill-import-tesla",
    "license": "LGPL-3",
    "depends": ["account"],
    "external_dependencies": {"python": ["cryptography", "requests"]},
    "data": ["security/ir.model.access.csv", "data/ir_cron.xml", "views/tesla_views.xml"],
    "installable": True,
}
