# Data Centre foundation

The legacy Android contract uses Frappe session authentication and the
`shree_ram_mobile.api` methods. Stock IN and Stock OUT use submitted ERPNext
invoices. Stock OUT can create multiple payments. SRM Phone Movement records
device history. The scheduler sends overdue follow-up emails.

The current settings are site-wide. Legacy inventory and movement reads use
shop roles without branch scoping. Use one business per site for this release.
The existing purchase check does not lock both IMEI identities during intake.
The 30-day movement margin is a shop estimate. ERPNext ledger data is required
for financial reporting and recovery reconciliation.

The report codec writes `srm-movement-report/1` workbooks with two sheets.
`Backup Metadata` describes the scope and row count. `IMEI History` holds
movement IDs, IMEI values, item IDs, event times, amounts, and voucher links.
The identifiers are stored as text. The workbook contains no party names,
proof numbers, credentials, or private server configuration.

The codec checks workbook structure, scope, business label, and row count.
A business label is a consistency check. Authorization must come from the
server before a future endpoint accepts a file. This format supports reporting
only. Recovery requires invoice items, serial bundles, payment references,
masters, and accounting configuration, followed by isolated reconciliation.
