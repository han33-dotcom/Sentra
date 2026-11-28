-- SEN-175. Apply on or after December 1, 2026 00:00 UTC, after 018; also safe where 018 was never applied.
-- The SEN-165 hosted-viewer grant ends on December 1, 2026 at 00:00 UTC. Viewer
-- reservations use the ordinary monthly allowance (public.sentra_reserve_viewer_egress).
-- Every byte the grant charged is already in collector_private.egress_budget and
-- collector_private.egress_purposes; dropping the grant removes no ledger history.
begin;
drop function if exists public.sentra_reserve_november_hosted_viewer(bigint,bigint,text);
drop table if exists collector_private.november_viewer_grant;
commit;
