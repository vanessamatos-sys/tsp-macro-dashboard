-- TSP macro KPIs as of @cut. Run twice per refresh: once for the snapshot date and
-- once for the same day one year earlier (the "vs YTD <prior year>" baseline).
-- Definitions were calibrated on 2026-12-29 against the hand-built 2026-11-10 dashboard
-- (10 of 12 KPIs reproduce exactly; see README "Methodology").
--
-- Point-in-time reconstruction: CDR keeps only current status, so "as of @cut" stock is
-- rebuilt from timestamps. A record whose status changed after @cut is assumed to have
-- been in its earlier state at @cut (UpdatedAtTimestamp is the only change marker).
DECLARE c DATE DEFAULT @cut;
DECLARE y0 DATE DEFAULT DATE_TRUNC(c, YEAR);

-- HireGlobal, Toptal Direct Hire and Toptal Staffing are internal channels, not network suppliers.
CREATE TEMP TABLE sup AS
SELECT * FROM `certified-data-repository.CDR.TalentSupplier`
WHERE TalentSupplierRoleId NOT IN UNNEST(@excluded_supplier_ids);

CREATE TEMP TABLE tal AS
SELECT * FROM `certified-data-repository.CDR.Talent`
WHERE TalentSupplierRoleId IN (SELECT TalentSupplierRoleId FROM sup);

CREATE TEMP TABLE eng AS
SELECT e.*, t.TalentSupplierRoleId
FROM `certified-data-repository.CDR.Engagement` e JOIN tal t USING (TalentId);

CREATE TEMP TABLE active_sup AS
SELECT * FROM sup
WHERE DATE(ActivatedAtTimestamp) <= c
  AND (RoleStatus = 'active' OR DATE(UpdatedAtTimestamp) > c);

CREATE TEMP TABLE active_eng AS
SELECT * FROM eng
WHERE EngagementFirstActiveAtDate <= c
  AND (EngagementEndedDate IS NULL OR EngagementEndedDate > c);

-- "Excluding dormant": only suppliers that both applied and activated within the YTD window.
CREATE TEMP TABLE onboarding AS
SELECT DATE_DIFF(DATE(ActivatedAtTimestamp), DATE(CreatedAtTimestamp), DAY) AS days
FROM sup
WHERE DATE(ActivatedAtTimestamp) BETWEEN y0 AND c AND DATE(CreatedAtTimestamp) >= y0;

CREATE TEMP TABLE lifecycle AS
SELECT DATE_DIFF(TalentApprovedAtDate, TalentAppliedAtDate, DAY) AS days
FROM tal WHERE TalentApprovedAtDate BETWEEN y0 AND c;

SELECT 'total_suppliers' AS k, COUNT(*) AS v, NULL AS n FROM sup
  WHERE DATE(CreatedAtTimestamp) <= c
    AND NOT (RoleStatus IN ('rejected', 'removed') AND DATE(UpdatedAtTimestamp) <= c)
UNION ALL SELECT 'active_suppliers', COUNT(*), NULL FROM active_sup
UNION ALL SELECT 'active_suppliers_with_activity', COUNT(*), NULL FROM active_sup s
  WHERE EXISTS (SELECT 1 FROM UNNEST([DATE(s.CreatedAtTimestamp), DATE(s.ActivatedAtTimestamp), DATE(s.PausedAtTimestamp),
                                      IF(DATE(s.UpdatedAtTimestamp) <= c, DATE(s.UpdatedAtTimestamp), NULL)]) d
                WHERE d BETWEEN DATE_SUB(c, INTERVAL 365 DAY) AND c)
     OR s.TalentSupplierRoleId IN (SELECT TalentSupplierRoleId FROM tal
                                   WHERE TalentAppliedAtDate BETWEEN DATE_SUB(c, INTERVAL 365 DAY) AND c
                                      OR TalentApprovedAtDate BETWEEN DATE_SUB(c, INTERVAL 365 DAY) AND c)
     OR s.TalentSupplierRoleId IN (SELECT TalentSupplierRoleId FROM eng,
                                   UNNEST([TalentSentAtDate, EngagementStartedDate, EngagementFirstActiveAtDate,
                                           EngagementLastActiveAtDate, EngagementEndedDate]) d
                                   WHERE d BETWEEN DATE_SUB(c, INTERVAL 365 DAY) AND c)
UNION ALL SELECT 'suppliers_with_engagements', COUNT(DISTINCT TalentSupplierRoleId), NULL FROM active_eng
UNION ALL SELECT 'onboarding_cycle_days', ANY_VALUE(m), ANY_VALUE(cnt) FROM (
  SELECT PERCENTILE_CONT(days, 0.5) OVER () m, COUNT(*) OVER () cnt FROM onboarding)
UNION ALL SELECT 'active_talents', COUNTIF(DATE(TalentApprovedAtTimestamp) <= c
                                           AND (TalentStatus = 'active'
                                                OR (TalentStatus = 'removed' AND LatestPlatformActionAtDate > c))), NULL FROM tal
UNION ALL SELECT 'new_talent_approvals', COUNTIF(TalentApprovedAtDate BETWEEN y0 AND c), NULL FROM tal
UNION ALL SELECT 'talent_lifecycle_days', ANY_VALUE(m), ANY_VALUE(cnt) FROM (
  SELECT PERCENTILE_CONT(days, 0.5) OVER () m, COUNT(*) OVER () cnt FROM lifecycle)
UNION ALL SELECT 'sr_fulfillment', COUNT(DISTINCT EngagementId), NULL FROM active_eng
  WHERE JobId IN (SELECT JobId FROM `certified-data-repository.CDR.SourcingRequestDailySnapshot`)
UNION ALL SELECT 'total_active_engagements', COUNT(DISTINCT EngagementId), NULL FROM active_eng
UNION ALL SELECT 'gross_revenue', IFNULL(SUM(RevenueAmount), 0), NULL
  FROM `certified-data-repository.Finance.InvoicedRevenue`
  WHERE AllocatedToDate BETWEEN y0 AND c AND EngagementId IN (SELECT EngagementId FROM eng);
