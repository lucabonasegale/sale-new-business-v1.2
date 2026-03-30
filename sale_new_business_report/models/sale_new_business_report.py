# -*- coding: utf-8 -*-
from odoo import fields, models, tools


class SaleNewBusinessReport(models.Model):
    """
    Vista SQL per il calcolo del New Business per venditore.

    Logica per tipologia prodotto:
    ─────────────────────────────────────────────────────────────────────
    CANONE / OFFERTA A CORPO
      service_policy = 'delivered_milestones' AND auto_milestone = True
      → si considera SOLO la prima milestone (per deadline/data scadenza ASC)
      → l'anno/mese di new business = anno/mese della prima milestone
        (NON della data ordine — gestisce il caso ordine 2025 /
         prima milestone 2026)
      → valore = price_unit × 1 unità × (1 - sconto%)

    ATTIVAZIONE
      service_policy = 'delivered_milestones' AND auto_milestone = False
      → si considera il valore intero della riga (qty × prezzo)
      → anno/mese di new business = anno/mese data conferma ordine

    PACCHETTI ORE
      service_policy IN ('ordered_prepaid', 'delivered_manual')
      categoria IN ('Pacchetti Ore BU Digital Innovation',
                    'Pacchetti Ore BU Catering')
      → si considera il valore intero della riga
      → anno/mese di new business = anno/mese data conferma ordine
    ─────────────────────────────────────────────────────────────────────

    Sono esclusi:
      - Preventivi (stato draft / sent)
      - Ordini annullati (stato cancel)
    """

    _name = 'sale.new.business.report'
    _description = 'New Business Report'
    _auto = False          # Odoo non crea una tabella: usa la VIEW SQL
    _rec_name = 'order_name'
    _order = 'new_business_year desc, new_business_month desc, order_name'

    # ── Campi esposti al foglio di calcolo Odoo ──────────────────────────

    order_name = fields.Char(
        string='Ordine di vendita',
        readonly=True,
    )
    salesperson_id = fields.Many2one(
        'res.users',
        string='Venditore',
        readonly=True,
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Cliente',
        readonly=True,
    )
    product_id = fields.Many2one(
        'product.product',
        string='Prodotto',
        readonly=True,
    )
    product_type = fields.Selection(
        selection=[
            ('canone',      'Canone / Offerta a corpo'),
            ('attivazione', 'Attivazione'),
            ('ore_di',      'Pacchetti Ore – Digital Innovation'),
            ('ore_cat',     'Pacchetti Ore – Catering'),
        ],
        string='Tipologia prodotto',
        readonly=True,
    )
    business_unit = fields.Char(
        string='Business Unit',
        readonly=True,
    )
    new_business_year = fields.Integer(
        string='Anno New Business',
        readonly=True,
    )
    new_business_month = fields.Integer(
        string='Mese New Business',
        readonly=True,
    )
    reference_date = fields.Date(
        string='Data di riferimento',
        readonly=True,
        help='Prima milestone (canoni) o data conferma ordine (altri tipi)',
    )
    order_date = fields.Date(
        string='Data ordine',
        readonly=True,
    )
    amount_new_business = fields.Float(
        string='Valore New Business (€)',
        digits=(16, 2),
        readonly=True,
    )
    order_line_id = fields.Many2one(
        'sale.order.line',
        string='Riga ODV',
        readonly=True,
    )
    order_id = fields.Many2one(
        'sale.order',
        string='Ordine',
        readonly=True,
    )

    # ── Vista SQL ─────────────────────────────────────────────────────────

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(r"""
            CREATE OR REPLACE VIEW %(table)s AS (

            /* ============================================================
               BLOCCO 1 — CANONE / OFFERTA A CORPO
               ─────────────────────────────────────────────────────────────
               Discriminante: service_policy = 'delivered_milestones'
                              AND auto_milestone = True
               Regola:        una sola riga per order line,
                              corrispondente alla PRIMA milestone (ASC).
               Anno NB:       anno della prima milestone (non dell'ordine).
               Valore NB:     price_unit × 1 × (1 - discount / 100)
               ============================================================ */
            SELECT
                sol.id * 10 + 1                              AS id,
                so.id                                        AS order_id,
                sol.id                                       AS order_line_id,
                so.name                                      AS order_name,
                so.user_id                                   AS salesperson_id,
                so.partner_id                                AS partner_id,
                sol.product_id                               AS product_id,
                'canone'                                     AS product_type,
                NULL::text                                   AS business_unit,
                EXTRACT(YEAR  FROM pm_first.deadline)::int
                                                             AS new_business_year,
                EXTRACT(MONTH FROM pm_first.deadline)::int
                                                             AS new_business_month,
                pm_first.deadline                            AS reference_date,
                so.date_order::date                          AS order_date,
                -- Valore = 1 unità × prezzo unitario netto sconto
                ROUND(
                    sol.price_unit * (1.0 - COALESCE(sol.discount, 0) / 100.0),
                    2
                )                                            AS amount_new_business

            FROM sale_order_line  sol
            JOIN sale_order       so   ON so.id  = sol.order_id

            -- Recupera solo la PRIMA milestone per questa riga d'ordine
            JOIN LATERAL (
                SELECT pm.deadline
                FROM   project_milestone pm
                WHERE  pm.sale_line_id = sol.id
                ORDER  BY pm.deadline ASC
                LIMIT  1
            ) pm_first ON TRUE

            JOIN product_product  pp   ON pp.id  = sol.product_id
            JOIN product_template pt   ON pt.id  = pp.product_tmpl_id

            WHERE so.state IN ('sale', 'done')          -- solo ODV confermati
              AND pt.invoice_policy = 'delivery'
              AND pt.service_type   = 'milestones'
              AND pt.auto_milestone = True

            /* ============================================================
               BLOCCO 2 — ATTIVAZIONE
               ─────────────────────────────────────────────────────────────
               Discriminante: service_policy = 'delivered_milestones'
                              AND auto_milestone = False
               Regola:        valore intero della riga (qty × prezzo netto).
               Anno NB:       anno della data conferma ordine.
               ============================================================ */
            UNION ALL

            SELECT
                sol.id * 10 + 2                              AS id,
                so.id                                        AS order_id,
                sol.id                                       AS order_line_id,
                so.name                                      AS order_name,
                so.user_id                                   AS salesperson_id,
                so.partner_id                                AS partner_id,
                sol.product_id                               AS product_id,
                'attivazione'                                AS product_type,
                NULL::text                                   AS business_unit,
                EXTRACT(YEAR  FROM so.date_order)::int       AS new_business_year,
                EXTRACT(MONTH FROM so.date_order)::int       AS new_business_month,
                so.date_order::date                          AS reference_date,
                so.date_order::date                          AS order_date,
                ROUND(sol.price_subtotal, 2)                 AS amount_new_business

            FROM sale_order_line  sol
            JOIN sale_order       so   ON so.id  = sol.order_id
            JOIN product_product  pp   ON pp.id  = sol.product_id
            JOIN product_template pt   ON pt.id  = pp.product_tmpl_id

            WHERE so.state IN ('sale', 'done')
              AND pt.invoice_policy = 'delivery'
              AND pt.service_type   = 'milestones'
              AND pt.auto_milestone = False

            /* ============================================================
               BLOCCO 3 — PACCHETTI ORE
               ─────────────────────────────────────────────────────────────
               Discriminante: service_policy IN ('ordered_prepaid',
                                                 'delivered_manual')
                              AND categoria IN ('Pacchetti Ore BU ...')
               Regola:        valore intero della riga.
               Anno NB:       anno della data conferma ordine.
               BU:            derivata dal nome categoria prodotto.
               ============================================================ */
            UNION ALL

            SELECT
                sol.id * 10 + 3                              AS id,
                so.id                                        AS order_id,
                sol.id                                       AS order_line_id,
                so.name                                      AS order_name,
                so.user_id                                   AS salesperson_id,
                so.partner_id                                AS partner_id,
                sol.product_id                               AS product_id,
                CASE
                    WHEN pc.name = 'Pacchetti Ore BU Digital Innovation'
                        THEN 'ore_di'
                    WHEN pc.name = 'Pacchetti Ore BU Catering'
                        THEN 'ore_cat'
                END                                          AS product_type,
                pc.name                                      AS business_unit,
                EXTRACT(YEAR  FROM so.date_order)::int       AS new_business_year,
                EXTRACT(MONTH FROM so.date_order)::int       AS new_business_month,
                so.date_order::date                          AS reference_date,
                so.date_order::date                          AS order_date,
                ROUND(sol.price_subtotal, 2)                 AS amount_new_business

            FROM sale_order_line  sol
            JOIN sale_order       so   ON so.id  = sol.order_id
            JOIN product_product  pp   ON pp.id  = sol.product_id
            JOIN product_template pt   ON pt.id  = pp.product_tmpl_id
            JOIN product_category pc   ON pc.id  = pt.categ_id

            WHERE so.state IN ('sale', 'done')
              AND (
                  pt.invoice_policy = 'order'
                  OR (pt.invoice_policy = 'delivery' AND pt.service_type = 'manual')
              )
              AND pc.name IN (
                  'Pacchetti Ore BU Digital Innovation',
                  'Pacchetti Ore BU Catering'
              )

        )
        """ % {'table': self._table})
