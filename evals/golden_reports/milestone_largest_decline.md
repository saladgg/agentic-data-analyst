# Analysis report

**Objective:** Compare monthly revenue by country for the six months to the end of December 2025 and identify the largest decline.

## Summary

Revenue fell most in Uganda: from July to December 2025 it changed by **-83.3%**, from **5,190** to **865**.

## Question and scope

Read as: Monthly completed revenue by country, July to December 2025, and the country it fell most in.

As of: 2025-12-31. Period: 2025-07-01 to 2025-12-31.

**Questions asked**

- Completed revenue per country per month from 2025-07-01 to 2025-12-31 (E1)

## Key findings

- **Largest decrease** (f1): Revenue for Uganda fell by **83.3%** from Jul 2025 (**5,190**) to Dec 2025 (**865**). (E1)

## Tables and charts

*Chart: Line chart of revenue from Jul 2025 to Dec 2025 for Kenya, Tanzania, Uganda. The table gives the values.*

**Revenue by country and month** (E1)

| Month | Kenya | Tanzania | Uganda |
| --- | ---: | ---: | ---: |
| Jul 2025 | 2,775 | 3,945 | 5,190 |
| Aug 2025 | 2,955 | 2,595 | 4,325 |
| Sep 2025 | 4,180 | 2,595 | 3,460 |
| Oct 2025 | 4,420 | 1,730 | 2,595 |
| Nov 2025 | 5,825 | 1,730 | 1,730 |
| Dec 2025 | 6,125 | 1,730 | 865 |

*Chart: Bar chart of percentage change in revenue by country, from Kenya (120.7%) to Uganda (-83.3%).*

**Change in revenue, Jul 2025 to Dec 2025** (E1)

| Country | Jul 2025 | Dec 2025 | Change | Percentage change |
| --- | ---: | ---: | ---: | ---: |
| Kenya | 2,775 | 6,125 | 3,350 | 120.7% |
| Tanzania | 3,945 | 1,730 | -2,215 | -56.1% |
| Uganda | 5,190 | 865 | -4,325 | -83.3% |

## Interpretation

The comparison is between the first and the last month of the period, on completed orders only (E1). It says how far apart those months are, not how steady the decline was; the monthly table shows that.

## Recommendations and next questions

**Recommendations**

- Review Uganda first: no other country's revenue fell as far. (based on f1)

**Next questions**

- Which product categories account for the change in Uganda?

## Method

**Steps**

- s1: queried the database for E1, rows returned: 18
- s2: computed the change between periods in s1
- s3: ranked s2

Figures are computed by code with exact decimal arithmetic, and each one was computed again from the stored rows by a separate implementation before this report was built. They are rounded only for display.

## Assumptions and limitations

**Assumptions**

- Decline is the percentage change from July to December 2025.

Findings describe what the data shows, not why it happened. Units are those of the source columns; no currency is assumed.

## Evidence

**E1: Completed revenue per country per month from 2025-07-01 to 2025-12-31**

```sql
SELECT c.country, SUBSTRING(CAST(o.order_date AS VARCHAR(10)) FROM 1 FOR 7) AS month, SUM(oi.quantity * oi.unit_price) AS revenue FROM customers AS c JOIN orders AS o ON o.customer_id = c.id JOIN order_items AS oi ON oi.order_id = o.id WHERE o.status = 'completed' AND o.order_date >= '2025-07-01' AND o.order_date < '2026-01-01' GROUP BY c.country, SUBSTRING(CAST(o.order_date AS VARCHAR(10)) FROM 1 FOR 7) ORDER BY 1, 2 LIMIT 1001
```

Read <time> UTC from the database. Rows: 18. Evidence id: <id-1>.

---

- Run <id-2>, as of 2025-12-31.
- Generated <time> UTC; profile analyst, report version 2.
- Data read <time> UTC.
- Text written by gpt-4o-mini; numbers inserted by code.
- Planned by gpt-4o-mini; SQL by gpt-4o-mini.
