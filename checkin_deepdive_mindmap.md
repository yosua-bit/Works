# Accommodation Check-In Pain — Mind Map

Period: Jan 1, 2025 to May 22, 2026 (17 months). Audience: Head of Product, Accommodation tribe.

Render this file in any Mermaid-aware tool (GitHub, Notion, VS Code preview, mermaid.live). The plain-text outline below the diagram is identical content for tools that do not render Mermaid.

---

## Mermaid mindmap

```mermaid
mindmap
  root((Accommodation Check-In Pain))
    Cohort 90,503 cases
      17 months Jan 2025 to May 22 2026
      Three populations
        Matched 1,172 orders booking flag + CS case
        CS-only 36,207 orders dark matter
        Booking-only 103,138 orders silent failures
      Two-anchor ratios
        Discovery rate 1.12 percent
        Blind-spot rate 96.86 percent
    Who is affected
      B2C 47,453 cases 52.7 percent
        Per 1000 bookings 3.1
        Stable trend
      B2B Affiliate Online 42,084 cases 46.7 percent
        Per 1000 bookings 9.6 three times B2C
        100 percent on tiket native
        Rate climbing 0.91 to 1.39 percent
        Invisible from B2C dashboards
        Biggest refund pool 21 B IDR per year
      B2B Corporate 480 cases narrow
        Per 1000 bookings 1.9
        Tagged differently as paid not issued
        Wider cohort 4,559 cases 17.7 per 1000
        Worst SLA breach 16 percent
        White-glove playbook used
    What suppliers
      Tiket native
        53 percent of B2C check-in cases
        100 percent of B2B Affiliate cases
        62 percent of all native check-in cases come from affiliate
        Booking-side failure rate stable 0.10 percent
      3rd-party APIs
        Agoda 28 percent share of B2C cases
        Travelgate Expedia Pkfare Hotelbeds Webbeds Bcom Convergent
        Booking-side rates creeping up
        New entries Pkfare 4.8 percent Convergent 7.5 percent
    Why it happens
      Property-side 75 percent
        Inventory sync 36 percent
          Hotel telat tutup allotment 8,039 cases
          CM tidak connect ke extranet 528 cases
        Voucher delivery 13 percent
          Hotel belum terima voucher 3,850 cases
        Property closed or changed 17 percent
          Hotel tidak beroperasi
          Hotel renovasi
          Hotel tidak kerjasama
          Hotel berganti management 736 cases
        Property unreachable 13 percent
          Hotel tidak bisa dihubungi
          Tidak ada nomor telepon hotel di voucher
      Non-property 25 percent
        Customer fault
        Price difference
        Vendor error
        Force majeure
        Wrong mapping
    When it reaches us
      Property-initiated 33.5 percent of cases
        Email hotel channel 30 percent
        Internal channel 3.1 percent
        Reach us BEFORE check-in 18 percent of all cases
        Refund is still default playbook
      Customer-initiated 66.5 percent
        Phone 22 percent
        Whatsapp 26 percent
        Email 32 percent
        Live chat 11 percent
      Timing
        Before check-in 31 percent of cases
        On check-in day 57 percent
        Within 24 hours 88 percent
        After 24 hours 12 percent
    What CS does
      Refund 43.6 percent
        Money back trip broken
        24.3 B IDR at risk over 17 months
        Top reason hotel full book
      Check in 27.4 percent CS pushed property
        Customer slept where planned
        21.5 B IDR saved
        Best customer experience
      No action recorded 24.8 percent
        Data quality gap
        21 B IDR untracked
      Relokasi by partner 2.1 percent
        Partner moves customer to sister property
      Relokasi by tiket 1.3 percent
        Tiket pays differential
        Worst CX 16.6 percent SLA breach
      Upgrade 0.6 percent
        Property absorbs cost
      Rebooking 0.3 percent
        New booking made
        Trail mostly broken in data
    Customer experience
      Check-in cases vs other Hotel CS
        SLA breach 2.16 times worse
        FCR 4.58 pp lower
        2.67 cases per cs-only order
      71.6 percent need 2+ CS touches
      Case-level FCR 88.75 percent
      Order-level FCR only 28.4 percent
      80 percent route through assisted channels
    Cost financial impact
      178.7 B IDR original GBV at risk over 17 months
      126 B IDR per year annualized
      35 B IDR per year refund pool walks out
      21 B IDR per year B2B Affiliate refunds on native
      14.9 B IDR per year direct exposure
      Compensation field 99.9 percent empty
      Refund timestamp 0 percent populated
      Rebook timestamp 0 percent populated
    Trends month on month
      B2B Affiliate per-booking rate climbing
        0.91 percent Jan 2025
        1.39 percent Feb 2026
        Gap to B2C widening 2.4x to 4.4x
      SLA breach
        Big improvement May 2025
        Climbing back from March 2026
      Action mix Sept 2025 step change
        No action dropped 34 to 21 percent
        Refund and check-in tagging improved
      Property-initiated share rising
        51 percent Jan 2025
        64 percent mid-2025 onwards
      Supplier mix tilting to native
        Tiket native 63 to 81 percent
        Agoda 27 to 5 percent
      Channel collapse on self-service
        Whatsapp 18 to 5 percent
        Chatbot 5 to 0 percent
      Reason mix shifting
        Voucher delivery rising 14.5 to 22 percent
        Contract gap rising 5.1 to 5.7 percent
        Property closed rising 4.3 to 7.6 percent
      New suppliers entering
        Pkfare from Sept 2025
        Bcom from late 2025
        Convergent from late 2025
    Data bugs found and fixed
      Vertical name bug
        fact_order uses accommodation not hotel
      Product mapping routing bug
        B2B Affiliate routes to B2B Online
        B2B Corporate routes to B2B Corporate
        Hotel only filter missed 50 percent
      Plus 7 day ETL bug
        Lives on FCI mart only
        CS fact is trustworthy clock
      Dormant fields
        order_status_failed_check_in_timestamp 0 percent
        rebooking_order_id mostly NULL
        Penalty field 99.9 percent empty
    Asks by team
      Product
        B2B Affiliate check-in dashboard
        Auto-rebook flow on property-initiated cases
        Voucher delivery confirmation
        Pre-arrival re-confirmation T-24h
      Commercial
        PP fulfillment audit
        3rd-party supplier re-audit pkfare convergent
        Hotel-homes operating model
        Contract refresh process
      CS Ops
        Order-level FCR target
        Check-in specific SLA target
        Real-time property hotline
        Separate property and customer queues
        Investigate Sept 2025 tagging change
      Engineering and BI
        Fix +7d ETL bug
        Fix order_status_failed_check_in_timestamp
        Locate canonical refund and compensation field
        Add customer_segment and incident_stage to CS fact
        Add NHA bucket separation
```

---

## Plain-text outline (same content, no Mermaid required)

```
ACCOMMODATION CHECK-IN PAIN
├── COHORT (90,503 cases over 17 months)
│   ├── Three populations
│   │   ├── Matched (1,172 orders) booking flag AND CS case
│   │   ├── CS-only (36,207 orders) the dark matter
│   │   └── Booking-only (103,138 orders) silent failures
│   └── Two-anchor ratios
│       ├── Discovery rate 1.12% (Wilson 95% CI 1.06% to 1.19%)
│       └── Blind-spot rate 96.86%
│
├── WHO IS AFFECTED
│   ├── B2C (47,453 cases, 52.7%)
│   │   ├── 3.1 cases per 1,000 bookings
│   │   └── Stable trend
│   ├── B2B Affiliate Online (42,084 cases, 46.7%) THE HIDDEN COHORT
│   │   ├── 9.6 cases per 1,000 bookings (3x B2C)
│   │   ├── 100% on tiket native inventory
│   │   ├── Rate climbing 0.91% → 1.39%
│   │   └── Biggest refund pool 21 B IDR/year
│   └── B2B Corporate (480 narrow / 4,559 wider cohort)
│       ├── 17.7 cases per 1,000 bookings (wider) — worst rate
│       ├── Tagged as paid_not_issued more often
│       ├── White-glove playbook (6.5% tiket-led relokasi)
│       └── 97% NULL on action_taken (data quality gap)
│
├── WHAT SUPPLIERS
│   ├── Tiket native
│   │   ├── 53% of B2C check-in cases
│   │   ├── 100% of B2B Affiliate cases
│   │   └── Booking-side rate stable 0.10%
│   └── 3rd-party APIs
│       ├── Agoda, Expedia, Travelgate dominate booking-time failures
│       ├── Rates creeping up on Expedia, Webbeds
│       └── New entries Pkfare 4.8% and Convergent 7.5% (high failure)
│
├── WHY IT HAPPENS (root cause map)
│   ├── Property-side 75%
│   │   ├── Inventory sync 36% (allotment close late, CM disconnect)
│   │   ├── Property closed or changed 17%
│   │   ├── Property unreachable 13%
│   │   └── Voucher delivery failure 9%
│   └── Non-property 25% (customer fault, price difference, vendor error)
│
├── WHEN IT REACHES US
│   ├── Property-initiated 33.5% (email hotel + internal)
│   │   └── 18% reach tiket BEFORE the customer arrives
│   ├── Customer-initiated 66.5% (phone + whatsapp + email + live chat)
│   └── Timing distribution
│       ├── Before check-in 31% (property heads-up)
│       ├── On check-in day 57%
│       └── Within 24 hours 88%
│
├── WHAT CS DOES
│   ├── Refund 43.6% (money walks out)
│   ├── Check in 27.4% (CS pushed property — best outcome)
│   ├── No action recorded 24.8% (data quality gap)
│   ├── Relokasi (both kinds) 3.4%
│   ├── Upgrade 0.6%
│   └── Rebooking 0.3% (trail mostly broken)
│
├── CUSTOMER EXPERIENCE
│   ├── Check-in cases 2.16x more SLA breach than other Hotel CS
│   ├── Case-level FCR 88.75% vs order-level FCR 28.4%
│   ├── 71.6% of orders need 2+ CS touches
│   └── 80% route to assisted channels (email, whatsapp, phone)
│
├── COST AND FINANCIAL IMPACT
│   ├── 178.7 B IDR at risk over 17 months
│   ├── 126 B IDR per year annualized
│   ├── 35 B IDR per year refund pool
│   └── 21 B IDR per year B2B Affiliate refunds on tiket native
│
├── TRENDS MONTH ON MONTH (the 12 patterns)
│   ├── 1. B2B Affiliate per-booking rate climbing (0.91% → 1.39%)
│   ├── 2. B2C per-booking rate stable (0.27% to 0.39%)
│   ├── 3. Gap B2C vs B2B Affiliate widened 2.4x to 4.4x
│   ├── 4. Sept 2025 action-tagging step change
│   ├── 5. SLA breach dropped May 2025, climbing back Mar 2026
│   ├── 6. Property-initiated share rising 51% → 64%
│   ├── 7. Supplier mix tilting toward native (63% → 81%)
│   ├── 8. New 3rd-party suppliers entering
│   ├── 9. WhatsApp self-service collapse 18% → 5%
│   ├── 10. Chatbot disappeared from Jan 2026
│   ├── 11. Voucher delivery failure rising 14.5% → 22%
│   └── 12. Contract gap and closed property reasons rising
│
├── DATA BUGS WE FIXED FIRST
│   ├── fact_order.vertical_name = 'accommodation' not 'hotel'/'nha'
│   ├── case_product_mapping_name routes B2B traffic to its own queues
│   └── +7d ETL bug only on FCI mart, NOT on CS fact
│
└── ASKS BY TEAM
    ├── Product (B2B Aff dashboard, auto-rebook, voucher confirmation, T-24h push)
    ├── Commercial (PP fulfillment audit, 3rd-party re-audit, hotel_homes playbook)
    ├── CS Ops (order-level FCR target, check-in SLA target, property hotline)
    └── Engineering / BI (fix +7d bug, fix dormant timestamps, add segment fields)
```

---

End of mind map.
